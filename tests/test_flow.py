from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from conftest import git
from foxos import flow, sched
from foxos.checks import done_checks
from foxos.config import FoxError
from foxos.store import Store

CODE_TASK = """
- ref: a
  title: Show total with transfers
  role: developer
  goal: The CLI prints the total travel time including transfers.
  done_when: ["`routecalc 60 90` prints `Total: 180 min`"]
  area: cli
"""


def add(text: str, project: str = "demo") -> list:
    return flow.add_tasks(Store(), project, flow.parse_new_tasks(yaml.safe_load(text)))


def finish(task_id: str, lane: str, verdict: str = "PASS") -> None:
    store = Store()
    flow.add_result(store, task_id, lane, f"Verdict: {verdict}. Work done. [verified]")
    flow.done(store, task_id, lane, done_checks(store.project_of(task_id)))


def started(msgs: list[str]) -> list[str]:
    return [m.split(":")[0] for m in msgs if "started" in m]


def test_add_validates_and_assigns_ids(home: Path) -> None:
    tasks = add(CODE_TASK)
    assert tasks[0].id == "DEMO-1"
    assert tasks[0].step == "cases" and tasks[0].lanes == {"qa": "todo"} and tasks[0].repo == "app"
    t = Store().get("DEMO-1")
    assert "Total: 180 min" in t.section("Done when")
    with pytest.raises(FoxError):
        add("- {title: Bad, role: wizard, goal: something long, done_when: [x]}")
    with pytest.raises(FoxError):
        add("- {title: No criteria, role: developer, goal: something long, done_when: []}")


def test_full_code_pipeline(home: Path, project_dir: Path) -> None:
    add(CODE_TASK)
    assert started(sched.tick()) == ["DEMO-1 qa (cases)"]
    finish("DEMO-1", "qa")  # cases
    t = Store().get("DEMO-1")
    assert t.step == "author" and t.lanes == {"developer": "todo", "qa": "todo"}

    msgs = sched.tick()
    assert set(started(msgs)) == {"DEMO-1 developer (author)", "DEMO-1 qa (tests)"}
    assert (project_dir / ".fox" / "wt" / "DEMO-1" / ".git").exists()
    assert (project_dir / ".fox" / "wt" / "DEMO-1-qa" / ".git").exists()

    # author and qa commit on their own branches
    wt, qa = project_dir / ".fox/wt/DEMO-1", project_dir / ".fox/wt/DEMO-1-qa"
    (wt / "app.py").write_text("x = 2\n", encoding="utf-8")
    git(wt, "commit", "-qam", "feat")
    (qa / "tests" / "test_e2e.py").write_text("def test_e2e():\n    assert True\n", encoding="utf-8")
    git(qa, "add", "-A")
    git(qa, "commit", "-qm", "e2e")
    finish("DEMO-1", "developer")
    finish("DEMO-1", "qa")
    t = Store().get("DEMO-1")
    assert t.step == "verify" and set(t.lanes) == {"reviewer", "qa"}

    sched.tick()
    verify = project_dir / ".fox/wt/DEMO-1-verify"
    assert (verify / "tests" / "test_e2e.py").exists(), "hidden tests merged into verify worktree"
    assert (verify / "app.py").read_text() == "x = 2\n"

    # reviewer sends back once
    flow.add_result(Store(), "DEMO-1", "reviewer", "CHANGES: must fix naming. [verified]")
    flow.rework(Store(), "DEMO-1", "reviewer", "Rename x.")
    t = Store().get("DEMO-1")
    assert t.step == "author" and t.round == 1 and t.lanes == {"developer": "todo"}
    with pytest.raises(FoxError):  # stale qa verify lane
        flow.done(Store(), "DEMO-1", "qa")

    sched.tick()
    finish("DEMO-1", "developer")
    sched.tick()
    finish("DEMO-1", "reviewer")
    finish("DEMO-1", "qa")
    t = Store().get("DEMO-1")
    assert t.step == "release" and t.lanes == {"release": "todo"}
    sched.tick()
    finish("DEMO-1", "release")
    t = Store().get("DEMO-1")
    assert t.status == "check" and t.check == "result" and t.resolution == "shipped"
    assert flow.ok(Store(), "DEMO-1") == "DEMO-1 done"


def test_done_requires_result_and_active_lane(home: Path) -> None:
    add(CODE_TASK)
    sched.tick()
    with pytest.raises(FoxError, match="write your result first"):
        flow.done(Store(), "DEMO-1", "qa")
    with pytest.raises(FoxError, match="not active"):
        flow.add_result(Store(), "DEMO-1", "developer", "x")


def test_noncode_goes_straight_to_check(home: Path) -> None:
    add("- {title: Compare map APIs, role: researcher, goal: Pick a map tile provider for the web app., done_when: [report in .fox/out]}")
    t = Store().get("DEMO-1")
    assert t.step == "author" and t.lanes == {"researcher": "todo"} and not t.qa and t.repo is None
    assert started(sched.tick()) == ["DEMO-1 researcher (author)"]
    finish("DEMO-1", "researcher")
    t = Store().get("DEMO-1")
    assert t.status == "check" and t.check == "result"


def test_plan_gate_holds_tasks(home: Path) -> None:
    data = yaml.safe_load("title: Big change\nbody: |\n  ## What you get\n  Things.\ntasks:" + CODE_TASK.replace("\n-", "\n  -").replace("\n  ", "\n    ").replace("\n    -", "\n  -"))
    plan, tasks = flow.add_plan(Store(), "demo", data)
    assert plan.id == "DEMO-P1" and tasks[0].plan == "DEMO-P1"
    assert started(sched.tick()) == []
    flow.ok(Store(), "DEMO-P1")
    assert started(sched.tick()) == ["DEMO-1 qa (cases)"]


def test_area_lock_deps_and_parallel_limit(home: Path) -> None:
    add("""
- {ref: a, title: Task A, role: developer, goal: Change area x somehow., done_when: [a], area: x, qa: false}
- {ref: b, title: Task B, role: developer, goal: Change area x again later., done_when: [b], area: x, qa: false}
- {ref: c, title: Task C, role: developer, goal: Change area y in parallel., done_when: [c], area: y, qa: false}
- {ref: d, title: Task D, role: developer, goal: Needs C first to be live., done_when: [d], area: z, qa: false, after: [c]}
""")
    assert sorted(started(sched.tick())) == ["DEMO-1 developer (author)", "DEMO-3 developer (author)"]
    (home / "config.yaml").write_text("runner: dry\nmax_parallel: 2\n", encoding="utf-8")
    assert started(sched.tick()) == []


def test_tamper_check_flags_edited_tests(home: Path, project_dir: Path) -> None:
    add(CODE_TASK.replace("area: cli", "area: cli\n  qa: false"))
    sched.tick()
    wt = project_dir / ".fox/wt/DEMO-1"
    (wt / "tests" / "test_app.py").write_text("import pytest\n\n@pytest.mark.skip\ndef test_x():\n    assert False\n", encoding="utf-8")
    git(wt, "commit", "-qam", "weaken")
    finish("DEMO-1", "developer")
    result = Store().get("DEMO-1").section("Result")
    assert "Existing test edited: `tests/test_app.py`" in result
    assert "New skip marker" in result


def _rework_round(reason: str) -> None:
    sched.tick()
    finish("DEMO-1", "developer")
    sched.tick()
    flow.add_result(Store(), "DEMO-1", "reviewer", "CHANGES [verified]")
    flow.rework(Store(), "DEMO-1", "reviewer", reason)


def test_rework_continues_past_soft_limit_then_stops_at_hard(home: Path) -> None:
    add(CODE_TASK.replace("area: cli", "area: cli\n  qa: false"))
    for n in range(1, 7):  # soft limit 3, hard limit 6: rounds 4-6 continue by themselves
        _rework_round(f"Fix item {n}.")
        t = Store().get("DEMO-1")
        assert t.status != "check" and t.lanes == {"developer": "todo"}
    assert "past the soft limit" in t.section("Notes")
    _rework_round("Fix item 7 in parser.")
    t = Store().get("DEMO-1")
    assert t.status == "check" and t.check == "question" and t.round == 7
    notes = t.section("Notes")
    assert "hard limit of 6" in notes and "Fix item 7 in parser." in notes and "Fix item 6." in notes
    flow.answer(Store(), "DEMO-1", "One more round, keep it simple.")
    t = Store().get("DEMO-1")
    assert t.status == "todo" and t.lanes == {"developer": "todo"}


def test_same_rework_twice_stops_early(home: Path) -> None:
    add(CODE_TASK.replace("area: cli", "area: cli\n  qa: false"))
    _rework_round("Rename x to total.")
    assert Store().get("DEMO-1").status != "check"
    _rework_round("Rename  x to TOTAL.")
    t = Store().get("DEMO-1")
    assert t.status == "check" and t.check == "question" and t.round == 2
    assert "same rework text" in t.section("Notes") and "Rename x to total." in t.section("Notes")


def test_ask_and_answer_relaunches(home: Path) -> None:
    add(CODE_TASK)
    sched.tick()
    flow.ask(Store(), "DEMO-1", "qa", "Which currency?")
    assert started(sched.tick()) == []
    flow.answer(Store(), "DEMO-1", "EUR")
    assert started(sched.tick()) == ["DEMO-1 qa (cases)"]


def test_reap_lost_sessions(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    add(CODE_TASK)
    sched.tick()
    cfg = {"lost_after_minutes": 0}
    assert sched.reap(Store(), cfg, {}) == ["DEMO-1 qa: session lost, will restart"]
    assert Store().get("DEMO-1").lanes["qa"] == "todo"
    for _ in range(2):
        sched.tick()
        sched.reap(Store(), cfg, {})
    t = Store().get("DEMO-1")
    assert t.status == "check" and t.check == "question"
    assert sched.reap(Store(), cfg, None) == []


def test_pause_blocks_launches(home: Path) -> None:
    add(CODE_TASK)
    sched.set_paused(True)
    assert started(sched.tick()) == []
    sched.set_paused(False)
    assert len(started(sched.tick())) == 1


def test_cancel_and_autoclose(home: Path) -> None:
    add(CODE_TASK)
    flow.cancel(Store(), "DEMO-1", "not needed")
    t = Store().get("DEMO-1")
    assert t.status == "done" and t.resolution == "cancelled"
    add("- {title: Write the README, role: writer, goal: Explain how to run the app., done_when: [README draft]}")
    sched.tick()
    finish("DEMO-2", "writer")
    store = Store()
    t = store.get("DEMO-2")
    t.updated = "2020-01-01T00:00:00"
    from foxos.store import atomic_write, dump_task

    atomic_write(store.task_path("DEMO-2"), dump_task(t))
    assert flow.autoclose(store, 7) == ["DEMO-2"]


def test_missing_dependency_does_not_break_tick(home: Path) -> None:
    add("- {ref: a, title: Base task, role: developer, goal: Do the base change first., done_when: [a], area: x, qa: false}\n"
        "- {title: Next task, role: developer, goal: Build on the base change., done_when: [b], area: y, qa: false, after: [a]}")
    Store().task_path("DEMO-1").unlink()
    assert started(sched.tick()) == []


def test_cleanup_stops_only_finished_sessions(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr("foxos.sched.run_stop", lambda short: (calls.append(["claude", "stop", short]) or True, ""))
    add("- {title: Write docs, role: writer, goal: Explain how to run the app., done_when: [draft]}")
    sched.tick()
    sid = Store().get("DEMO-1").sessions["writer"]
    assert sched.cleanup(Store(), {sid: {"state": "idle"}}) == []  # still working
    finish("DEMO-1", "writer")
    assert len(sched.cleanup(Store(), {sid: {"state": "running"}})) == 0
    assert len(sched.cleanup(Store(), {sid: {"state": "idle"}})) == 1
    assert calls and calls[-1][1:] == ["stop", sid[:8]]
    assert sched.cleanup(Store(), {sid: {"state": "idle"}}) == []  # only once
