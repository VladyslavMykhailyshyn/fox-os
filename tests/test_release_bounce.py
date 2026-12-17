"""Release bounces for rebase conflicts do not count to the round limit."""

from __future__ import annotations

from pathlib import Path

from test_flow import add, CODE_TASK, finish
from foxos import cli, flow, sched
from foxos.store import Store


def to_release(project_dir: Path) -> None:
    add(CODE_TASK.replace("area: cli", "area: cli\n  qa: false"))
    sched.tick()
    finish("DEMO-1", "developer")
    sched.tick()
    finish("DEMO-1", "reviewer")
    sched.tick()
    assert Store().get("DEMO-1").step == "release"


def bounce(reason: str, rebase: bool = False) -> None:
    flow.add_result(Store(), "DEMO-1", "release", "Conflict. [verified]")
    flow.rework(Store(), "DEMO-1", "release", reason, rebase=rebase)
    sched.tick()
    finish("DEMO-1", "developer")
    sched.tick()
    finish("DEMO-1", "reviewer")
    sched.tick()


def test_rebase_bounces_are_free(home: Path, project_dir: Path) -> None:
    to_release(project_dir)
    for _ in range(4):  # free bounces never count; counted ones would stop sooner
        bounce("Rebase on origin/main conflicts with DEMO-9 in routes.py.")
    t = Store().get("DEMO-1")
    assert t.status != "check" and t.step == "release"
    assert t.round == 4 and t.free_rounds == 4
    assert "not counted" in t.section("Result")


def test_flag_marks_free_even_without_keywords(home: Path, project_dir: Path) -> None:
    to_release(project_dir)
    bounce("routes.py needs a manual decision.", rebase=True)
    assert Store().get("DEMO-1").free_rounds == 1


def test_real_release_failures_still_count(home: Path, project_dir: Path) -> None:
    (home / "config.yaml").write_text("runner: dry\nmax_parallel: 8\nreview_rounds: 2\nreview_rounds_hard: 2\n", encoding="utf-8")
    to_release(project_dir)
    for n in range(2):
        bounce(f"Tests fail: test_total expects 18{n}.")
    flow.add_result(Store(), "DEMO-1", "release", "Fail. [verified]")
    flow.rework(Store(), "DEMO-1", "release", "Tests fail in test_other.")
    t = Store().get("DEMO-1")
    assert t.status == "check" and t.check == "question" and t.free_rounds == 0


def test_free_bounces_have_a_cap(home: Path, project_dir: Path) -> None:
    (home / "config.yaml").write_text("runner: dry\nmax_parallel: 8\nfree_rebase_bounces: 1\nreview_rounds: 2\nreview_rounds_hard: 2\n", encoding="utf-8")
    to_release(project_dir)
    for n in range(3):  # 1 free + 2 counted
        bounce(f"Rebase conflict {n}.")
    flow.add_result(Store(), "DEMO-1", "release", "Conflict. [verified]")
    flow.rework(Store(), "DEMO-1", "release", "Rebase conflict in other file.")
    t = Store().get("DEMO-1")
    assert t.check == "question" and t.free_rounds == 1


def test_other_lanes_never_free(home: Path, project_dir: Path) -> None:
    assert not flow.is_rebase_bounce("reviewer", "rebase conflict", flagged=True)
    assert flow.is_rebase_bounce("release", "Rebase on main failed")
    assert not flow.is_rebase_bounce("release", "Tests fail")


def test_cli_flag_and_prompt(home: Path, project_dir: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    to_release(project_dir)
    flow.add_result(Store(), "DEMO-1", "release", "Conflict. [verified]")
    assert cli.main(["rework", "DEMO-1", "Manual merge needed.", "--lane", "release", "--rebase"]) == 0
    assert Store().get("DEMO-1").free_rounds == 1
    store = Store()
    t = store.get("DEMO-1")
    t.step, t.lanes = "release", {"release": "todo"}  # type: ignore[assignment]
    prompt = sched.build_prompt(store.project("demo"), t, "release", "release", None, None, "")
    assert "rework DEMO-1 --lane release --rebase" in prompt and "rebase the branch" in prompt
