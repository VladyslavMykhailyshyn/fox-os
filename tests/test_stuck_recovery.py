"""A live session that is idle or blocked with the lane still `doing` is stopped and relaunched."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from test_flow import CODE_TASK, add, started
from foxos import flow, sched, watchdog
from foxos.store import Store

CFG = {"lost_after_minutes": 0, "stuck_after_minutes": 30, "stuck_recoveries": 2}


def mark(sid: str, state: str, minutes: int, task: str = "DEMO-1", lane: str = "qa") -> None:
    since = (dt.datetime.now() - dt.timedelta(minutes=minutes)).isoformat(timespec="seconds")
    watchdog.watch_path().write_text(json.dumps({f"{task}:{lane}": {"state": state, "session": sid, "since": since}}), encoding="utf-8")


@pytest.fixture
def stops(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setattr(sched, "claude_exe", lambda: "claude")
    real = sched.subprocess.run
    monkeypatch.setattr(sched.subprocess, "run",
                        lambda cmd, **kw: calls.append(list(cmd)) if cmd[:2] == ["claude", "stop"] else real(cmd, **kw))
    return calls


def test_idle_session_is_stopped_and_lane_restarts(home: Path, stops: list[list[str]]) -> None:
    add(CODE_TASK)
    sched.tick()
    sid = Store().get("DEMO-1").sessions["qa"]
    live: dict[str, Any] = {sid: {"state": "idle"}}
    mark(sid, "idle", 10)
    assert sched.reap(Store(), CFG, live) == []  # not long enough
    mark(sid, "idle", 45)
    msgs = sched.reap(Store(), CFG, live)
    assert msgs and "stopped, will restart (1/2)" in msgs[0]
    assert stops == [["claude", "stop", sid[:8]]]
    t = Store().get("DEMO-1")
    assert t.lanes["qa"] == "todo" and t.recoveries == {"qa": 1}
    # the stopped session still shows in `claude agents`, but it must not block the relaunch
    assert started(sched.tick(live=live)) == ["DEMO-1 qa (cases)"]


def test_working_session_is_never_touched(home: Path, stops: list[list[str]]) -> None:
    add(CODE_TASK)
    sched.tick()
    sid = Store().get("DEMO-1").sessions["qa"]
    mark(sid, "working", 500)
    assert sched.reap(Store(), CFG, {sid: {"state": "working"}}) == []
    assert stops == [] and Store().get("DEMO-1").lanes["qa"] == "doing"


def test_third_stuck_asks_the_owner(home: Path, stops: list[list[str]]) -> None:
    add(CODE_TASK)
    for n in range(3):
        sched.tick()
        sid = Store().get("DEMO-1").sessions["qa"]
        mark(sid, "blocked", 60)
        msgs = sched.reap(Store(), CFG, {sid: {"state": "blocked"}})
    assert "-> question" in msgs[0]
    t = Store().get("DEMO-1")
    assert t.status == "check" and t.check == "question" and t.recoveries == {"qa": 2}
    assert "QUESTION to owner" in t.section("Notes")
    flow.answer(Store(), "DEMO-1", "try again")
    assert Store().get("DEMO-1").recoveries == {}
