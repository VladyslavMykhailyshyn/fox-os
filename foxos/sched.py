"""Scheduler: choose ready lanes, prepare worktrees, launch Claude Code sessions, watch them."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from . import asking, flow, gitops, results, watchdog
from .config import FoxError, Project, fox_home, load_config, state_dir, test_wrapper_on
from .store import Store, Task, atomic_write, global_lock, now, parse_time
from .winproc import no_window_flags

# ---------------------------------------------------------------- pause flag

def paused() -> bool:
    return (state_dir() / "paused").exists()


def set_paused(value: bool, reason: str = "") -> None:
    flag = state_dir() / "paused"
    if value:
        flag.write_text(f"{now()} {reason}".strip(), encoding="utf-8")
    else:
        flag.unlink(missing_ok=True)


# ---------------------------------------------------------------- session registry
# session id -> task, lane, worktree. Hooks read it to know which rules apply.

def registry_path() -> Path:
    return state_dir() / "sessions.json"


def load_registry() -> dict[str, dict[str, Any]]:
    path = registry_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def register(session: str, info: dict[str, Any]) -> None:
    reg = load_registry()
    reg[session] = info
    # keep the file small: drop entries older than 14 days
    limit = dt.datetime.now() - dt.timedelta(days=14)
    reg = {k: v for k, v in reg.items() if (parse_time(v.get("started")) or dt.datetime.now()) > limit}
    atomic_write(registry_path(), json.dumps(reg, indent=1))


def fox_cmd() -> str:
    """Exact command agents use for fox (absolute, works without PATH changes)."""
    return f"python {(fox_home() / 'fox.py').as_posix()}"


# ---------------------------------------------------------------- what to launch

@dataclass
class Launch:
    task: Task
    lane: str
    mode: str


def split_dep(spec: str, default: str = "closed") -> tuple[str, str]:
    """`APP-23` -> (APP-23, default mode); `APP-23:pushed` -> (APP-23, pushed)."""
    name, _, mode = spec.partition(":")
    return name.upper(), (mode.lower() if mode.lower() in ("closed", "pushed") else default)


def dep_met(dep: Task | None, mode: str) -> bool:
    """closed: done, or finished and waiting for the owner's look. pushed: also when its code is on the target branch."""
    if dep is None:  # missing dependency file: wait, and let the board show it
        return False
    if dep.status == "done" and dep.resolution != "cancelled":
        return True
    if dep.status == "check" and dep.check == "result":
        return True
    return mode == "pushed" and bool(dep.pushed) and dep.status != "done"


def deps_ok(store: Store, task: Task, cache: dict[str, Task], default: str | None = None) -> bool:
    return not unmet_deps(task, cache, default)


def unmet_deps(task: Task, cache: dict[str, Task], default: str | None = None) -> list[str]:
    default = default or str(load_config().get("after_default") or "closed")
    out = []
    for spec in task.after:
        dep, mode = split_dep(spec, default)
        if not dep_met(cache.get(dep), mode):
            out.append(dep if mode == "closed" else f"{dep} (pushed)")
    return out


def priority(task: Task) -> int:
    """Higher first. Infrastructure and ship-policy work (devops) unblocks the others, so it starts first."""
    return task.priority or (1 if task.role == "devops" else 0)


def by_priority(tasks: list[Task]) -> list[Task]:
    return sorted(tasks, key=priority, reverse=True)  # stable: oldest first inside one priority


def held_for_owner(task: Task) -> bool:
    """Owner prerequisites (`needs`) are open and the task has not started yet."""
    return task.needs_open and not in_progress(task)


def plan_ok(store: Store, task: Task, plans: Mapping[str, str]) -> bool:
    if not task.plan:
        return True
    return plans.get(task.plan) == "approved"


def area_paths(area: str | None) -> list[str]:
    """`area` as normalized paths. Several paths may be given, split by commas or spaces."""
    parts = [p.strip().replace("\\", "/").strip("/").lower() for p in re.split(r"[,\s]+", area or "")]
    return [p for p in parts if p]


def areas_overlap(a: str | None, b: str | None) -> bool:
    """Two areas overlap when a path of one equals, or contains, a path of the other
    (`backend/apps/workflow` overlaps `backend/apps/workflow/files`, not `backend/apps/users`).
    Tasks without an area overlap only with other tasks without an area (old rule)."""
    pa, pb = area_paths(a), area_paths(b)
    if not pa or not pb:
        return not pa and not pb
    return any(x == y or x.startswith(y + "/") or y.startswith(x + "/") for x in pa for y in pb)


def claim_key(task: Task) -> tuple[str, str] | None:
    if not task.code or not task.repo:
        return None
    return (task.project, task.repo)


Claims = dict[tuple[str, str], list[tuple[str, str | None]]]


def blocked_by(claims: Claims, task: Task) -> str | None:
    """Id of a task that holds an overlapping area in the same repo, or None.

    The area rule only stops a task from starting. A task already in progress is never blocked:
    two started tasks with overlapping areas (older rules, or edits) must not wait for each other."""
    key = claim_key(task)
    if not key or in_progress(task):
        return None
    for other, area in claims.get(key, []):
        if other != task.id and areas_overlap(area, task.area):
            return other
    return None


def add_claim(claims: Claims, task: Task) -> None:
    key = claim_key(task)
    if key and all(other != task.id for other, _ in claims.get(key, [])):
        claims.setdefault(key, []).append((task.id, task.area))


def in_progress(task: Task) -> bool:
    if task.status in ("done",) or (task.status == "check" and task.check == "result"):
        return False
    return task.status != "todo" or any(v != "todo" for v in task.lanes.values())


def holds_release_lock(task: Task) -> bool:
    """A release session holds the repo lock until it pushes (`fox pushed`) or finishes."""
    return task.lanes.get("release") == "doing" and bool(task.repo) and not task.pushed


def running_lanes(tasks: list[Task]) -> tuple[int, dict[str, int]]:
    total, per_project = 0, {}  # type: ignore[var-annotated]
    for t in tasks:
        n = sum(1 for v in t.lanes.values() if v == "doing")
        total += n
        per_project[t.project] = per_project.get(t.project, 0) + n
    return total, per_project


def _state(store: Store, tasks: list[Task]) -> tuple[Claims, dict[tuple[str, str], str]]:
    claims: Claims = {}
    releasing: dict[tuple[str, str], str] = {}
    for t in tasks:
        if in_progress(t):
            add_claim(claims, t)
        if holds_release_lock(t):
            releasing.setdefault((t.project, t.repo or ""), t.id)
    return claims, releasing


def project_slots(store: Store, project: str, running: dict[str, int]) -> int | None:
    try:
        limit = store.project(project).max_parallel
    except FoxError:
        return None
    return None if limit is None else limit - running.get(project, 0)


def plan_launches(store: Store, cfg: dict[str, Any]) -> list[Launch]:
    tasks = store.tasks()
    cache = {t.id: t for t in tasks}
    plans = {p.id: p.status for p in store.plans()}
    total, per_project = running_lanes(tasks)
    slots = int(cfg["max_parallel"]) - total
    claims, releasing = _state(store, tasks)
    out: list[Launch] = []
    for t in by_priority(tasks):  # high priority first, then oldest first
        if slots <= 0:
            break
        if t.status in ("check", "done"):
            continue
        if not plan_ok(store, t, plans) or held_for_owner(t) or not deps_ok(store, t, cache, cfg.get("after_default")):
            continue
        if blocked_by(claims, t):
            continue
        for lane, state in t.lanes.items():
            if state != "todo" or slots <= 0:
                continue
            pslots = project_slots(store, t.project, per_project)
            if pslots is not None and pslots <= 0:
                continue
            if lane == "release" and not t.pushed:
                if (t.project, t.repo or "") in releasing:
                    continue
                releasing[(t.project, t.repo or "")] = t.id
            out.append(Launch(t, lane, flow.lane_mode(t, lane)))
            slots -= 1
            per_project[t.project] = per_project.get(t.project, 0) + 1
        add_claim(claims, t)
    return out


def wait_reasons(store: Store, cfg: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Why each task with a `todo` lane has not started. Same rules as plan_launches.

    why: paused | plan | needs | after | area | release | project | slots | next; who: the blocking ids.
    """
    tasks = store.tasks()
    cache = {t.id: t for t in tasks}
    plans = {p.id: p.status for p in store.plans()}
    claims, releasing = _state(store, tasks)
    _, per_project = running_lanes(tasks)
    starting = {item.task.id for item in plan_launches(store, cfg)}
    out: dict[str, dict[str, str]] = {}
    for t in by_priority(tasks):
        if t.status in ("check", "done") or "todo" not in t.lanes.values():
            continue
        blocker = blocked_by(claims, t)
        pslots = project_slots(store, t.project, per_project)
        if paused():
            out[t.id] = {"why": "paused", "who": ""}
        elif not plan_ok(store, t, plans):
            out[t.id] = {"why": "plan", "who": t.plan or ""}
        elif held_for_owner(t):
            out[t.id] = {"why": "needs", "who": "; ".join(t.needs)}
        elif not deps_ok(store, t, cache, cfg.get("after_default")):
            out[t.id] = {"why": "after", "who": ", ".join(unmet_deps(t, cache, cfg.get("after_default")))}
        elif blocker:
            out[t.id] = {"why": "area", "who": blocker}
        elif t.id in starting:
            out[t.id] = {"why": "next", "who": ""}
        elif t.lanes.get("release") == "todo" and not t.pushed and (t.project, t.repo or "") in releasing:
            out[t.id] = {"why": "release", "who": releasing[(t.project, t.repo or "")]}
        elif pslots is not None and pslots <= 0:
            out[t.id] = {"why": "project", "who": t.project}
        else:
            out[t.id] = {"why": "slots", "who": ""}
        if plan_ok(store, t, plans) and not held_for_owner(t) and deps_ok(store, t, cache, cfg.get("after_default")) and not blocker:
            add_claim(claims, t)  # like plan_launches: an older waiting task keeps its area
    return out


def log_waits(store: Store, cfg: dict[str, Any]) -> int:
    """Append to state/wait-log.jsonl each change of why a task does not start (after, area, release, project,
    slots, needs, plan, paused, next), and `started` when it stops waiting. Returns the number of lines."""
    last_path = state_dir() / "wait-last.json"
    try:
        last = json.loads(last_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        last = {}
    current = {tid: {"why": w["why"], "who": w["who"]} for tid, w in wait_reasons(store, cfg).items()}
    lines = [{"at": now(), "task": tid, **w} for tid, w in current.items() if last.get(tid) != w]
    lines += [{"at": now(), "task": tid, "why": "started", "who": ""} for tid in last if tid not in current]
    if lines:
        with (state_dir() / "wait-log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines))
        atomic_write(last_path, json.dumps(current))
    return len(lines)


# ---------------------------------------------------------------- prompts

MODE_TEXT = {
    "cases": "Do step `cases`: write the test cases (see your role file). Do not write test code in this step.",
    "tests": "Do step `tests`: automate your test cases on your hidden branch. E2E first. The author cannot see this branch.",
    "verify": "Do step `verify`: run your hidden tests against the author's work and walk the P1 cases. Verdict PASS or FAIL.",
    "review": "Do the review. The author's work is in the worktree below. Compare with the target branch.",
    "release": "Ship this task by the project's ship policy, then verify the live result.",
    "author": "Do the task as its author.",
}


def build_prompt(proj: Project, task: Task, lane: str, mode: str, wt: Path | None, branch: str | None, extra: str) -> str:
    f = fox_cmd()
    task_file = (proj.fox_dir / "tasks" / f"{task.id}.md").as_posix()
    lines = [
        f"Fox task {task.id}: {task.title}",
        f"Project: {proj.key}. Project root (your cwd): {proj.root.as_posix()}",
        f"Step: {task.step}. Your lane: {lane}. Round: {task.round}.",
        MODE_TEXT[mode],
        f"Task file: {task_file}. Read it first: Goal, Done when, Notes, Result.",
    ]
    if wt:
        lines.append(f"Your worktree: {wt.as_posix()} (branch {branch}). Change files and run git only in this worktree.")
    if task.repo:
        repo = proj.repo(task.repo)
        lines.append(f"Repo `{repo.key}`: target branch {repo.target}. Tests: {repo.test or 'see the project CLAUDE.md'}.")
        if repo.test and test_wrapper_on(load_config(), proj.key):
            fox = fox_cmd()
            lines.append(f'Tests: run "{fox} test {task.id} --lane {lane} --tier fast|full" (default full). '
                         f'Fast: {repo.test_fast or "none"}. Full: {repo.test}. '
                         f'REUSE and KNOWN-RED mean: do not run the suite again.')
        base = gitops.base_ref(repo, fetch=False)
        if base != repo.target:
            lines.append(f"The newest state of the target branch is `{base}` (local `{repo.target}` can be behind). "
                         f"Compare and rebase against `{base}`.")
        if wt and mode in ("author", "tests", "cases"):
            lines.append(f"To update your branch with the target branch, in your worktree: `git fetch origin`, then "
                         f"`git rebase origin/{repo.target}` (local `{repo.target}` if the repo has no remote; "
                         "`git merge` of the same branch is also allowed). Resolve the "
                         "conflicts and finish with `git rebase --continue`. Do not push: release pushes.")
        if mode == "release":
            lines.append(f"Ship policy: {repo.ship}. Live check: {repo.verify or 'see the project CLAUDE.md'}.")
            if task.pushed:
                lines.append(f"Fox records that this task was pushed at {task.pushed}. Do not push again unless the "
                             "commit is missing on the remote. Watch the deploy and verify the live result.")
            else:
                lines.append(f"You rebase the branch on `{base}` yourself and resolve additive conflicts (both sides add "
                             "code, routes, menu items, imports, migrations, change-log lines). Renumber migrations. "
                             f"Use `{f} rework {task.id} --lane {lane} --rebase` only for a conflict you cannot resolve safely.")
                lines.append(f"Right after the push or merge to {repo.target} succeeds, run `{f} pushed {task.id} --lane {lane}`. "
                             "It frees the repo release lock, so the next release can start while you watch the deploy. "
                             "If a newer deploy contains your commit, verify on that deploy.")
    if mode == "author" and flow.hidden_qa(task):
        lines.append(f"QA test code is hidden from you until verify. Never read {gitops.wt_path(proj, task.id + '-qa').as_posix()} or branch {gitops.qa_branch(task)}.")
    if extra:
        lines.append(extra)
    if asking.autonomy_of(proj, load_config(), task) > 1:  # level 1 prompts stay as they were
        lines.append(f"If you must ask and a reversible default exists: `{f} ask {task.id} --lane {lane} \"<question>\" "
                     "--default \"<default>\" --undo \"<how to revert>\" --class <choice|scope|money|secrets|destructive|security|legal|publish|gate|access>`. "
                     "No default for a hard class. If it prints CONTINUE, do not stop: use the default and list it under Decisions.")
    if results.result_format(load_config()) != "off":
        body = ["   <your result in STE, with [verified]/[assumed] marks. Keys at line start; a value or `none`:>"]
        body += ["   " + ln for ln in results.template(task, lane, mode).splitlines()]
    else:
        body = ["   <your result in STE, with [verified]/[assumed] marks>"]
    lines += [
        "",
        f"The fox command is: {f}",
        "Finish with exactly these commands:",
        f"1. {f} result {task.id} --lane {lane} <<'EOF'",
        *body,
        "   EOF",
        f"2. One of: {f} done {task.id} --lane {lane}"
        + (f" | {f} rework {task.id} --lane {lane} <<'EOF' <what must change> EOF" if task.step in ("verify", "release") else "")
        + f" | {f} ask {task.id} --lane {lane} \"<question for the owner>\"",
        "Then stop. Do not start other tasks.",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- launching

def prepare(proj: Project, task: Task, lane: str, mode: str) -> tuple[Path | None, str | None, str]:
    """Create the worktree this lane works in. Returns (worktree, branch, extra prompt text)."""
    if not task.code or not task.repo:
        out = proj.fox_dir / "out"
        out.mkdir(parents=True, exist_ok=True)
        return None, None, f"Write deliverables to {out.as_posix()}/{task.id}-*. Do not change project files."
    repo = proj.repo(task.repo)
    if mode in ("cases", "tests"):
        wt = gitops.ensure_worktree(proj, repo, f"{task.id}-qa", gitops.qa_branch(task), gitops.base_ref(repo))
        return wt, gitops.qa_branch(task), ""
    if mode in ("author", "review"):
        wt = gitops.ensure_worktree(proj, repo, task.id, gitops.author_branch(task), gitops.base_ref(repo))
        return wt, gitops.author_branch(task), ""
    if mode == "verify":
        wt, note = gitops.build_verify_worktree(proj, repo, task)
        qa_wt = gitops.wt_path(proj, f"{task.id}-qa").as_posix()
        return wt, gitops.verify_branch(task), (
            f"{note} If a test is wrong, fix it in {qa_wt} (branch {gitops.qa_branch(task)}), commit there, "
            "and merge it again here."
        )
    if mode == "release":
        branch = gitops.verify_branch(task) if flow.hidden_qa(task) else gitops.author_branch(task)
        name = f"{task.id}-verify" if flow.hidden_qa(task) else task.id
        wt = gitops.ensure_worktree(proj, repo, name, branch, gitops.base_ref(repo))
        return wt, branch, ""
    raise FoxError(f"unknown mode {mode}")


def claude_exe() -> str:
    """Real claude executable. An npm .cmd shim would pass arguments through cmd.exe, which breaks
    multi-line prompts and JSON, so resolve the shim to the binary it calls."""
    override = load_config().get("claude_path")
    if override:
        return str(override)
    exe = shutil.which("claude")
    if not exe:
        raise FoxError("claude CLI not found on PATH (or set claude_path in config.local.yaml)")
    if exe.lower().endswith((".cmd", ".bat")):
        real = resolve_shim(Path(exe))
        if real:
            return real
        raise FoxError(f"{exe} is a cmd shim; set claude_path in /path/to/fox-os/config.local.yaml to the real claude.exe")
    return exe


def resolve_shim(shim: Path) -> str | None:
    import re

    try:
        text = shim.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for m in re.finditer(r'"(?:%dp0%|%~dp0)[\\/]*([^"%]+?\.exe)"', text, re.I):
        cand = shim.parent / m.group(1)
        if cand.exists():
            return str(cand)
    return None


def build_command(proj: Project, task: Task, lane: str, mode: str, session: str, prompt: str, cfg: dict[str, Any]) -> list[str]:
    agent = "reviewer" if lane == "reviewer" else lane
    if cfg.get("runner") == "cmd":
        return build_cmd_command(proj, task, lane, agent, prompt, cfg)
    settings = {
        "env": {
            "FOX_HOME": fox_home().as_posix(), "FOX_TASK": task.id, "FOX_LANE": lane,
            "FOX_STEP": task.step, "FOX_PROJECT": proj.key, "FOX_SESSION": session,
        },
        # Claude Code's own guard lets background sessions write only inside a Claude worktree.
        # Fox makes its own worktrees, and lanes without one (researcher, writer) write .fox/out.
        # The fox guard hook limits writes to the lane's worktree and .fox/out instead.
        "worktree": {"bgIsolation": "none"},
    }
    cmd = [
        claude_exe(), "--bg",
        "--session-id", session,
        "-n", f"{task.id} {lane}",
        "--agent", f"fox:{agent}",
        "--plugin-dir", (fox_home() / "plugins" / "fox").as_posix(),
        "--permission-mode", str(cfg["permission_mode"]),
        "--settings", json.dumps(settings),
        "--allowedTools", f"Bash({fox_cmd()}:*)",
    ]
    model = cfg.get("models", {}).get(agent) if isinstance(cfg.get("models"), dict) else None
    if model:
        cmd += ["--model", str(model)]
    cmd += ["--", prompt]
    return cmd


def build_cmd_command(proj: Project, task: Task, lane: str, agent: str, prompt: str, cfg: dict[str, Any]) -> list[str]:
    """Argv for `runner: cmd` (any agent CLI). `runner_cmd` is a list; placeholders: {prompt_file},
    {prompt} (the full text), {cwd} (project root), {task_id}, {lane}, {role_file}. The prompt goes to a file under state/prompts/."""
    tpl = cfg.get("runner_cmd")
    if not isinstance(tpl, list) or not tpl or not all(isinstance(x, str) for x in tpl):
        raise FoxError("runner: cmd needs runner_cmd: a YAML list of strings in config.local.yaml")
    plugin = fox_home() / "plugins" / "fox"
    role_file = (plugin / "agents" / f"{agent}.md").as_posix()
    header = (f"Your role file: {role_file}. Your shared contract: {(plugin / 'skills' / 'task-protocol' / 'SKILL.md').as_posix()}. "
              "Read both first and follow them. Skill names in the role file mean folders under "
              f"{(plugin / 'skills').as_posix()}.\n\n")
    folder = state_dir() / "prompts"
    folder.mkdir(parents=True, exist_ok=True)
    pfile = folder / f"{task.id}-{lane}.md"
    pfile.write_text(header + prompt, encoding="utf-8")
    values = {"prompt": header + prompt, "prompt_file": pfile.as_posix(), "cwd": proj.root.as_posix(), "task_id": task.id,
              "lane": lane, "role_file": role_file}
    try:
        return [x.format(**values) for x in tpl]
    except (KeyError, IndexError, ValueError) as exc:
        raise FoxError(f"runner_cmd has a bad placeholder: {exc}") from exc


def clean_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
        env.pop(key, None)
    return env


Runner = Callable[[list[str], Path], str]


def run_bg(cmd: list[str], cwd: Path) -> str:
    proc = subprocess.run(cmd, cwd=str(cwd), env=clean_env(), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120,
                          creationflags=no_window_flags())
    if proc.returncode != 0:
        raise FoxError(f"claude --bg failed ({proc.returncode}): {(proc.stderr or proc.stdout).strip()[:500]}")
    return proc.stdout.strip()


def run_dry(cmd: list[str], cwd: Path) -> str:
    with (state_dir() / "launches.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": now(), "cwd": str(cwd), "cmd": cmd}) + "\n")
    return "dry-run"


def run_cmd(cmd: list[str], cwd: Path) -> str:
    """Start the configured agent command detached and return at once. The agent reports through the fox CLI."""
    log = state_dir() / "prompts"
    log.mkdir(parents=True, exist_ok=True)
    with (log / "runner.log").open("ab") as fh:
        proc = subprocess.Popen(cmd, cwd=str(cwd), env=clean_env(), stdin=subprocess.DEVNULL,
                                stdout=fh, stderr=fh, creationflags=no_window_flags())
    return f"cmd pid {proc.pid}"


def runner_from_config(cfg: dict[str, Any]) -> Runner:
    kind = cfg.get("runner")
    return run_dry if kind == "dry" else run_cmd if kind == "cmd" else run_bg


BG_ID_RE = re.compile(r"backgrounded\W+([0-9a-f]{8})\b|\b([0-9a-f]{8})-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)


def parse_bg_id(out: str) -> str | None:
    """Short id that `claude --bg` prints ("backgrounded · 46d1578d · APP-17 release").

    Claude Code gives a background session its own session id; the `--session-id` fox passes is
    not the id `claude agents` lists. Fox keys liveness and the guard on this short id instead."""
    m = BG_ID_RE.search(out or "")
    return (m.group(1) or m.group(2)).lower() if m else None


def live_state(info: dict[str, Any]) -> str:
    return str(info.get("state") or info.get("status") or "").lower()


def quiet_minutes(task: Task, lane: str, info: dict[str, Any], reg: dict[str, dict[str, Any]]) -> int | None:
    """Minutes without progress of a lane session that is listed as state "working" but status not working
    (for example status "idle"). None when the listing shows no such mismatch, or when the task waits on the owner.

    Progress = the latest of: task `updated`, lane launch time, registry start time, last write of the session
    transcript. Each can only make the session look more active, never less."""
    status = str(info.get("status") or "").lower()
    if str(info.get("state") or "").lower() not in WORKING_STATES or not status or status in WORKING_STATES:
        return None
    if (task.status == "check" and task.check == "question") or task.needs_open or any(q.get("state") == "open" for q in task.questions):
        return None
    sid = task.sessions.get(lane, "")
    marks = [parse_time(task.updated), parse_time(task.started.get(lane)), parse_time((reg.get(sid) or {}).get("started")),
             watchdog.transcript_mtime(sid)]
    seen = [m for m in marks if m is not None]
    if not seen:
        return None
    return max(0, int((dt.datetime.now() - max(seen)).total_seconds() // 60))


def effective_state(info: dict[str, Any], task: Task, lane: str, reg: dict[str, dict[str, Any]], cfg: dict[str, Any]) -> str:
    """`live_state`, but a "working" session whose status is idle (or another non-working status) and that made
    no progress for `idle_grace_minutes` counts as that status. Anything else is unchanged."""
    state = live_state(info)
    grace = int(cfg.get("idle_grace_minutes", 20))
    if grace > 0 and state in WORKING_STATES:
        quiet = quiet_minutes(task, lane, info, reg)
        if quiet is not None and quiet >= grace:
            return str(info.get("status") or "").lower()
    return state


def same_dir(a: Any, b: Path) -> bool:
    return str(a or "").replace("\\", "/").rstrip("/").lower() == b.as_posix().rstrip("/").lower()


def find_live(task: Task, lane: str, root: Path, live: dict[str, dict[str, Any]] | None,
              reg: dict[str, dict[str, Any]] | None = None, since: str | None = None) -> str | None:
    """Live, unfinished background session that works on this task lane, or None.

    Match order: the recorded session id, its short `claude --bg` id from the registry, then the
    session name "<id> <lane>" in the project root (sessions started before fox recorded short ids).
    `since`: ignore sessions that started earlier than this lane launch (old rounds)."""
    if not live:
        return None
    reg = load_registry() if reg is None else reg
    sid = task.sessions.get(lane, "")
    bg = str((reg.get(sid) or {}).get("bg") or "")
    if reg.get(sid, {}).get("stopped"):  # stopped by fox (stuck recovery): a lingering listing is not a live session
        return None
    limit = parse_time(since)
    floor = (limit.timestamp() - 120) * 1000 if limit else None  # 2 min slack for clock and launch time
    name = f"{task.id} {lane}"
    for lsid, info in sorted(live.items(), key=lambda kv: -float(kv[1].get("startedAt") or 0)):
        # The lane's own session counts while `claude agents` lists it, in any state: an idle
        # session can wait for a background command and continue (design rule since day 1).
        if sid and lsid == sid:
            return lsid
        if bg and (lsid.lower().startswith(bg) or str(info.get("id", "")).lower() == bg):
            return lsid
        # By name only while it is actively working: a "blocked" or idle leftover of an old step
        # must not hold the lane forever.
        if live_state(info) in WORKING_STATES and info.get("name") == name and same_dir(info.get("cwd"), root):
            started = float(info.get("startedAt") or 0)
            if floor is None or started >= floor:
                return lsid
    return None


def launch(store: Store, item: Launch, cfg: dict[str, Any], runner: Runner,
           live: dict[str, dict[str, Any]] | None = None) -> str:
    proj = store.project(item.task.project)
    with global_lock():
        task = store.get(item.task.id)
        if task.lanes.get(item.lane) != "todo" or task.status in ("check", "done"):
            return f"{task.id} {item.lane}: skipped (state changed)"
        running = find_live(task, item.lane, proj.root, live, since=task.started.get(item.lane))
        if running:
            old_sid = task.sessions.get(item.lane, "")
            state = effective_state((live or {}).get(running, {}), task, item.lane, load_registry(), cfg)
            if (old_sid and live_id(old_sid, load_registry().get(old_sid) or {}, live or {}) == running
                    and state in STOPPABLE_STATES):
                # the lane starts again (owner answer, note, rework, recovery) but its old session is blocked or idle:
                # stop that one session first, or it would hold the lane for ever
                if not stop_registered(task, old_sid, state, "the lane starts again", f"stopped the old {item.lane} session ({state}); the lane starts again."):
                    store.save(task)
                    return f"{task.id} {item.lane}: old session {running[:8]} ({state}) not stopped yet, retry next tick"
            else:
                # a session of this lane still works (relaunch after a false "lost", or a failed launch that started)
                return f"{task.id} {item.lane}: skipped, session {running[:8]} still runs this lane"
        session = str(uuid.uuid4())
        try:
            wt, branch, extra = prepare(proj, task, item.lane, item.mode)
        except gitops.WorktreeBusy as exc:
            return _worktree_busy(store, item, str(exc))
        except FoxError as exc:
            return _launch_failed(store, item, f"cannot prepare the worktree: {exc}")
        if task.wt_fails:
            task = store.get(item.task.id)
            task.wt_fails, task.wt_fail_at = 0, None
            store.save(task)
        prompt = build_prompt(proj, task, item.lane, item.mode, wt, branch, extra)
        cmd = build_command(proj, task, item.lane, item.mode, session, prompt, cfg)
        task.lanes[item.lane] = "doing"  # type: ignore[assignment]
        task.sessions[item.lane] = session
        task.started[item.lane] = now()
        if item.mode == "release" or (item.mode == "author" and task.code):
            task.branch = branch
        store.save(task)
        info = {
            "task": task.id, "lane": item.lane, "mode": item.mode, "project": proj.key,
            "root": proj.root.as_posix(), "worktree": wt.as_posix() if wt else None,
            "qa_worktree": gitops.wt_path(proj, f"{task.id}-qa").as_posix() if flow.hidden_qa(task) else None,
            "qa_branch": gitops.qa_branch(task) if flow.hidden_qa(task) else None,
            "target": proj.repo(task.repo).target if task.repo else None,
            "deny": proj.deny, "started": now(),
        }
        register(session, info)
    try:
        out = runner(cmd, proj.root)
    except Exception as exc:
        with global_lock():
            task = store.get(item.task.id)
            if task.lanes.get(item.lane) == "doing" and task.sessions.get(item.lane) == session:
                task.lanes[item.lane] = "todo"  # type: ignore[assignment]
                store.save(task)
            return _launch_failed(store, item, f"launch of {item.lane} failed: {exc}")
    bg = parse_bg_id(out)
    if bg:
        with global_lock():
            register(session, {**info, "bg": bg})
    return f"{item.task.id} {item.lane} ({item.mode}): started {(bg or session)[:8]} {out[:60]}"


WT_BUSY_TICKS = 3
WT_BUSY_GAP = 15  # seconds: two launch tries inside one burst of ticks count as one failed tick


def _worktree_busy(store: Store, item: Launch, why: str) -> str:
    """A stale worktree folder could not be removed. Not a worker failure: the lane stays `todo` and
    the next tick tries again. After 3 failed ticks the owner gets one clear question. Caller holds the lock."""
    task = store.get(item.task.id)
    last = parse_time(task.wt_fail_at)
    if last is not None and (dt.datetime.now() - last).total_seconds() < WT_BUSY_GAP:
        return f"{task.id} {item.lane}: worktree folder busy, retry next tick"
    task.wt_fails += 1
    task.wt_fail_at = now()
    if task.wt_fails == 1:
        task.append("Notes", f"- {now()} fox: {why} Fox retries on the next ticks.")
    if task.wt_fails >= WT_BUSY_TICKS:
        task.append("Notes", f"- {now()} QUESTION from fox (system problem, not a worker question): {why} "
                             f"Fox tried {task.wt_fails} ticks. Fix the folder, then answer; the lane starts again.")
        flow.to_check(task, "question")
    store.save(task)
    return f"{task.id} {item.lane}: worktree folder busy ({task.wt_fails}/{WT_BUSY_TICKS}): {why}"


def _launch_failed(store: Store, item: Launch, why: str) -> str:
    """Count a failed launch. After 3 the task goes to the owner instead of failing every tick.
    The caller holds the global lock."""
    task = store.get(item.task.id)
    task.attempts += 1
    task.append("Notes", f"- {now()} fox: {why}")
    if task.attempts >= 3:
        flow.to_check(task, "question")
    store.save(task)
    return f"{item.task.id} {item.lane}: launch FAILED: {why}"


# ---------------------------------------------------------------- liveness

FINISHED_STATES = {"idle", "done", "completed", "finished", "exited", "stopped", "failed", "error"}
WORKING_STATES = {"working", "busy", "running", "starting"}

STOPPABLE_STATES = FINISHED_STATES | {"blocked", "waiting"}  # never "working"
STOP_RETRY_SECONDS = 15  # a failed `claude stop` is not tried again sooner than this


def run_stop(short: str) -> tuple[bool, str]:
    """`claude stop <short id>`. Injectable runner: tests replace it. With `runner: dry` nothing is run."""
    if load_config().get("runner") == "dry":
        with (state_dir() / "stops.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": now(), "stop": short}) + "\n")
        return True, "dry-run"
    try:
        proc = subprocess.run([claude_exe(), "stop", short], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=60, env=clean_env(), check=False, creationflags=no_window_flags())
    except (OSError, FoxError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    rc = getattr(proc, "returncode", 0)
    return rc == 0, str(getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()[:200]


def stop_registered(task: Task, sid: str, state: str, why: str, note: str | None = None) -> bool:
    """Stop one session that Fox registered for `task`, only when it does not work. True = stopped.

    Refuses a session that is not in the registry, belongs to another task, or is `working`. On a failed stop
    it adds one note to `task` (the caller saves it) and keeps `stop_failed` in the registry, so the next try
    waits `STOP_RETRY_SECONDS`. The caller holds the global lock."""
    reg = load_registry()
    entry = reg.get(sid)
    if not entry or str(entry.get("task")) != task.id or state in WORKING_STATES or state not in STOPPABLE_STATES:
        return False
    failed = parse_time(entry.get("stop_failed"))
    if failed is not None and (dt.datetime.now() - failed).total_seconds() < STOP_RETRY_SECONDS:
        return False
    short = str(entry.get("bg") or sid[:8])
    ok, err = run_stop(short)
    if ok:
        entry["stopped"] = now()
        entry.pop("stop_failed", None)
        register(sid, entry)
        if note:
            task.append("Notes", f"- {now()} fox: {note}")
        return True
    if not entry.get("stop_noted"):
        entry["stop_noted"] = now()
        task.append("Notes", f"- {now()} fox: could not stop the old {entry.get('lane')} session {short} ({state}) before {why}: "
                             f"{err or 'claude stop failed'}. The lane keeps its state; Fox tries again on the next tick. "
                             f"Fallback: `claude stop {short}`.")
    entry["stop_failed"] = now()
    register(sid, entry)
    return False


def active_sessions() -> dict[str, dict[str, Any]] | None:
    """sessionId -> info from `claude agents --json`; None when it cannot be read."""
    try:
        proc = subprocess.run([claude_exe(), "agents", "--json"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=30, env=clean_env(),
                              creationflags=no_window_flags())
        data = json.loads(proc.stdout)
    except Exception:
        return None
    if not isinstance(data, list):
        return None
    return {str(s.get("sessionId")): s for s in data if isinstance(s, dict) and s.get("sessionId")}


def live_id(sid: str, info: dict[str, Any], live: dict[str, dict[str, Any]]) -> str | None:
    """The `claude agents` session id of a registry entry (fox session id or its short bg id)."""
    if sid in live:
        return sid
    bg = str(info.get("bg") or "").lower()
    if bg:
        for lsid, linfo in live.items():
            if lsid.lower().startswith(bg) or str(linfo.get("id", "")).lower() == bg:
                return lsid
    return None


def lane_live_state(store: Store, t: Task, lane: str, live: dict[str, dict[str, Any]], reg: dict[str, dict[str, Any]]) -> str:
    """Live state ("working", "idle", "blocked", ...) of the session that runs a lane; "" when none."""
    sid = t.sessions.get(lane, "")
    lsid = live_id(sid, reg.get(sid) or {}, live) if sid else None
    if not lsid:
        try:
            lsid = find_live(t, lane, store.project(t.project).root, live, reg, since=t.started.get(lane))
        except FoxError:
            lsid = None
    if not lsid or lsid not in live:
        return ""
    return effective_state(live[lsid], t, lane, reg, load_config())


def reap(store: Store, cfg: dict[str, Any], live: dict[str, dict[str, Any]] | None) -> list[str]:
    """Lanes marked doing whose session is gone or finished: relaunch, after 3 attempts ask the owner."""
    if live is None:
        return []
    grace = dt.timedelta(minutes=int(cfg["lost_after_minutes"]))
    reg = load_registry()
    msgs: list[str] = []
    for t in store.tasks():
        for lane, state in t.lanes.items():
            if state != "doing":
                continue
            sid = t.sessions.get(lane, "")
            started = parse_time(t.started.get(lane)) or dt.datetime.now()
            if dt.datetime.now() - started < grace:
                continue
            try:
                root = store.project(t.project).root
            except FoxError:
                continue
            lsid = find_live(t, lane, root, live, reg, since=t.started.get(lane))
            if lsid:
                msg = _recover_stuck(store, cfg, t, lane, sid, lsid, live[lsid], reg)
                if msg:
                    msgs.append(msg)
                continue
            with global_lock():
                task = store.get(t.id)
                if task.lanes.get(lane) != "doing" or task.sessions.get(lane) != sid:
                    continue
                task.attempts += 1
                task.lanes[lane] = "todo"  # type: ignore[assignment]
                if task.attempts >= 3:
                    task.append("Notes", f"- {now()} fox: {lane} session ended 3 times without finishing. "
                                         f"Check `claude logs {(reg.get(sid) or {}).get('bg') or sid[:8]}`.")
                    flow.to_check(task, "question")
                    msgs.append(f"{task.id} {lane}: lost 3 times -> question")
                else:
                    msgs.append(f"{task.id} {lane}: session lost, will restart")
                store.save(task)
    return msgs


def _recover_stuck(store: Store, cfg: dict[str, Any], t: Task, lane: str, sid: str, lsid: str,
                   info: dict[str, Any], reg: dict[str, dict[str, Any]]) -> str | None:
    """A live session that is idle or blocked for `stuck_after_minutes` (it ended its turn but the lane
    is still `doing`): stop only that session and set the lane to `todo`, so the next launch relaunches it.
    After `stuck_recoveries` automatic recoveries of a lane, ask the owner instead."""
    state = live_state(info)
    stale = effective_state(info, t, lane, reg, cfg) != state  # listed "working" but status idle, no progress for the grace time
    w = watchdog.load_watch().get(f"{t.id}:{lane}") or {}
    if stale:
        state = str(info.get("status") or "").lower()
        w = {"state": state, "session": sid, "since": now()}  # the grace time is already measured from task and transcript
    if state not in watchdog.STUCK_STATES or w.get("state") != state or w.get("session") != sid:
        return None
    if state == "blocked" and (t.status == "check" and t.check == "question" or any(q.get("state") == "open" for q in t.questions)):
        return None  # the task waits on an owner question: the blocked session is not touched
    idle = watchdog.minutes_since(w.get("since"), dt.datetime.now())
    wait = int(cfg.get("blocked_grace_minutes", 15)) if state == "blocked" else int(cfg.get("stuck_after_minutes", 30))
    if stale:
        idle, wait = quiet_minutes(t, lane, info, reg) or 0, 0
    if idle < wait:
        return None
    limit = int(cfg.get("stuck_recoveries", 2))
    with global_lock():
        task = store.get(t.id)
        if task.lanes.get(lane) != "doing" or task.sessions.get(lane) != sid:
            return None
        short = str((reg.get(sid) or {}).get("bg") or lsid[:8])
        if not stop_registered(task, sid, state, "the stuck-lane recovery"):
            store.save(task)  # a failed stop keeps the lane `doing`; the next tick tries again
            return f"{task.id} {lane}: stuck {idle} min ({state}), stop failed or too soon, retry next tick"
        done = task.recoveries.get(lane, 0)
        task.lanes[lane] = "todo"  # type: ignore[assignment]
        if done >= limit:
            task.append("Notes", f"- {now()} fox: {lane} session was {state} for {idle} min with the lane unfinished, "
                                 f"{done} automatic recoveries did not help. Check `claude logs {short}` and the lane result. "
                                 f"QUESTION to owner: answer to try again, or cancel.")
            flow.to_check(task, "question")
            store.save(task)
            return f"{task.id} {lane}: stuck again after {done} recoveries -> question"
        task.recoveries[lane] = done + 1
        task.append("Notes", f"- {now()} fox: {lane} session was {state} for {idle} min with the lane unfinished. "
                             f"Stopped it; the lane restarts (recovery {done + 1} of {limit}).")
        store.save(task)
        return f"{task.id} {lane}: stuck {idle} min ({state}), stopped, will restart ({done + 1}/{limit})"


def cleanup(store: Store, live: dict[str, dict[str, Any]] | None) -> list[str]:
    """Stop idle background sessions of lanes that already finished, so they do not pile up."""
    if not live:
        return []
    msgs: list[str] = []
    reg = load_registry()
    tasks = {t.id: t for t in store.tasks()}
    for sid, info in reg.items():
        lsid = live_id(sid, info, live)
        if not lsid or info.get("stopped"):
            continue
        task = tasks.get(str(info.get("task")))
        lane = str(info.get("lane"))
        still_running = task is not None and task.lanes.get(lane) == "doing" and task.sessions.get(lane) == sid
        if not still_running and live_state(live[lsid]) in FINISHED_STATES:
            if not run_stop(str(info.get("bg") or lsid[:8]))[0]:
                continue  # retried on the next tick
            info["stopped"] = now()
            register(sid, info)
            msgs.append(f"stopped finished session {lsid[:8]} ({info.get('task')} {lane})")
    return msgs


def cleanup_closed(store: Store, cfg: dict[str, Any], live: dict[str, dict[str, Any]] | None) -> list[str]:
    """A closed task (resolution set: shipped, accepted, cancelled, auto-closed) keeps no sessions: stop its
    registered sessions that do not work (blocked or idle), `closed_session_cleanup_minutes` after the last task
    update, and write one note. Only sessions in the registry whose `task` is this task; never a working one."""
    delay = int(cfg.get("closed_session_cleanup_minutes", 10))
    if not live or delay <= 0:
        return []
    msgs: list[str] = []
    reg = load_registry()
    tasks = {t.id: t for t in store.tasks()}
    for sid, info in reg.items():
        lsid = live_id(sid, info, live)
        t = tasks.get(str(info.get("task")))
        if not lsid or info.get("stopped") or t is None or not t.resolution:
            continue
        if watchdog.minutes_since(t.updated, dt.datetime.now()) < delay:
            continue
        state = live_state(live[lsid])
        if state not in STOPPABLE_STATES:
            continue
        with global_lock():
            task = store.get(t.id)
            if not task.resolution:
                continue
            before = task.section("Notes")
            if stop_registered(task, sid, state, "closing", f"task is closed ({task.resolution}): stopped its leftover {info.get('lane')} session ({state})."):
                msgs.append(f"{task.id}: closed, stopped {state} session {lsid[:8]} ({info.get('lane')})")
            if task.section("Notes") != before:  # a plain retry must not bump `updated`: the delay counts from the close
                store.save(task)
    return msgs


def stop_sessions(task: Task) -> None:
    reg = load_registry()
    for sid in task.sessions.values():
        short = str((reg.get(sid) or {}).get("bg") or sid[:8])
        try:
            subprocess.run([claude_exe(), "stop", short], capture_output=True, env=clean_env(), check=False,
                           creationflags=no_window_flags())
        except (OSError, FoxError):
            pass  # nothing to stop (dry runner, no claude): the lanes restart anyway


# ---------------------------------------------------------------- tick

def tick(store: Store | None = None, runner: Runner | None = None, live: Any = "auto") -> list[str]:
    store = store or Store()
    cfg = load_config()
    runner = runner or runner_from_config(cfg)
    msgs = [f"auto-closed {i}" for i in flow.autoclose(store, int(cfg["check_autoclose_days"]))]
    try:
        msgs += flow.apply_due_defaults(store)  # runs while paused too: the timer is not a launch
    except Exception as exc:  # a failed default must never stop launches; the question keeps waiting
        msgs.append(f"default answers failed: {exc}")
    if live == "auto":
        current = active_sessions() if cfg.get("runner") not in ("dry", "cmd") else None  # cmd: no session list, no auto-recovery
    else:
        current = live
    msgs += reap(store, cfg, current)
    msgs += cleanup(store, current)
    msgs += cleanup_closed(store, cfg, current)
    if current is not None:
        reg = load_registry()
        watchdog.observe(store, current, lambda t, lane: lane_live_state(store, t, lane, current, reg))
    try:
        log_waits(store, cfg)
    except Exception:  # a log failure must never stop launches
        pass
    if paused():
        return msgs + ["paused: no new launches (fox resume)"]
    for item in plan_launches(store, cfg):
        try:
            msgs.append(launch(store, item, cfg, runner, current))
        except FoxError as exc:
            msgs.append(f"{item.task.id} {item.lane}: {exc}")
    return msgs


def restart(store: Store, task_id: str) -> str:
    with global_lock():
        task = store.get(task_id)
        doing = [k for k, v in task.lanes.items() if v == "doing"]
        old = task.model_copy(update={"sessions": {k: task.sessions[k] for k in doing if k in task.sessions}})
        for k in doing:
            task.lanes[k] = "todo"  # type: ignore[assignment]
        store.save(task)
    stop_sessions(old)
    return f"{task_id}: {', '.join(doing) or 'nothing'} will restart on the next tick"


def main_python() -> str:
    return sys.executable
