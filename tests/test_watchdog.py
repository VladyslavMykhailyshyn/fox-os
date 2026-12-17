"""Watchdog: stuck lanes, failing fox commands, stale owner questions; ended sessions are lost."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from foxos import board, cli, flow, sched, watchdog
from foxos.config import load_config
from foxos.store import Store, now
from test_flow import CODE_TASK, add

NOW = dt.datetime(2026, 12, 11, 12, 0, 0)


def ago(minutes: int) -> str:
    return (NOW - dt.timedelta(minutes=minutes)).replace(microsecond=0).isoformat()


def doing_task(home: Path) -> None:
    add(CODE_TASK.replace("area: cli", "area: cli\n  qa: false"))
    sched.tick()
    assert Store().get("DEMO-1").lanes == {"developer": "doing"}


def test_idle_session_is_stuck_after_threshold(home: Path) -> None:
    doing_task(home)
    t = Store().get("DEMO-1")
    t.started["developer"] = ago(40)
    cfg = load_config()
    young = {"DEMO-1:developer": {"state": "idle", "session": t.sessions["developer"], "since": ago(10)}}
    old = {"DEMO-1:developer": {"state": "idle", "session": t.sessions["developer"], "since": ago(45)}}
    assert watchdog.find_stuck([t], cfg, young, [], NOW) == {}
    found = watchdog.find_stuck([t], cfg, old, [], NOW)["DEMO-1"]
    assert [f["kind"] for f in found] == ["idle"] and found[0]["minutes"] == 45
    working = {"DEMO-1:developer": {"state": "working", "session": "x", "since": ago(300)}}
    assert watchdog.find_stuck([t], cfg, working, [], NOW) == {}


def test_long_running_lane(home: Path) -> None:
    doing_task(home)
    t = Store().get("DEMO-1")
    t.started["developer"] = ago(120)
    found = watchdog.find_stuck([t], load_config(), {}, [], NOW)["DEMO-1"]
    assert found[0]["kind"] == "long"


def test_failed_fox_commands_make_a_lane_stuck(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doing_task(home)
    monkeypatch.setenv("FOX_TASK", "DEMO-1")
    monkeypatch.setenv("FOX_LANE", "developer")
    for _ in range(3):
        assert cli.main(["done", "DEMO-1"]) == 1  # no result written yet
    errors = watchdog.load_errors()
    assert len(errors) == 3 and "write your result first" in errors[0]["error"]
    found = watchdog.stuck_now(Store(), load_config())["DEMO-1"]
    assert found[0]["kind"] == "cli" and "3 failed" in found[0]["text"]


def test_unexpected_error_is_never_silent(home: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:  # type: ignore[no-untyped-def]
    def boom(args):  # type: ignore[no-untyped-def]
        raise RuntimeError("disk gone")

    monkeypatch.setattr(cli, "cmd_board", boom)
    assert cli.main(["board"]) == 1
    assert "internal error: RuntimeError: disk gone" in capsys.readouterr().err


def test_stale_owner_question_shows_age(home: Path) -> None:
    doing_task(home)
    flow.ask(Store(), "DEMO-1", "developer", "Which currency?")
    t = Store().get("DEMO-1")
    t.sections["Notes"] = f"- {ago(200)} QUESTION from developer: Which currency?\n"
    assert watchdog.question_since(t) == ago(200)
    found = watchdog.find_stuck([t], load_config(), {}, [], NOW)["DEMO-1"]
    assert found[0]["kind"] == "question" and found[0]["minutes"] == 200
    t.sections["Notes"] += f"\n- {ago(100)} ANSWER from owner: EUR\n"
    assert watchdog.question_since(t) == t.updated


def test_observe_tracks_state_changes(home: Path) -> None:
    doing_task(home)
    store = Store()
    watchdog.observe(store, {}, lambda t, lane: "idle")
    first = watchdog.load_watch()["DEMO-1:developer"]
    assert first["state"] == "idle"
    watchdog.observe(store, {}, lambda t, lane: "idle")
    assert watchdog.load_watch()["DEMO-1:developer"]["since"] == first["since"]
    watchdog.observe(store, {}, lambda t, lane: "working")
    assert watchdog.load_watch()["DEMO-1:developer"]["state"] == "working"
    watchdog.observe(store, None, lambda t, lane: "idle")  # unreadable live list: no change
    assert watchdog.load_watch()["DEMO-1:developer"]["state"] == "working"


def test_snapshot_and_board_line(home: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    doing_task(home)
    t = Store().get("DEMO-1")
    (home / "state" / "watch.json").write_text(json.dumps(
        {"DEMO-1:developer": {"state": "blocked", "session": t.sessions["developer"],
                              "since": (dt.datetime.now() - dt.timedelta(minutes=50)).isoformat()}}), encoding="utf-8")
    snap = board.snapshot({})
    assert snap["tasks"][0]["stuck"][0]["kind"] == "idle"
    cli.main(["board"])
    assert "! developer: session is blocked" in capsys.readouterr().out


def test_toast_for_new_findings_only(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doing_task(home)
    t = Store().get("DEMO-1")
    (home / "state" / "watch.json").write_text(json.dumps(
        {"DEMO-1:developer": {"state": "idle", "session": t.sessions["developer"], "since": "2020-01-01T00:00:00"}}), encoding="utf-8")
    toasts: list[str] = []
    monkeypatch.setattr(board, "toast", lambda title, body: toasts.append(body))
    board.STATE.seen_stuck = set()
    board.watch_stuck()
    board.watch_stuck()
    assert len(toasts) == 1 and "DEMO-1" in toasts[0]
    assert now()


def test_quiet_working_session_is_flagged_without_kill(home: Path) -> None:
    doing_task(home)
    t = Store().get("DEMO-1")
    t.started["developer"] = ago(20)
    cfg = load_config()
    assert cfg["quiet_flag_minutes"] == 10
    sid = t.sessions["developer"]

    def watch(grown: int, state: str = "working") -> dict[str, dict[str, str]]:
        return {"DEMO-1:developer": {"state": state, "session": sid, "since": ago(300), "size": "100", "grown": ago(grown)}}

    assert watchdog.find_stuck([t], cfg, watch(5), [], NOW) == {}
    found = watchdog.find_stuck([t], cfg, watch(25), [], NOW)["DEMO-1"]
    assert [f["kind"] for f in found] == ["quiet"] and found[0]["minutes"] == 25
    idle = watchdog.find_stuck([t], cfg, watch(25, "idle"), [], NOW)["DEMO-1"]
    assert [f["kind"] for f in idle] == ["idle"]  # not quiet: idle has its own finding
    assert watchdog.find_stuck([t], {**cfg, "quiet_flag_minutes": 0}, watch(25), [], NOW) == {}
    assert watchdog.find_stuck([t], cfg, {"DEMO-1:developer": {"state": "working", "session": sid, "since": ago(300)}}, [], NOW) == {}
    assert Store().get("DEMO-1").lanes == {"developer": "doing"}  # nothing was changed or stopped


def test_observe_tracks_transcript_growth(home: Path) -> None:
    doing_task(home)
    store = Store()
    sizes = {"n": 100}
    watchdog.observe(store, {}, lambda t, lane: "working", lambda sid: sizes["n"])
    first = watchdog.load_watch()["DEMO-1:developer"]
    assert first["size"] == "100" and first["grown"]
    first["grown"] = "2020-01-01T00:00:00"
    (home / "state" / "watch.json").write_text(json.dumps({"DEMO-1:developer": first}), encoding="utf-8")
    watchdog.observe(store, {}, lambda t, lane: "working", lambda sid: 100)  # no growth: time stays
    assert watchdog.load_watch()["DEMO-1:developer"]["grown"] == "2020-01-01T00:00:00"
    watchdog.observe(store, {}, lambda t, lane: "working", lambda sid: 150)  # growth: time moves
    cur = watchdog.load_watch()["DEMO-1:developer"]
    assert cur["size"] == "150" and cur["grown"] != "2020-01-01T00:00:00"
    watchdog.observe(store, {}, lambda t, lane: "working", lambda sid: None)  # transcript not found: no flag data
    assert "grown" not in watchdog.load_watch()["DEMO-1:developer"]


def test_transcript_size_finds_the_file_and_rejects_odd_ids(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "projects" / "D--x"
    folder.mkdir(parents=True)
    (folder / "abcdef12-0000.jsonl").write_bytes(b"12345")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert watchdog.transcript_size("abcdef12-0000") == 5
    assert watchdog.transcript_size("missing-session-id") is None
    assert watchdog.transcript_size("../../x") is None and watchdog.transcript_size("") is None


def test_quiet_finding_reaches_the_board(home: Path) -> None:
    doing_task(home)
    t = Store().get("DEMO-1")
    (home / "state" / "watch.json").write_text(json.dumps(
        {"DEMO-1:developer": {"state": "working", "session": t.sessions["developer"], "since": ago(500),
                              "size": "9", "grown": (dt.datetime.now() - dt.timedelta(minutes=15)).isoformat()}}), encoding="utf-8")
    snap = board.snapshot({})
    assert [f["kind"] for f in snap["tasks"][0]["stuck"]] == ["quiet"]
    assert "quiet:`довго працює:" in (Path(board.__file__).parent / "board.html").read_text(encoding="utf-8")


def test_instructions_carry_the_check_limits() -> None:
    root = Path(__file__).resolve().parents[1] / "plugins/fox"
    proto = (root / "skills/task-protocol/SKILL.md").read_text(encoding="utf-8")
    assert "timeout 300" in proto and "not-verified: timed out" in proto and "at most 2 times" in proto
    assert "full backend test suite" in proto
    for role in ("developer", "qa", "release"):
        assert "Check limits" in (root / f"agents/{role}.md").read_text(encoding="utf-8")
    manager = (root / "agents/manager.md").read_text(encoding="utf-8")
    assert "UI, CSS, text or docs" in manager and "build + unit tests" in manager
