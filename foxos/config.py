"""System paths, configuration and the project registry."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULTS: dict[str, Any] = {
    "max_parallel": 8,
    "permission_mode": "auto",
    "runner": "bg",
    "review_rounds": 3,  # soft limit: past it, rework still continues automatically
    "review_rounds_hard": 6,  # hard limit: past it, the task stops with a concrete question to the owner
    "free_rebase_bounces": 5,  # release rebase-conflict bounces per task that do not count to review_rounds
    "check_autoclose_days": 7,
    "board_port": 4777,
    "tick_seconds": 60,
    "lost_after_minutes": 10,
    "notify": True,
    "after_default": "closed",  # what `after: [ID]` waits for: closed (done or result ready) | pushed (code on the target branch)
    "stuck_after_minutes": 30,  # a running lane whose session is idle or blocked this long is reported as stuck
    "blocked_grace_minutes": 15,  # a "blocked" session counts as alive this long; then, with no owner question open, Fox stops it and the lane recovers
    "closed_session_cleanup_minutes": 10,  # a closed task (resolution set): Fox stops its registered sessions after this delay; 0 = off
    "idle_grace_minutes": 20,  # a Fox session that `claude agents` lists as status idle (state still "working") counts as stale after this long without task or transcript activity; then Fox stops it and the lane recovers. 0 = off
    "stuck_recoveries": 2,  # automatic stop and relaunch of a stuck lane (idle or blocked session), per lane; then the owner is asked
    "quiet_flag_minutes": 10,  # a "working" session whose transcript did not grow this long is flagged "довго працює" (read-only, no kill); 0 = off
    "long_lane_minutes": 90,  # a lane running this long is reported
    "question_stale_minutes": 60,  # an owner question waits this long: toast and board warning
    "test_wrapper": [],  # projects that use `fox test` (list of keys, or "all"); empty = off, agents use `fox tested` as before
    "result_format": "warn",  # fox result vs template: off | warn (save, print, log to state/result-lint.jsonl) | strict (refuse; old tasks without D ids still only warn)
    "rework_format": "warn",  # fox rework vs must/should/nit: off | warn (accept, print, log to state/result-lint.jsonl) | strict (refuse a rework with no `must:` item with evidence; `--rebase` and old tasks exempt)
    "ask_default_minutes": 20,  # a question with a default waits this long for the owner (autonomy 2 and 3), then Fox answers with the default
    "ask_defaults_per_task": 3,  # automatic decisions of one task; the next question waits for the owner
    "project_autonomy": {},  # project key -> 1|2|3. Absent = 1: every question waits for the owner (the old behavior). See docs/DESIGN.md
    "cli_failures_stuck": 3,  # failed fox commands of one lane that count as stuck
}


class FoxError(Exception):
    """User-facing error: printed without a traceback."""


def fox_home() -> Path:
    """Root of the system repo (/path/to/fox-os). FOX_HOME overrides it (tests)."""
    env = os.environ.get("FOX_HOME")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent


def state_dir() -> Path:
    path = fox_home() / "state"
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_yaml(path: Path) -> Any:
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    for name in ("config.yaml", "config.local.yaml"):
        data = load_yaml(fox_home() / name)
        if isinstance(data, dict):
            cfg.update(data)
    return cfg


@dataclass
class Repo:
    key: str
    path: Path
    target: str = "main"
    test: str = ""
    ship: str = "none"  # push-main | pr-automerge | deploy-cmd | none
    verify: str = ""
    test_fast: str = ""  # optional fast tier of `fox test` (target 60 s or less); gets FOX_CHANGED, FOX_BASE, FOX_TASK
    test_timeout_minutes: int = 20
    test_shell: str = "auto"  # auto | bash | cmd


def test_wrapper_on(cfg: dict[str, Any], project_key: str) -> bool:
    """True when the project opted in to `fox test` in config (default: off)."""
    value = cfg.get("test_wrapper")
    if value is True or value == "all":
        return True
    return isinstance(value, list) and project_key in [str(x) for x in value]


@dataclass
class Project:
    key: str
    prefix: str
    root: Path
    about: str = ""
    repos: dict[str, Repo] = field(default_factory=dict)
    owner_only: list[str] = field(default_factory=list)
    deny: list[str] = field(default_factory=list)
    changelog: str = ""
    max_parallel: int | None = None  # sessions at once for this project (the global max_parallel still applies)
    autonomy: int | None = None  # `autonomy:` in project.yaml; None = not set (level 1). `project_autonomy` in config also sets it; the lower wins

    @property
    def fox_dir(self) -> Path:
        return self.root / ".fox"

    def repo(self, key: str | None) -> Repo:
        if not self.repos:
            raise FoxError(f"project {self.key}: no git repo found")
        if key is None or key == "":
            return next(iter(self.repos.values()))
        if key not in self.repos:
            raise FoxError(f"project {self.key}: unknown repo '{key}' (known: {', '.join(self.repos)})")
        return self.repos[key]


PREFIX_RE = re.compile(r"^[A-Z][A-Z0-9]{1,7}$")


def _default_prefix(key: str) -> str:
    letters = re.sub(r"[^A-Za-z0-9]", "", key).upper()
    return (letters[:4] or "PRJ") if letters[:1].isalpha() else "P" + letters[:3]


def _load_project(key: str, entry: dict[str, Any]) -> Project:
    root = Path(str(entry["path"]))
    prefix = str(entry.get("prefix") or _default_prefix(key)).upper()
    if not PREFIX_RE.match(prefix):
        raise FoxError(f"project {key}: bad prefix '{prefix}' (use 2-8 capital letters or digits)")
    proj = Project(key=key, prefix=prefix, root=root, about=str(entry.get("about", "")))
    manifest = load_yaml(root / ".fox" / "project.yaml") or {}
    if not isinstance(manifest, dict):
        raise FoxError(f"{root / '.fox' / 'project.yaml'}: must be a mapping")
    proj.about = str(manifest.get("about", proj.about))
    proj.owner_only = [str(x) for x in manifest.get("owner_only", []) or []]
    proj.deny = [str(x) for x in manifest.get("deny", []) or []]
    proj.changelog = str(manifest.get("changelog", "") or "")
    limits = load_config().get("project_max_parallel")
    limit = manifest.get("max_parallel", limits.get(key) if isinstance(limits, dict) else None)
    if limit is not None:
        try:
            proj.max_parallel = max(1, int(limit))
        except (TypeError, ValueError) as exc:
            raise FoxError(f"project {key}: max_parallel must be a number") from exc
    if manifest.get("autonomy") is not None:
        try:
            proj.autonomy = int(manifest["autonomy"])
        except (TypeError, ValueError):
            proj.autonomy = 1  # an unreadable level is the safe level
    repos = manifest.get("repos") or {}
    for rkey, r in repos.items():
        r = r or {}
        proj.repos[str(rkey)] = Repo(
            key=str(rkey),
            path=(root / str(r.get("path", "."))).resolve(),
            target=str(r.get("target", "main")),
            test=str(r.get("test", "") or ""),
            ship=str(r.get("ship", "none") or "none"),
            verify=str(r.get("verify", "") or ""),
            test_fast=str(r.get("test_fast", "") or ""),
            test_timeout_minutes=_minutes(key, r.get("test_timeout_minutes")),
            test_shell=str(r.get("test_shell", "auto") or "auto"),
        )
    if not proj.repos and (root / ".git").exists():
        proj.repos["main"] = Repo(key="main", path=root.resolve(), target=_current_branch(root))
    return proj


def _minutes(key: str, value: Any) -> int:
    if value is None or value == "":
        return 20
    try:
        return max(1, int(value))
    except (TypeError, ValueError) as exc:
        raise FoxError(f"project {key}: test_timeout_minutes must be a number") from exc


def _current_branch(root: Path) -> str:
    head = root / ".git" / "HEAD"
    try:
        text = head.read_text(encoding="utf-8").strip()
    except OSError:
        return "main"
    if text.startswith("ref: refs/heads/"):
        return text[len("ref: refs/heads/"):]
    return "main"


def load_projects() -> dict[str, Project]:
    data = load_yaml(fox_home() / "projects.yaml") or {}
    if not isinstance(data, dict):
        raise FoxError("projects.yaml must be a mapping: key -> {path, about}")
    projects: dict[str, Project] = {}
    prefixes: dict[str, str] = {}
    for key, entry in data.items():
        if not isinstance(entry, dict) or "path" not in entry:
            raise FoxError(f"projects.yaml: '{key}' needs a 'path'")
        proj = _load_project(str(key), entry)
        if proj.prefix in prefixes:
            raise FoxError(f"projects.yaml: prefix {proj.prefix} used by {prefixes[proj.prefix]} and {key}; set 'prefix:'")
        prefixes[proj.prefix] = proj.key
        projects[proj.key] = proj
    return projects


def save_project_entry(key: str, path: Path, about: str, prefix: str | None) -> None:
    file = fox_home() / "projects.yaml"
    data = load_yaml(file) or {}
    entry: dict[str, Any] = {"path": path.as_posix(), "about": about}
    if prefix:
        entry["prefix"] = prefix.upper()
    data[key] = entry
    file.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=True), encoding="utf-8")
