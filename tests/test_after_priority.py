"""`after: [ID:pushed]`, priority ordering, wait-reason log."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from foxos import flow, sched
from foxos.config import FoxError, load_config
from foxos.store import Store
from test_flow import CODE_TASK, add, started

NOAREA = "- {title: Infra setup, role: devops, goal: Set up the deploy pipeline now, done_when: [ok], area: infra}"


def two(after: str) -> None:
    add(CODE_TASK.replace("area: cli", "area: cli\n  qa: false"))
    add(CODE_TASK.replace("area: cli", f"area: web\n  qa: false\n  after: [{after}]"))


def to_release(task_id: str = "DEMO-1") -> None:
    store = Store()
    t = store.get(task_id)
    t.step, t.lanes, t.round = "release", {"release": "doing"}, 0  # type: ignore[assignment]
    t.sessions["release"] = "s1"
    store.save(t)


def test_plain_after_waits_for_close(home: Path) -> None:
    two("DEMO-1")
    to_release()
    flow.pushed(Store(), "DEMO-1", "release")
    assert started(sched.tick()) == []
    assert sched.wait_reasons(Store(), load_config())["DEMO-2"] == {"why": "after", "who": "DEMO-1"}


def test_pushed_after_starts_when_code_is_in_main(home: Path) -> None:
    two("DEMO-1:pushed")
    assert Store().get("DEMO-2").after == ["DEMO-1:pushed"]
    to_release()
    assert started(sched.tick()) == []
    assert "pushed" in sched.wait_reasons(Store(), load_config())["DEMO-2"]["who"]
    flow.pushed(Store(), "DEMO-1", "release")
    assert started(sched.tick()) == ["DEMO-2 developer (author)"]


def test_closed_suffix_keeps_old_meaning_even_with_pushed_default(home: Path) -> None:
    (home / "config.yaml").write_text("runner: dry\nmax_parallel: 8\nafter_default: pushed\n", encoding="utf-8")
    two("DEMO-1:closed")
    to_release()
    flow.pushed(Store(), "DEMO-1", "release")
    assert started(sched.tick()) == []


def test_config_default_pushed_applies_to_bare_ids(home: Path) -> None:
    (home / "config.yaml").write_text("runner: dry\nmax_parallel: 8\nafter_default: pushed\n", encoding="utf-8")
    two("DEMO-1")
    to_release()
    flow.pushed(Store(), "DEMO-1", "release")
    assert started(sched.tick()) == ["DEMO-2 developer (author)"]


def test_bad_suffix_and_refs(home: Path) -> None:
    with pytest.raises(FoxError):
        two("DEMO-1:later")
    items = flow.parse_new_tasks(__import__("yaml").safe_load(
        "- {ref: a, title: First one, role: writer, goal: Write the first draft, done_when: [x]}\n"
        "- {title: Second one, role: writer, goal: Write the second draft, done_when: [x], after: ['a:pushed']}"))
    tasks = flow.add_tasks(Store(), "demo", items)
    assert tasks[1].after == [f"{tasks[0].id}:pushed"]


def test_devops_and_priority_start_first(home: Path) -> None:
    (home / "config.yaml").write_text("runner: dry\nmax_parallel: 1\n", encoding="utf-8")
    add(CODE_TASK.replace("area: cli", "area: cli\n  qa: false"))
    add(NOAREA)
    assert started(sched.tick()) == ["DEMO-2 qa (cases)"]


def test_explicit_priority_beats_age(home: Path) -> None:
    (home / "config.yaml").write_text("runner: dry\nmax_parallel: 1\n", encoding="utf-8")
    add(CODE_TASK.replace("area: cli", "area: cli\n  qa: false"))
    add(CODE_TASK.replace("area: cli", "area: web\n  qa: false\n  priority: 3"))
    assert started(sched.tick()) == ["DEMO-2 developer (author)"]
    with pytest.raises(FoxError):
        add(CODE_TASK.replace("area: cli", "area: x\n  priority: 12"))


def test_wait_log_records_changes_once(home: Path) -> None:
    (home / "config.yaml").write_text("runner: dry\nmax_parallel: 1\n", encoding="utf-8")
    add(CODE_TASK.replace("area: cli", "area: cli\n  qa: false"))
    add(CODE_TASK.replace("area: cli", "area: web\n  qa: false"))
    sched.tick()
    sched.tick()
    log = [json.loads(x) for x in (home / "state" / "wait-log.jsonl").read_text(encoding="utf-8").splitlines()]
    mine = [x for x in log if x["task"] == "DEMO-2"]
    assert [x["why"] for x in mine] == ["slots"]  # logged once, not on every tick
    assert any(x["task"] == "DEMO-1" and x["why"] in ("next", "started") for x in log)
