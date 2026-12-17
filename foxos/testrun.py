"""`fox test`: run the project's test command in a lane's worktree, keep the output in a log file,
print a short summary, reuse green runs and remember red runs. See docs/DESIGN.md (test runs).

The command comes from the project's `project.yaml` (`test:` and `test_fast:`). The CLI takes no free
arguments on purpose: `fox` is allowed without a permission prompt, so free arguments would bypass it."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from . import gitops
from .config import FoxError, Repo, state_dir
from .store import Store, Task, global_lock, now
from .winproc import is_windows, no_window_flags

MAX_LINES = 40  # most lines `fox test` prints
HEAD_LINES = 15  # failure lines shown
TAIL_LINES = 5  # summary lines shown after the failures
UNKNOWN_TAIL = 30  # lines shown when the output format is not known
LOGS_KEEP = 10  # log files kept per task
RED_KEEP = 3  # red records kept per task
LINE_MAX = 200
LONGEST_SHOWN = 5  # longest commands listed by `fox test-report`

FAIL_LINE = re.compile(r"^(FAILED|ERROR) |^E {3}|^\s*(FAIL|✕|×)\s|^\s+\d+\) ")


def log_path() -> Path:
    return state_dir() / "test-log.jsonl"


def append_log(row: dict[str, Any]) -> None:
    """One line per `fox test` call. The data to measure the pilot; a failure to write never fails the run."""
    try:
        with log_path().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def read_log() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        text = log_path().read_text(encoding="utf-8")
    except OSError:
        return rows
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


# ---------------------------------------------------------------- shell and process

def find_bash() -> str | None:
    """Git Bash on Windows (the WSL launcher in System32 is not it), `bash` elsewhere."""
    if is_windows():
        git = shutil.which("git")
        if git:
            for root in list(Path(git).resolve().parents)[:3]:  # ...\Git\cmd, ...\Git\mingw64\bin
                for rel in ("bin/bash.exe", "usr/bin/bash.exe"):
                    cand = root / rel
                    if cand.exists():
                        return str(cand)
        return None
    return shutil.which("bash")


def kill_tree(proc: subprocess.Popen[bytes]) -> None:
    try:
        if is_windows():
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=no_window_flags(), timeout=20)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def run_command(cmd: str, cwd: Path, env: dict[str, str], logfile: Path, timeout_s: float, shell: str) -> tuple[int, bool]:
    """Run `cmd` in `cwd`; all output (bytes) goes to `logfile`. Returns (exit code, timed out)."""
    bash = find_bash() if shell in ("auto", "bash") else None
    if shell == "bash" and not bash:
        raise FoxError("test_shell is bash but no bash was found")
    kwargs: dict[str, Any] = {"cwd": str(cwd), "env": env, "stdin": subprocess.DEVNULL, "stderr": subprocess.STDOUT}
    if is_windows():
        kwargs["creationflags"] = no_window_flags()
    else:
        kwargs["start_new_session"] = True
    with logfile.open("wb") as out:
        kwargs["stdout"] = out
        if bash:
            proc = subprocess.Popen([bash, "-c", cmd], **kwargs)
        else:
            proc = subprocess.Popen(cmd, shell=True, **kwargs)  # noqa: S602 - cmd.exe fallback; cmd is the project's own test command
        try:
            code = proc.wait(timeout=timeout_s)
            return code, False
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                pass
            return 124, True


# ---------------------------------------------------------------- summary

def _clip(line: str) -> str:
    line = line.rstrip()
    return line if len(line) <= LINE_MAX else line[:LINE_MAX - 3] + "..."


def failure_lines(lines: list[str]) -> list[str]:
    return [_clip(x) for x in lines if FAIL_LINE.search(x)]


def failed_ids(lines: list[str]) -> list[str]:
    """Test ids from pytest `FAILED path::name - reason` lines (first 20)."""
    ids: list[str] = []
    for x in lines:
        if x.startswith("FAILED ") or x.startswith("ERROR "):
            token = x.split(None, 2)[1] if len(x.split(None, 2)) > 1 else ""
            if token and token not in ids:
                ids.append(token)
    return ids[:20]


def summarize(header: str, text: str, passed: bool, extra: list[str] | None = None) -> list[str]:
    """At most MAX_LINES lines: header, extra notes, then (on failure) failures and the tail of the log."""
    lines = text.splitlines()
    out = [header, *(extra or [])]
    if passed:
        out += [_clip(x) for x in lines[-2:] if x.strip()]
        return out[:MAX_LINES]
    fails = failure_lines(lines)
    if fails:
        out += fails[:HEAD_LINES]
        if len(fails) > HEAD_LINES:
            out.append(f"... {len(fails) - HEAD_LINES} more failure lines, see the log")
        out += [_clip(x) for x in lines[-TAIL_LINES:]]
    else:
        out += [_clip(x) for x in lines[-UNKNOWN_TAIL:]]
    return out[:MAX_LINES]


# ---------------------------------------------------------------- git inputs

def changed_paths(repo: Repo, path: Path) -> tuple[str, list[str]]:
    """(base ref, paths changed since the base: committed, unstaged, staged and untracked)."""
    base = gitops.base_ref(repo, fetch=False)
    found: set[str] = set()
    for args in (("diff", "--name-only", f"{base}...HEAD"), ("diff", "--name-only", "HEAD"),
                 ("ls-files", "--others", "--exclude-standard")):
        proc = gitops.git(path, *args, check=False)
        if proc.returncode == 0:
            found.update(x.strip() for x in proc.stdout.splitlines() if x.strip())
    return base, sorted(found)


def prune_logs(folder: Path) -> None:
    logs = sorted(folder.glob("*.log"), key=lambda p: p.stat().st_mtime)
    for old in logs[:-LOGS_KEEP]:
        try:
            old.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- records

def _is_full_green(g: dict[str, Any], repo: Repo) -> bool:
    tier = g.get("tier")
    return tier == "full" or (tier is None and g.get("cmd") == repo.test)


def find_green(task: Task, repo: Repo, tree: str) -> dict[str, Any] | None:
    for g in reversed(task.green):
        if g.get("tree") == tree and _is_full_green(g, repo):
            return g
    return None


def find_red(task: Task, tree: str) -> dict[str, Any] | None:
    for r in reversed(task.red):
        if r.get("tree") == tree and r.get("tier") == "full":
            return r
    return None


def record(store: Store, task_id: str, repo: Repo, lane: str, sha: str, tree: str, passed: bool, log: str,
           failed: list[str]) -> str | None:
    """Store a full run. Green replaces a red record of the tree and the reverse. Returns a note about the same
    failures on an earlier tree (likely the environment), or None."""
    from .flow import GREEN_KEEP, _active_lane  # late: flow imports store like this module

    with global_lock():
        task = store.get(task_id)
        _active_lane(task, lane)
        task.green = [g for g in task.green if g.get("tree") != tree or not _is_full_green(g, repo)]
        task.red = [r for r in task.red if not (r.get("tree") == tree and r.get("tier") == "full")]
        same: str | None = None
        if passed:
            task.green.append({"tree": tree, "sha": sha, "cmd": repo.test, "tier": "full", "lane": lane, "at": now()})
            task.green = task.green[-GREEN_KEEP:]
        else:
            for r in reversed(task.red):
                if failed and r.get("failed") == failed:
                    same = f"SAME-FAILURES: the same failed tests as on an earlier tree (lane {r.get('lane')}, {r.get('at')}). Likely the environment: do not chase them."
                    break
            task.red.append({"tree": tree, "sha": sha, "tier": "full", "lane": lane, "at": now(), "log": log, "failed": failed})
            task.red = task.red[-RED_KEEP:]
        store.save(task)
    return same


# ---------------------------------------------------------------- command

def run_tests(store: Store, task_id: str, lane: str, path: Path, tier: str, rerun: bool) -> tuple[int, list[str]]:
    """Run one tier. Returns (exit code, lines to print). Exit codes: test exit code; 2 no such tier; 3 KNOWN-RED."""
    if tier not in ("fast", "full"):
        raise FoxError("tier must be fast or full")
    task = store.get(task_id)
    if not task.repo:
        raise FoxError("this task has no repo: nothing to test")
    proj = store.project(task.project)
    repo = proj.repo(task.repo)
    cmd = repo.test_fast if tier == "fast" else repo.test
    if not cmd:
        if tier == "fast":
            return 2, ["no fast tier in project.yaml (test_fast): run the tests of the changed code yourself"]
        raise FoxError("the repo has no `test:` in project.yaml")
    if not path.is_dir():
        raise FoxError(f"worktree {path} does not exist")
    sha, tree, dirty = gitops.head_state(path)
    base_row = {"at": now(), "task": task.id, "project": proj.key, "lane": lane, "tier": tier, "tree": tree}
    if tier == "full":
        if dirty:
            return 1, ["REFUSED: the worktree has uncommitted changes. Commit first, so the record matches the commit. "
                       "Use --tier fast to test uncommitted work."]
        green = find_green(task, repo, tree)
        if green and not rerun:
            append_log({**base_row, "mode": "reuse", "result": "reuse", "seconds": 0, "log": ""})
            return 0, [f"REUSE: tests were green on this exact tree (commit {str(green.get('sha', ''))[:10]}, "
                       f"lane {green.get('lane')}, {green.get('at')}). Do not run the full suite again."]
        red = find_red(task, tree)
        if red and not rerun:
            append_log({**base_row, "mode": "reuse", "result": "known-red", "seconds": 0, "log": red.get("log", "")})
            ids = red.get("failed") or []
            lines = [f"KNOWN-RED: failed on this tree (lane {red.get('lane')}, {red.get('at')}, log {red.get('log')}). "
                     "Do not rerun. Read the log. A new commit allows a new run."]
            if ids:
                lines.append("Failed: " + ", ".join(ids[:HEAD_LINES]))
            return 3, lines[:MAX_LINES]
    out_dir = proj.fox_dir / "out" / f"{task.id}-test"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    logfile = out_dir / f"{lane}-{tier}-{stamp}.log"
    env = {**os.environ, "FOX_TASK": task.id, "FOX_LANE": lane}
    if tier == "fast":
        base, paths = changed_paths(repo, path)
        changed = out_dir / f"{lane}-changed-{stamp}.txt"
        changed.write_text("\n".join(paths) + ("\n" if paths else ""), encoding="utf-8")
        env.update({"FOX_CHANGED": str(changed), "FOX_BASE": base})
    started = time.monotonic()
    code, timed_out = run_command(cmd, path, env, logfile, repo.test_timeout_minutes * 60, repo.test_shell)
    seconds = round(time.monotonic() - started)
    prune_logs(out_dir)
    text = logfile.read_text(encoding="utf-8", errors="replace")
    passed = code == 0 and not timed_out
    word = "PASS" if passed else ("FAIL timeout" if timed_out else "FAIL")
    header = f"{word} tier={tier} {seconds}s exit={code} log={logfile.as_posix()}"
    extra: list[str] = []
    failed = [] if passed else failed_ids(text.splitlines())
    if tier == "full":
        note = record(store, task.id, repo, lane, sha, tree, passed, logfile.as_posix(), failed)
        if note:
            extra.append(note)
    else:
        extra.append("fast run: not recorded" + (" (uncommitted changes)" if dirty else ""))
    result = "pass" if passed else ("timeout" if timed_out else "fail")
    append_log({**base_row, "mode": "rerun" if rerun else "run", "result": result, "seconds": seconds, "log": logfile.as_posix(),
                         "cmd": cmd[:200]})
    return (0 if passed else (code or 1)), summarize(header, text, passed, extra)


# ---------------------------------------------------------------- report

def report(project: str | None = None) -> list[str]:
    """Owner-facing summary of state/test-log.jsonl (Ukrainian): the numbers for the pilot thresholds."""
    rows = [r for r in read_log() if project in (None, r.get("project"))]
    if not rows:
        return ["Журнал `fox test` порожній."]
    full = [r for r in rows if r.get("tier") == "full"]
    reuse = sum(1 for r in full if r.get("result") == "reuse")
    known = sum(1 for r in full if r.get("result") == "known-red")
    ran = [r for r in full if r.get("mode") in ("run", "rerun")]
    minutes: dict[str, float] = {}
    for r in ran:
        minutes[str(r.get("task"))] = minutes.get(str(r.get("task")), 0.0) + float(r.get("seconds") or 0) / 60
    avg = sum(minutes.values()) / len(minutes) if minutes else 0.0
    share = 100 * reuse / len(full) if full else 0.0
    lines = [
        f"Прогонів усього: {len(rows)} (full {len(full)}, fast {len(rows) - len(full)}).",
        f"Full: реально запущено {len(ran)}, REUSE {reuse} ({share:.0f}%), KNOWN-RED {known}.",
        f"Хвилин повних прогонів на задачу: у середньому {avg:.1f} (задач {len(minutes)}).",
        "Пороги пілоту: хвилин на задачу не більше 10; частка REUSE у full не менше 80%.",
    ]
    longest = sorted((r for r in rows if r.get("mode") in ("run", "rerun")),
                     key=lambda r: -float(r.get("seconds") or 0))[:LONGEST_SHOWN]
    if longest:
        lines.append("Найдовші команди:")
        for r in longest:
            what = str(r.get("cmd") or f"tier {r.get('tier')}")
            lines.append(f"  {float(r.get('seconds') or 0) / 60:.1f} хв  {r.get('task')} {r.get('lane')} {r.get('tier')}"
                         f" {r.get('result')}  {what[:80]}")
    return lines
