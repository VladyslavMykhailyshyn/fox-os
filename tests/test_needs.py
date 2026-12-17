"""`needs:` holds a task for the owner until `fox ready`."""

from __future__ import annotations

from pathlib import Path

import pytest

from foxos import board, cli, flow, sched, watchdog
from foxos.config import FoxError, load_config
from foxos.store import Store
from test_flow import CODE_TASK, add, started

NEEDS = CODE_TASK.replace("area: cli", "area: cli\n  needs:\n    - Set RESEND_API_KEY in the host")


def test_needs_hold_the_task_until_ready(home: Path) -> None:
    add(NEEDS)
    t = Store().get("DEMO-1")
    assert t.needs == ["Set RESEND_API_KEY in the host"] and t.needs_open
    assert started(sched.tick()) == []
    assert sched.wait_reasons(Store(), load_config())["DEMO-1"] == {"why": "needs", "who": "Set RESEND_API_KEY in the host"}
    flow.ready(Store(), "DEMO-1", "Done in the host.")
    t = Store().get("DEMO-1")
    assert t.needs_met and not t.needs_open and "needs done" in t.section("Notes")
    assert started(sched.tick()) == ["DEMO-1 qa (cases)"]


def test_ready_without_needs_is_an_error(home: Path) -> None:
    add(CODE_TASK)
    with pytest.raises(FoxError):
        flow.ready(Store(), "DEMO-1")


def test_running_task_is_not_held(home: Path) -> None:
    add(CODE_TASK)
    sched.tick()
    t = Store().get("DEMO-1")
    t.needs = ["Added later"]
    assert not sched.held_for_owner(t)


def test_dependents_wait_behind_a_held_task(home: Path) -> None:
    add(NEEDS)
    add(CODE_TASK.replace("area: cli", "area: web\n  after: [DEMO-1]"))
    assert started(sched.tick()) == []
    assert sched.wait_reasons(Store(), load_config())["DEMO-2"]["why"] == "after"


def test_board_cli_and_actions(home: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    add(NEEDS)
    snap = board.snapshot({})
    assert snap["tasks"][0]["needs_open"] and snap["tasks"][0]["wait"]["why"] == "needs"
    cli.main(["board"])
    assert "WAITING OWNER: Set RESEND_API_KEY" in capsys.readouterr().out
    assert "needs done" in board.act("ready", "DEMO-1", "ok")
    assert cli.main(["ready", "DEMO-1"]) == 1  # already met


def test_needs_toast_and_reminder(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    add(NEEDS)
    board.STATE.seen_checks = set()
    toasts: list[str] = []
    monkeypatch.setattr(board, "toast", lambda title, body: toasts.append(body))
    board.watch_checks()
    assert toasts and "DEMO-1" in toasts[0]
    t = Store().get("DEMO-1")
    import datetime as dt
    found = watchdog.find_stuck([t], load_config(), {}, [], dt.datetime.now() + dt.timedelta(hours=3))
    assert found["DEMO-1"][0]["kind"] == "needs"


def test_manager_text_mentions_needs() -> None:
    text = (Path(__file__).resolve().parents[1] / "plugins/fox/agents/manager.md").read_text(encoding="utf-8")
    assert "needs:" in text and "fox ready" in text
