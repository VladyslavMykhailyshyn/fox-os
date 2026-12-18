"""Watchdog: find lanes and questions that make no progress, so the board and a toast show them.

Findings are computed, never stored in tasks. Two small state files in `state/` feed them:
- `watch.json`: since when each running lane shows its current live state (idle, blocked, ...);
- `cli-errors.jsonl`: every failed `fox` command of a worker (task, lane, text).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Any

from .config import state_dir
from .store import Store, Task, atomic_write, now, parse_time

STUCK_STATES = {"idle", "blocked", "waiting"}
QUESTION_RE = re.compile(r"^- (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d) QUESTION from ", re.M)


def watch_path():  # type: ignore[no-untyped-def]
    return state_dir() / "watch.json"


def errors_path():  # type: ignore[no-untyped-def]
    return state_dir() / "cli-errors.jsonl"


def load_watch() -> dict[str, dict[str, str]]:
    try:
        data = json.loads(watch_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def transcript_path(session: str) -> Path | None:
    """The Claude transcript `<config dir>/projects/*/<session>.jsonl`, or None when it is not found.

    Read-only. Stdlib only. A session id from the registry is a uuid, so the glob cannot escape the folder."""
    if not session or not re.fullmatch(r"[0-9A-Za-z-]{8,64}", session):
        return None
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    try:
        for path in root.glob(f"*/{session}.jsonl"):
            return path
    except OSError:
        pass
    return None


def transcript_size(session: str) -> int | None:
    """Size of the transcript of a session, or None when it is not found."""
    path = transcript_path(session)
    try:
        return path.stat().st_size if path else None
    except OSError:
        return None


def transcript_mtime(session: str) -> dt.datetime | None:
    """Last write time of the transcript of a session, or None when it is not found."""
    path = transcript_path(session)
    try:
        return dt.datetime.fromtimestamp(path.stat().st_mtime) if path else None
    except OSError:
        return None


def observe(store: Store, live: dict[str, dict[str, Any]] | None, lane_live: Any, size_of: Any = None) -> None:
    """Record since when each running lane shows the same live state. `lane_live(task, lane)` -> state or ''.

    Also records the transcript size and since when it did not grow (`size`, `grown`): the quiet-session flag.
    Called once per scheduler tick. Skipped when the live list could not be read."""
    if live is None:
        return
    size_of = size_of or transcript_size
    old = load_watch()
    new: dict[str, dict[str, str]] = {}
    for t in store.tasks():
        for lane, state in t.lanes.items():
            if state != "doing":
                continue
            key = f"{t.id}:{lane}"
            cur = str(lane_live(t, lane) or "gone")
            prev = old.get(key)
            same = prev and prev.get("state") == cur and prev.get("session") == t.sessions.get(lane, "")
            entry = dict(prev) if same and prev else {"state": cur, "session": t.sessions.get(lane, ""), "since": now()}
            size = size_of(t.sessions.get(lane, ""))
            if size is not None:
                if str(size) != str(entry.get("size")):
                    entry["size"], entry["grown"] = str(size), now()
            else:
                entry.pop("size", None)
                entry.pop("grown", None)
            new[key] = entry
    if new != old:
        atomic_write(watch_path(), json.dumps(new, indent=1))


def log_cli_error(command: str, message: str) -> None:
    """Append one failed fox command of a worker session (FOX_TASK and FOX_LANE are set in its env)."""
    task, lane = os.environ.get("FOX_TASK", ""), os.environ.get("FOX_LANE", "")
    if not task:
        return
    try:
        with errors_path().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": now(), "task": task, "lane": lane, "cmd": command, "error": message[:300]}) + "\n")
    except OSError:
        pass


def load_errors() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    try:
        for line in errors_path().read_text(encoding="utf-8").splitlines()[-500:]:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    except OSError:
        pass
    return out


def question_since(task: Task) -> str | None:
    """Time of the last open QUESTION note (after the last owner answer), else the last task update."""
    notes = task.section("Notes")
    marks = list(QUESTION_RE.finditer(notes))
    if not marks:
        return task.updated
    last = marks[-1]
    if "ANSWER from owner" in notes[last.end():]:
        return task.updated
    return last.group(1)


def waits_for_owner(task: Task) -> bool:
    """False when the task waits only on questions with a default timer (they close by themselves)."""
    open_q = [q for q in task.questions if q.get("state") == "open"]
    return not open_q or any(q.get("mode") != "timeout" for q in open_q)


def minutes_since(value: str | None, at: dt.datetime) -> int:
    t = parse_time(value)
    return max(0, int((at - t).total_seconds() // 60)) if t else 0


def find_stuck(tasks: list[Task], cfg: dict[str, Any], watch: dict[str, dict[str, str]],
               errors: list[dict[str, str]], at: dt.datetime | None = None) -> dict[str, list[dict[str, Any]]]:
    """task id -> findings [{kind, lane, minutes, text}]. Kinds: idle, quiet, long, cli, question, needs."""
    at = at or dt.datetime.now()
    stuck_min = int(cfg["stuck_after_minutes"])
    long_min = int(cfg["long_lane_minutes"])
    ask_min = int(cfg["question_stale_minutes"])
    cli_n = int(cfg["cli_failures_stuck"])
    quiet_blocked = int(cfg.get("quiet_flag_minutes", 10))
    out: dict[str, list[dict[str, Any]]] = {}

    def add(task: Task, kind: str, lane: str, minutes: int, text: str) -> None:
        out.setdefault(task.id, []).append({"kind": kind, "lane": lane, "minutes": minutes, "text": text})

    for t in tasks:
        if t.status == "check" and t.check == "question" and waits_for_owner(t):  # a timer question closes by itself
            age = minutes_since(question_since(t), at)
            if age >= ask_min:
                add(t, "question", "", age, f"Owner question waits {age} min.")
        if t.status != "done" and t.needs_open:
            age = minutes_since(t.created, at)
            if age >= ask_min:
                add(t, "needs", "", age, f"Owner prerequisites open for {age} min: {'; '.join(t.needs)}")
        for lane, state in t.lanes.items():
            if state != "doing":
                continue
            w = watch.get(f"{t.id}:{lane}") or {}
            if w.get("state") in STUCK_STATES or w.get("state") == "gone":
                age = minutes_since(w.get("since"), at)
                # a blocked session is flagged early (same flag, no second one): after `quiet_flag_minutes`
                limit = quiet_blocked if w.get("state") == "blocked" and quiet_blocked > 0 else stuck_min
                if age >= limit:
                    add(t, "idle", lane, age, f"{lane}: session is {w.get('state')} for {age} min.")
            quiet_min = int(cfg.get("quiet_flag_minutes", 10))
            if quiet_min > 0 and w.get("state") == "working" and w.get("grown"):
                quiet = minutes_since(w.get("grown"), at)
                if quiet >= quiet_min:
                    add(t, "quiet", lane, quiet, f"{lane}: working, but the transcript has not grown for {quiet} min.")
            run = minutes_since(t.started.get(lane), at)
            if run >= long_min:
                add(t, "long", lane, run, f"{lane}: running for {run} min.")
            since = parse_time(t.started.get(lane))
            fails = [e for e in errors if e.get("task") == t.id and e.get("lane") == lane
                     and (not since or (parse_time(e.get("at")) or at) >= since)]
            if len(fails) >= cli_n:
                add(t, "cli", lane, minutes_since(fails[0].get("at"), at),
                    f"{lane}: {len(fails)} failed fox commands. Last: {fails[-1].get('error', '')[:120]}")
    return out


def stuck_now(store: Store, cfg: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    return find_stuck(store.tasks(), cfg, load_watch(), load_errors())
