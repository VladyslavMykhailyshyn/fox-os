from __future__ import annotations

import json
import re
from pathlib import Path

import yaml
from foxos import flow, sched
from foxos.store import ROLES, Store

AGENT = Path(__file__).resolve().parent.parent / "plugins" / "fox" / "agents" / "thinker.md"


def add(text: str) -> list:
    return flow.add_tasks(Store(), "demo", flow.parse_new_tasks(yaml.safe_load(text)))


def launches(home: Path) -> list[list[str]]:
    lines = (home / "state" / "launches.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(x)["cmd"] for x in lines]


def test_role_accepted_and_model_is_fable() -> None:
    assert "thinker" in ROLES
    head = AGENT.read_text(encoding="utf-8").split("---")[1]
    assert re.search(r"^name: thinker$", head, re.M) and re.search(r"^model: fable$", head, re.M)


def test_thinker_without_repo_is_document_task(home: Path) -> None:
    add("- {title: Design the sync, role: thinker, goal: Design the sync protocol for offline use., done_when: [design doc in .fox/out]}")
    t = Store().get("DEMO-1")
    assert t.repo is None and not t.code and not t.qa
    assert t.step == "author" and t.lanes == {"thinker": "todo"}
    assert [m.split(":")[0] for m in sched.tick() if "started" in m] == ["DEMO-1 thinker (author)"]
    cmd = launches(home)[0]
    assert "fox:thinker" in cmd


def test_thinker_with_repo_is_code_task_in_author_lane(home: Path, project_dir: Path) -> None:
    add("- {title: Hard scheduler, role: thinker, repo: app, goal: Implement the hard scheduling algorithm., done_when: [tests pass]}")
    t = Store().get("DEMO-1")
    assert t.repo == "app" and t.code and t.qa and t.step == "cases"
    flow.add_result(Store(), "DEMO-1", "qa", "Cases written. [verified]")
    flow.done(Store(), "DEMO-1", "qa")
    t = Store().get("DEMO-1")
    assert t.step == "author" and t.lanes == {"thinker": "todo", "qa": "todo"}
    sched.tick()
    assert (project_dir / ".fox" / "wt" / "DEMO-1" / ".git").exists()
