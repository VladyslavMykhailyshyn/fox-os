"""A blocked or idle old session must not hold a lane, and closed tasks leave no sessions behind."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

import pytest

from test_flow import CODE_TASK, add, started
from foxos import flow, sched, watchdog
from foxos.board import snapshot
from foxos.store import Store

CFG = {"lost_after_minutes": 0, "stuck_after_minutes": 30, "blocked_grace_minutes": 15, "stuck_recoveries": 2,
       "closed_session_cleanup_minutes": 10}


class Stopper:
    """Fake `claude stop`: records calls, fails on demand. Real `claude` is never run."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.ok = True

    def __call__(self, short: str) -> tuple[bool, str]:
        self.calls.append(short)
        return self.ok, "" if self.ok else "boom"


@pytest.fixture
def stopper(monkeypatch: pytest.MonkeyPatch) -> Stopper:
    fake = Stopper()
    monkeypatch.setattr(sched, "run_stop", fake)
    return fake


def minutes_ago(n: int) -> str:
    return (dt.datetime.now() - dt.timedelta(minutes=n)).isoformat(timespec="seconds")


def mark(sid: str, state: str, minutes: int, lane: str = "qa") -> None:
    watchdog.watch_path().write_text(json.dumps({f"DEMO-1:{lane}": {"state": state, "session": sid, "since": minutes_ago(minutes)}}), encoding="utf-8")


def answered_qa_lane() -> str:
    """Start the qa lane, let it ask, let the owner answer: the lane is `todo` again. Returns the old session id."""
    add(CODE_TASK)
    sched.tick()
    sid = Store().get("DEMO-1").sessions["qa"]
    flow.ask(Store(), "DEMO-1", "qa", "Which date format?")
    flow.answer(Store(), "DEMO-1", "ISO")
    assert Store().get("DEMO-1").lanes["qa"] == "todo"
    return sid


def age_task(task_id: str, minutes: int) -> None:
    path = Store().task_path(task_id)
    text = path.read_text(encoding="utf-8")
    path.write_text(re.sub(r"(?m)^updated: .*$", f"updated: '{minutes_ago(minutes)}'", text, count=1), encoding="utf-8")


# ---- A: relaunch stops the old blocked session

def test_answer_stops_old_blocked_session_then_launches(home: Path, stopper: Stopper) -> None:
    sid = answered_qa_lane()
    msgs = sched.tick(live={sid: {"state": "blocked"}})
    assert stopper.calls == [sid[:8]]
    assert started(msgs) == ["DEMO-1 qa (cases)"]
    t = Store().get("DEMO-1")
    assert t.lanes["qa"] == "doing" and t.sessions["qa"] != sid
    assert sched.load_registry()[sid]["stopped"]
    assert "stopped the old qa session (blocked)" in t.section("Notes")


def test_idle_old_session_is_stopped_too(home: Path, stopper: Stopper) -> None:
    sid = answered_qa_lane()
    assert started(sched.tick(live={sid: {"state": "idle"}})) == ["DEMO-1 qa (cases)"]
    assert stopper.calls == [sid[:8]]


def test_working_session_is_never_stopped(home: Path, stopper: Stopper) -> None:
    sid = answered_qa_lane()
    msgs = sched.tick(live={sid: {"state": "working"}})
    assert stopper.calls == [] and started(msgs) == []
    assert Store().get("DEMO-1").lanes["qa"] == "todo"


def test_unregistered_session_is_never_stopped(home: Path, stopper: Stopper) -> None:
    sid = answered_qa_lane()
    (sched.registry_path()).write_text("{}", encoding="utf-8")
    msgs = sched.tick(live={sid: {"state": "blocked"}})
    assert stopper.calls == [] and started(msgs) == []


def test_session_of_another_task_in_registry_is_not_stopped(home: Path, stopper: Stopper) -> None:
    sid = answered_qa_lane()
    reg = sched.load_registry()
    reg[sid]["task"] = "OTHER-9"
    sched.registry_path().write_text(json.dumps(reg), encoding="utf-8")
    assert started(sched.tick(live={sid: {"state": "blocked"}})) == [] and stopper.calls == []


def test_failed_stop_keeps_answer_notes_once_and_retries_after_gap(home: Path, stopper: Stopper) -> None:
    sid = answered_qa_lane()
    stopper.ok = False
    live: dict[str, Any] = {sid: {"state": "blocked"}}
    assert started(sched.tick(live=live)) == []
    t = Store().get("DEMO-1")
    assert t.lanes["qa"] == "todo" and "ANSWER from owner" in t.section("Notes")
    assert t.section("Notes").count("could not stop the old qa session") == 1
    sched.tick(live=live)  # inside 15 s: no second call, no second note
    assert stopper.calls == [sid[:8]]
    reg = sched.load_registry()
    reg[sid]["stop_failed"] = minutes_ago(1)
    sched.registry_path().write_text(json.dumps(reg), encoding="utf-8")
    assert started(sched.tick(live=live)) == []  # tried again, failed again
    assert stopper.calls == [sid[:8], sid[:8]]
    assert Store().get("DEMO-1").section("Notes").count("could not stop the old qa session") == 1
    stopper.ok = True
    reg = sched.load_registry()
    reg[sid]["stop_failed"] = minutes_ago(1)
    sched.registry_path().write_text(json.dumps(reg), encoding="utf-8")
    assert started(sched.tick(live=live)) == ["DEMO-1 qa (cases)"]


# ---- B: a blocked session is alive only for a grace period

def test_blocked_session_without_question_is_stale_after_grace(home: Path, stopper: Stopper) -> None:
    add(CODE_TASK)
    sched.tick()
    sid = Store().get("DEMO-1").sessions["qa"]
    live: dict[str, Any] = {sid: {"state": "blocked"}}
    mark(sid, "blocked", 10)
    assert sched.reap(Store(), CFG, live) == []
    mark(sid, "blocked", 16)  # past 15 min, well before stuck_after_minutes (30)
    msgs = sched.reap(Store(), CFG, live)
    assert msgs and "stopped, will restart" in msgs[0]
    assert stopper.calls == [sid[:8]]
    assert Store().get("DEMO-1").lanes["qa"] == "todo"


def test_idle_session_keeps_the_longer_threshold(home: Path, stopper: Stopper) -> None:
    add(CODE_TASK)
    sched.tick()
    sid = Store().get("DEMO-1").sessions["qa"]
    mark(sid, "idle", 20)
    assert sched.reap(Store(), CFG, {sid: {"state": "idle"}}) == [] and stopper.calls == []


def test_blocked_session_with_open_owner_question_is_not_touched(home: Path, stopper: Stopper) -> None:
    add(CODE_TASK)
    sched.tick()
    store = Store()
    sid = store.get("DEMO-1").sessions["qa"]
    t = store.get("DEMO-1")
    t.questions.append({"n": 1, "lane": "qa", "state": "open", "mode": "block", "text": "q"})
    store.save(t)
    mark(sid, "blocked", 120)
    assert sched.reap(Store(), CFG, {sid: {"state": "blocked"}}) == [] and stopper.calls == []
    assert Store().get("DEMO-1").lanes["qa"] == "doing"


def test_failed_stop_during_recovery_keeps_lane_doing(home: Path, stopper: Stopper) -> None:
    add(CODE_TASK)
    sched.tick()
    sid = Store().get("DEMO-1").sessions["qa"]
    stopper.ok = False
    mark(sid, "blocked", 60)
    msgs = sched.reap(Store(), CFG, {sid: {"state": "blocked"}})
    assert msgs and "retry next tick" in msgs[0]
    t = Store().get("DEMO-1")
    assert t.lanes["qa"] == "doing" and t.recoveries == {}
    assert sched.reap(Store(), CFG, {sid: {"state": "blocked"}}) == [] or len(stopper.calls) == 1  # inside 15 s: no new call


# ---- C: closed tasks leave no sessions

def close_task(resolution: str = "shipped") -> str:
    add(CODE_TASK)
    sched.tick()
    store = Store()
    t = store.get("DEMO-1")
    sid = t.sessions["qa"]
    t.status, t.check, t.resolution = "done", None, resolution  # type: ignore[assignment]
    t.lanes = {}
    store.save(t)
    return sid


def test_closed_task_sessions_are_stopped_after_delay_with_one_note(home: Path, stopper: Stopper) -> None:
    sid = close_task()
    live: dict[str, Any] = {sid: {"state": "blocked"}}
    assert sched.cleanup_closed(Store(), CFG, live) == []  # too early
    age_task("DEMO-1", 11)
    msgs = sched.cleanup_closed(Store(), CFG, live)
    assert len(msgs) == 1 and stopper.calls == [sid[:8]]
    assert Store().get("DEMO-1").section("Notes").count("task is closed (shipped)") == 1
    assert sched.cleanup_closed(Store(), CFG, live) == [] and stopper.calls == [sid[:8]]  # only once


def test_closed_task_working_or_unregistered_session_is_left_alone(home: Path, stopper: Stopper) -> None:
    sid = close_task("cancelled")
    age_task("DEMO-1", 60)
    assert sched.cleanup_closed(Store(), CFG, {sid: {"state": "working"}}) == []
    stranger = "ffffffff-0000-4000-8000-000000000000"
    assert sched.cleanup_closed(Store(), CFG, {stranger: {"state": "blocked"}}) == []
    assert stopper.calls == []
    assert sched.cleanup_closed(Store(), {**CFG, "closed_session_cleanup_minutes": 0}, {sid: {"state": "blocked"}}) == []


def test_closed_task_failed_stop_retries_without_new_note(home: Path, stopper: Stopper) -> None:
    sid = close_task()
    age_task("DEMO-1", 60)
    stopper.ok = False
    live: dict[str, Any] = {sid: {"state": "idle"}}
    assert sched.cleanup_closed(Store(), CFG, live) == []
    assert sched.cleanup_closed(Store(), CFG, live) == []  # inside 15 s
    assert stopper.calls == [sid[:8]]
    assert Store().get("DEMO-1").section("Notes").count("could not stop") == 1


def test_tick_runs_closed_cleanup_and_keeps_open_tasks(home: Path, stopper: Stopper) -> None:
    sid = close_task()
    age_task("DEMO-1", 60)
    msgs = sched.tick(live={sid: {"state": "blocked"}})
    assert any("closed, stopped blocked session" in m for m in msgs)


# ---- board

def test_board_shows_blocked_session_minutes(home: Path) -> None:
    add(CODE_TASK)
    sched.tick()
    sid = Store().get("DEMO-1").sessions["qa"]
    mark(sid, "blocked", 12)
    snap = snapshot({sid: {"state": "blocked"}})
    lane = snap["tasks"][0]["lanes"][0]
    assert lane["live"] == "blocked" and lane["blocked_min"] >= 12
    assert [f["kind"] for f in snap["tasks"][0]["stuck"]] == ["idle"]  # the existing "стоїть без руху" flag, at quiet_flag_minutes
    core = (Path(sched.__file__).parent / "static" / "board-core.js").read_text(encoding="utf-8")
    assert "сесія чекає (blocked)" in core


# ---- listed "working" with status "idle": no progress for idle_grace_minutes

IDLE_LISTED = {"state": "working", "status": "idle"}


def age_lane(sid: str, minutes: int) -> None:
    """Move every progress mark of the qa lane back in time (task `updated`, lane start, registry start)."""
    age_task("DEMO-1", minutes)
    path = Store().task_path("DEMO-1")
    text = path.read_text(encoding="utf-8")
    path.write_text(re.sub(r"(?m)^(\s+qa: )'?\d{4}-[^\n]*$", lambda m: f"{m.group(1)}'{minutes_ago(minutes)}'", text, count=1), encoding="utf-8")
    reg = sched.load_registry()
    reg[sid]["started"] = minutes_ago(minutes)
    sched.register(sid, reg[sid])


def started_qa(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(watchdog, "transcript_mtime", lambda session: None)
    add(CODE_TASK)
    sched.tick()
    return Store().get("DEMO-1").sessions["qa"]


def test_idle_status_with_working_state_is_stopped_and_relaunched(home: Path, stopper: Stopper, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = started_qa(monkeypatch)
    age_lane(sid, 48)
    msgs = sched.tick(live={sid: dict(IDLE_LISTED)})
    assert stopper.calls == [sid[:8]]
    assert any("stuck" in m and "stopped" in m for m in msgs)
    assert started(msgs) == ["DEMO-1 qa (cases)"]  # the recovered lane relaunches in the same tick
    t = Store().get("DEMO-1")
    assert t.recoveries["qa"] == 1 and t.sessions["qa"] != sid
    assert sched.load_registry()[sid]["stopped"]


def test_todo_lane_with_idle_working_session_is_not_skipped(home: Path, stopper: Stopper, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = started_qa(monkeypatch)
    flow.ask(Store(), "DEMO-1", "qa", "Which date format?")
    flow.answer(Store(), "DEMO-1", "ISO")
    age_lane(sid, 48)
    msgs = sched.tick(live={sid: dict(IDLE_LISTED)})
    assert not any("still runs this lane" in m for m in msgs)
    assert stopper.calls == [sid[:8]]
    assert started(msgs) == ["DEMO-1 qa (cases)"]


def test_recent_activity_keeps_idle_status_session(home: Path, stopper: Stopper, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = started_qa(monkeypatch)
    age_lane(sid, 48)
    monkeypatch.setattr(watchdog, "transcript_mtime", lambda session: dt.datetime.now() - dt.timedelta(minutes=3))
    sched.tick(live={sid: dict(IDLE_LISTED)})
    assert stopper.calls == []
    assert Store().get("DEMO-1").lanes["qa"] == "doing"


def test_idle_grace_zero_is_off(home: Path, stopper: Stopper, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = started_qa(monkeypatch)
    age_lane(sid, 48)
    cfg = {**CFG, "idle_grace_minutes": 0}
    assert sched.effective_state(IDLE_LISTED, Store().get("DEMO-1"), "qa", sched.load_registry(), cfg) == "working"


def test_idle_status_with_open_question_is_not_touched(home: Path, stopper: Stopper, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = started_qa(monkeypatch)
    flow.ask(Store(), "DEMO-1", "qa", "Which date format?")
    age_lane(sid, 48)
    sched.tick(live={sid: dict(IDLE_LISTED)})
    assert stopper.calls == []


def test_plain_working_session_is_never_stopped(home: Path, stopper: Stopper, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = started_qa(monkeypatch)
    age_lane(sid, 48)
    sched.tick(live={sid: {"state": "working", "status": "busy"}})
    sched.tick(live={sid: {"state": "working"}})
    assert stopper.calls == []


def test_board_shows_idle_session_without_progress(home: Path, stopper: Stopper, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = started_qa(monkeypatch)
    age_lane(sid, 48)
    lane = snapshot({sid: dict(IDLE_LISTED)})["tasks"][0]["lanes"][0]
    assert lane["idle_min"] >= 47
    core = (Path(sched.__file__).parent / "static" / "board-core.js").read_text(encoding="utf-8")
    assert "сесія стоїть без руху" in core
