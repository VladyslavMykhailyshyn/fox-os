"""Liveness of background sessions, worktree reuse, remote base, area overlap, release lock split."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from conftest import GIT_ENV, ROOT, git
from foxos import flow, gitops, sched
from foxos import checks
from foxos.checks import done_checks
from foxos.config import FoxError
from foxos.store import Store

QUICK = "- {{title: {title}, role: developer, goal: Change the app in some way., done_when: [x], area: {area}, qa: {qa}}}\n"


def add(*items: tuple[str, str], qa: bool = False) -> None:
    text = "".join(QUICK.format(title=t, area=a, qa=str(qa).lower()) for t, a in items)
    flow.add_tasks(Store(), "demo", flow.parse_new_tasks(yaml.safe_load(text)))


def finish(task_id: str, lane: str) -> None:
    store = Store()
    flow.add_result(store, task_id, lane, "Verdict: PASS. Work done. [verified]")
    flow.done(store, task_id, lane, done_checks(store.project_of(task_id)))


def started(msgs: list[str]) -> list[str]:
    return sorted(m.split(":")[0] for m in msgs if "started" in m)


def ms(when: dt.datetime) -> float:
    return when.timestamp() * 1000


def to_release(task_id: str) -> None:
    sched.tick()
    finish(task_id, "developer")
    sched.tick()
    finish(task_id, "reviewer")
    assert Store().get(task_id).lanes == {"release": "todo"}


# ---------------------------------------------------------------- 1. remote base for the tamper check

@pytest.fixture()
def remote(project_dir: Path, tmp_path: Path) -> Path:
    """Bare origin for the demo repo, then a commit lands on origin/main only (like a push-main release)."""
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    git(project_dir, "remote", "add", "origin", str(bare))
    git(project_dir, "push", "-q", "origin", "main")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True, env={**os.environ, **GIT_ENV})
    (other / "tests" / "test_app.py").write_text(
        "import pytest\n\n@pytest.mark.skip\ndef test_x():\n    assert True\n", encoding="utf-8")
    git(other, "commit", "-qam", "released elsewhere: skip marker already on origin")
    git(other, "push", "-q", "origin", "main")
    gitops._fetched.clear()
    return bare


def test_tamper_check_uses_remote_target(home: Path, project_dir: Path, remote: Path) -> None:
    add(("Change app", "cli"))
    sched.tick()
    wt = project_dir / ".fox/wt/DEMO-1"
    # the author branch starts from origin/main, not from the stale local main
    assert git(wt, "rev-parse", "HEAD") == git(project_dir, "rev-parse", "origin/main")
    assert git(project_dir, "rev-parse", "main") != git(project_dir, "rev-parse", "origin/main")
    (wt / "app.py").write_text("x = 3\n", encoding="utf-8")
    git(wt, "commit", "-qam", "feat")
    proj = Store().project("demo")
    assert checks.test_tamper_report(proj, Store().get("DEMO-1")) == ""
    finish("DEMO-1", "developer")
    assert "fox check" not in Store().get("DEMO-1").section("Result")


def test_tamper_check_still_flags_real_changes_with_remote(home: Path, project_dir: Path, remote: Path) -> None:
    add(("Change app", "cli"))
    sched.tick()
    wt = project_dir / ".fox/wt/DEMO-1"
    (wt / "tests" / "test_app.py").write_text("def test_x():\n    assert 1\n", encoding="utf-8")
    git(wt, "commit", "-qam", "edit test")
    report = checks.test_tamper_report(Store().project("demo"), Store().get("DEMO-1"))
    assert "Existing test edited: `tests/test_app.py`" in report
    assert "skip marker" not in report  # the marker came from origin/main, not from the author


def test_base_ref_prefers_newer_local_branch(home: Path, project_dir: Path, remote: Path) -> None:
    repo = Store().project("demo").repo("app")
    assert gitops.base_ref(repo) == "origin/main"
    git(project_dir, "merge", "-q", "--ff-only", "origin/main")
    (project_dir / "app.py").write_text("x = 9\n", encoding="utf-8")
    git(project_dir, "commit", "-qam", "local only (ship none)")
    assert gitops.base_ref(repo, fetch=False) == "main"


def test_base_ref_without_remote(home: Path) -> None:
    assert gitops.base_ref(Store().project("demo").repo("app")) == "main"


# ---------------------------------------------------------------- 2. liveness and duplicate launches

def test_parse_bg_id() -> None:
    assert sched.parse_bg_id("backgrounded · 46d1578d · APP-17 release\n  claude agents") == "46d1578d"
    assert sched.parse_bg_id("session 1d678ae4-937d-4cfe-aae5-08ca0b3fdacf started") == "1d678ae4"
    assert sched.parse_bg_id("dry-run") is None


def launched() -> int:
    path = Path(os.environ["FOX_HOME"]) / "state" / "launches.jsonl"
    return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0


def test_bg_id_recorded_and_session_env(home: Path, project_dir: Path) -> None:
    add(("Change app", "cli"))
    sched.tick(runner=lambda cmd, cwd: "backgrounded · abcd1234 · DEMO-1 developer")
    t = Store().get("DEMO-1")
    sid = t.sessions["developer"]
    assert sched.load_registry()[sid]["bg"] == "abcd1234"
    cmd = sched.build_command(Store().project("demo"), t, "developer", "author", sid, "p", {"permission_mode": "auto"})
    settings = json.loads(cmd[cmd.index("--settings") + 1])
    assert settings["env"]["FOX_SESSION"] == sid


def age_lane(task_id: str, lane: str, minutes: int = 30) -> dt.datetime:
    store = Store()
    t = store.get(task_id)
    when = dt.datetime.now().replace(microsecond=0) - dt.timedelta(minutes=minutes)
    t.started[lane] = when.isoformat()
    store.save(t)
    return when


def test_reap_finds_session_by_bg_id_and_by_name(home: Path, project_dir: Path) -> None:
    add(("Change app", "cli"))
    sched.tick(runner=lambda cmd, cwd: "backgrounded · abcd1234 · DEMO-1 developer")
    when = age_lane("DEMO-1", "developer")
    cfg = {"lost_after_minutes": 10}
    root = project_dir.as_posix().replace("/", "\\")
    by_bg = {"abcd1234-0000-4000-8000-000000000000": {"name": "DEMO-1 developer", "state": "blocked",
                                                      "cwd": root, "startedAt": ms(when)}}
    assert sched.reap(Store(), cfg, by_bg) == []  # its own session, even blocked, is alive
    by_name = {"ffff0000-0000-4000-8000-000000000000": {"name": "DEMO-1 developer", "state": "working",
                                                        "cwd": root, "startedAt": ms(when) + 5000}}
    assert sched.reap(Store(), cfg, by_name) == []
    old_round = {"ffff0000-0000-4000-8000-000000000000": {"name": "DEMO-1 developer", "state": "working",
                                                          "cwd": root, "startedAt": ms(when) - 3_600_000}}
    blocked_by_name = {"ffff0000-0000-4000-8000-000000000000": {"name": "DEMO-1 developer", "state": "blocked",
                                                                "cwd": root, "startedAt": ms(when) + 5000}}
    idle_by_name = {"ffff0000-0000-4000-8000-000000000000": {"name": "DEMO-1 developer", "state": "done",
                                                             "cwd": root, "startedAt": ms(when) + 5000}}
    for live in (old_round, blocked_by_name, idle_by_name):
        assert sched.find_live(Store().get("DEMO-1"), "developer", project_dir, live, since=when.isoformat()) is None
    own_idle = {"abcd1234-0000-4000-8000-000000000000": {"name": "DEMO-1 developer", "state": "done",
                                                         "cwd": root, "startedAt": ms(when)}}
    assert sched.reap(Store(), cfg, own_idle) == []  # its own session is listed: it may wait for a command
    assert sched.reap(Store(), cfg, idle_by_name) == ["DEMO-1 developer: session lost, will restart"]


def test_no_duplicate_launch_while_session_runs(home: Path, project_dir: Path) -> None:
    add(("Change app", "cli"))
    sched.tick()
    when = age_lane("DEMO-1", "developer")
    # an old fox reaped the lane by mistake: lane is todo, but its session still works
    store = Store()
    t = store.get("DEMO-1")
    t.lanes["developer"] = "todo"
    store.save(t)
    before = launched()
    live = {"ffff0000-0000-4000-8000-000000000000": {"name": "DEMO-1 developer", "state": "working",
                                                     "cwd": project_dir.as_posix(), "startedAt": ms(when) + 1000}}
    msgs = sched.tick(live=live)
    assert launched() == before and any("still runs this lane" in m for m in msgs)
    assert Store().get("DEMO-1").lanes["developer"] == "todo"
    msgs = sched.tick(live={})  # the session is gone: launch again
    assert launched() == before + 1 and started(msgs) == ["DEMO-1 developer (author)"]


def test_cleanup_stops_finished_session_by_bg_id(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    add(("Change app", "cli"))
    sched.tick(runner=lambda cmd, cwd: "backgrounded · abcd1234 · DEMO-1 developer")
    finish("DEMO-1", "developer")
    calls: list[list[str]] = []
    monkeypatch.setattr("foxos.sched.run_stop", lambda short: (calls.append(["claude", "stop", short]) or True, ""))
    live = {"abcd1234-0000-4000-8000-000000000000": {"state": "done"}}
    assert len(sched.cleanup(Store(), live)) == 1
    assert calls[-1][1:] == ["stop", "abcd1234"]


# ---------------------------------------------------------------- 2b. worktrees

def test_verify_worktree_reused_on_relaunch_and_rebuilt_on_new_work(home: Path, project_dir: Path) -> None:
    add(("Change app", "cli"), qa=True)
    sched.tick()
    finish("DEMO-1", "qa")
    sched.tick()
    wt, qa = project_dir / ".fox/wt/DEMO-1", project_dir / ".fox/wt/DEMO-1-qa"
    (wt / "app.py").write_text("x = 2\n", encoding="utf-8")
    git(wt, "commit", "-qam", "feat")
    (qa / "tests" / "test_e2e.py").write_text("def test_e2e():\n    assert True\n", encoding="utf-8")
    git(qa, "add", "-A")
    git(qa, "commit", "-qm", "e2e")
    finish("DEMO-1", "developer")
    finish("DEMO-1", "qa")
    sched.tick()
    verify = project_dir / ".fox/wt/DEMO-1-verify"
    (verify / "notes.txt").write_text("qa fix\n", encoding="utf-8")
    git(verify, "add", "-A")
    git(verify, "commit", "-qm", "qa fix in verify")
    sched.restart(Store(), "DEMO-1")  # lanes back to todo; sessions stopped (dry: no-op)
    msgs = sched.tick()
    assert "DEMO-1 qa (verify)" in started(msgs)
    assert (verify / "notes.txt").exists(), "relaunch keeps the verify work"
    # new author work in a new round: verify is rebuilt from scratch
    flow.add_result(Store(), "DEMO-1", "reviewer", "CHANGES [verified]")
    flow.rework(Store(), "DEMO-1", "reviewer", "Rename x.")
    sched.tick()
    (wt / "app.py").write_text("y = 2\n", encoding="utf-8")
    git(wt, "commit", "-qam", "rename")
    finish("DEMO-1", "developer")
    sched.tick()
    assert not (verify / "notes.txt").exists()
    assert (verify / "app.py").read_text() == "y = 2\n"


def test_worktree_folder_that_cannot_be_removed_goes_to_owner(home: Path, project_dir: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    add(("Change app", "cli"))
    monkeypatch.setattr("foxos.sched.WT_BUSY_GAP", 0)
    blocker = project_dir / ".fox/wt/DEMO-1"
    blocker.mkdir(parents=True)
    (blocker / "locked.log").write_text("in use", encoding="utf-8")  # fox never deletes files here
    msgs = sched.tick()
    assert any("worktree folder busy" in m and "Remove-Item" in m for m in msgs)
    t = Store().get("DEMO-1")
    assert t.attempts == 0 and t.wt_fails == 1 and t.lanes["developer"] == "todo" and t.status == "todo"
    sched.tick()
    sched.tick()
    t = Store().get("DEMO-1")
    assert t.status == "check" and t.check == "question"
    assert "QUESTION from fox" in t.section("Notes")
    assert sched.tick() == []  # no endless retry


def test_existing_worktree_is_reused(home: Path, project_dir: Path) -> None:
    add(("Change app", "cli"))
    sched.tick()
    wt = project_dir / ".fox/wt/DEMO-1"
    (wt / "draft.txt").write_text("work in progress\n", encoding="utf-8")
    sched.restart(Store(), "DEMO-1")
    sched.tick()
    assert (wt / "draft.txt").exists()


# ---------------------------------------------------------------- 3. parallelism

@pytest.mark.parametrize("a,b,overlap", [
    ("backend/apps/workflow", "backend/apps/workflow/files", True),
    ("backend/apps/workflow", "backend/apps/workflow", True),
    ("Backend\\apps\\workflow/", "backend/apps/workflow", True),
    ("backend/apps/workflow", "backend/apps/workflows", False),
    ("backend/apps/workflow", "backend/apps/users", False),
    ("frontend/src/a, backend/apps/x", "backend/apps/x/models.py", True),
    (None, "", True),
    (None, "cli", False),
])
def test_areas_overlap(a: str | None, b: str | None, overlap: bool) -> None:
    assert sched.areas_overlap(a, b) is overlap
    assert sched.areas_overlap(b, a) is overlap


def test_nested_areas_wait_and_separate_areas_run(home: Path) -> None:
    add(("Workflow", "backend/apps/workflow"), ("Workflow files", "backend/apps/workflow/files"),
        ("Users", "backend/apps/users"))
    assert started(sched.tick()) == ["DEMO-1 developer (author)", "DEMO-3 developer (author)"]
    waits = sched.wait_reasons(Store(), {"max_parallel": 8})
    assert waits["DEMO-2"] == {"why": "area", "who": "DEMO-1"}


def test_started_tasks_with_overlapping_areas_do_not_block_each_other(home: Path) -> None:
    add(("Workflow", "backend/apps/workflow"), ("Workflow files", "backend/apps/workflow/files"))
    store = Store()
    for tid in ("DEMO-1", "DEMO-2"):  # both started under the old exact-match rule
        t = store.get(tid)
        t.lanes["developer"] = "done"
        flow.advance(t)
        store.save(t)
    assert started(sched.tick()) == ["DEMO-1 reviewer (review)", "DEMO-2 reviewer (review)"]


def test_release_lock_frees_after_push(home: Path) -> None:
    add(("First", "a"), ("Second", "b"))
    for tid in ("DEMO-1", "DEMO-2"):
        to_release(tid)
    t1, t2 = Store().get("DEMO-1"), Store().get("DEMO-2")
    assert {t1.lanes["release"], t2.lanes["release"]} == {"doing", "todo"}
    first, second = ("DEMO-1", "DEMO-2") if t1.lanes["release"] == "doing" else ("DEMO-2", "DEMO-1")
    assert sched.wait_reasons(Store(), {"max_parallel": 8})[second] == {"why": "release", "who": first}
    assert started(sched.tick()) == []
    with pytest.raises(FoxError):
        flow.pushed(Store(), first, "reviewer")
    flow.pushed(Store(), first, "release")
    assert Store().get(first).pushed
    assert started(sched.tick()) == [f"{second} release (release)"]
    prompt_task = Store().get(first)
    proj = Store().project("demo")
    text = sched.build_prompt(proj, prompt_task, "release", "release", None, None, "")
    assert "was pushed at" in text and "pushed " + first not in text
    fresh = sched.build_prompt(proj, Store().get(second), "release", "release", None, None, "")
    assert f"pushed {second} --lane release" in fresh


def test_pushed_rules_and_reset_on_rework(home: Path) -> None:
    add(("First", "a"))
    with pytest.raises(FoxError, match="release lane only"):
        flow.pushed(Store(), "DEMO-1", "developer")
    to_release("DEMO-1")
    sched.tick()
    flow.pushed(Store(), "DEMO-1", "release")
    flow.add_result(Store(), "DEMO-1", "release", "Deploy failed. [verified]")
    flow.rework(Store(), "DEMO-1", "release", "Conflict in app.py.")
    t = Store().get("DEMO-1")
    assert t.pushed is None and t.step == "author"


def test_project_max_parallel(home: Path, project_dir: Path) -> None:
    manifest = project_dir / ".fox" / "project.yaml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "max_parallel: 1\n", encoding="utf-8")
    add(("One", "a"), ("Two", "b"))
    assert started(sched.tick()) == ["DEMO-1 developer (author)"]
    assert sched.wait_reasons(Store(), {"max_parallel": 8})["DEMO-2"] == {"why": "project", "who": "demo"}


def test_project_max_parallel_from_local_config(home: Path) -> None:
    (home / "config.local.yaml").write_text("project_max_parallel:\n  demo: 1\n", encoding="utf-8")
    add(("One", "a"), ("Two", "b"))
    assert started(sched.tick()) == ["DEMO-1 developer (author)"]


def test_old_task_file_without_pushed_loads(home: Path) -> None:
    add(("One", "a"))
    store = Store()
    path = store.task_path("DEMO-1")
    text = path.read_text(encoding="utf-8").replace("pushed: null\n", "")
    path.write_text(text, encoding="utf-8")
    assert Store().get("DEMO-1").pushed is None


# ---------------------------------------------------------------- guard with real background ids

GUARD = ROOT / "plugins" / "fox" / "hooks" / "guard.py"


def run_guard(home: Path, event: str, payload: dict[str, Any], env: dict[str, str] | None = None) -> Any:
    clean = {k: v for k, v in os.environ.items() if k != "FOX_SESSION"}
    proc = subprocess.run([sys.executable, str(GUARD), event], input=json.dumps(payload), capture_output=True,
                          text=True, env={**clean, "FOX_HOME": str(home), **(env or {})}, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout) if proc.stdout.strip() else None


@pytest.fixture()
def bg_reg(home: Path) -> dict[str, Any]:
    root = (home.parent / "demo").as_posix()
    data = {
        "fox-dev-uuid": {"task": "DEMO-1", "lane": "developer", "mode": "author", "root": root, "bg": "abcd1234",
                         "worktree": f"{root}/.fox/wt/DEMO-1", "deny": [], "started": "2099-01-01T00:00:00"},
        "fox-qa-uuid": {"task": "DEMO-1", "lane": "qa", "mode": "verify", "root": root,
                        "worktree": f"{root}/.fox/wt/DEMO-1-verify", "qa_worktree": f"{root}/.fox/wt/DEMO-1-qa",
                        "deny": [], "started": "2099-01-01T00:00:00"},
    }
    (home / "state").mkdir(exist_ok=True)
    (home / "state" / "sessions.json").write_text(json.dumps(data), encoding="utf-8")
    return data


def push(session: str) -> dict[str, Any]:
    return {"session_id": session, "tool_name": "Bash", "tool_input": {"command": "git push origin HEAD:main"}}


def is_denied(out: Any) -> bool:
    return bool(out) and out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_guard_finds_session_by_bg_id_and_env(home: Path, bg_reg: dict[str, Any]) -> None:
    assert is_denied(run_guard(home, "pre", push("abcd1234-1111-4111-8111-111111111111")))
    assert is_denied(run_guard(home, "pre", push("99999999-1111-4111-8111-111111111111"), {"FOX_SESSION": "fox-dev-uuid"}))
    assert run_guard(home, "pre", push("99999999-1111-4111-8111-111111111111")) is None  # not a fox session


def test_guard_lets_qa_verify_fix_tests_in_qa_worktree(home: Path, bg_reg: dict[str, Any]) -> None:
    root = bg_reg["fox-qa-uuid"]["root"]

    def write(p: str) -> dict[str, Any]:
        return {"session_id": "fox-qa-uuid", "tool_name": "Write", "tool_input": {"file_path": p}}

    assert not is_denied(run_guard(home, "pre", write(f"{root}/.fox/wt/DEMO-1-qa/tests/e2e.py")))
    assert is_denied(run_guard(home, "pre", write(f"{root}/.fox/wt/DEMO-1/app.py")))


def test_stop_guard_with_bg_id(home: Path, bg_reg: dict[str, Any]) -> None:
    add(("One", "a"))
    store = Store()
    t = store.get("DEMO-1")
    t.lanes["developer"] = "doing"
    t.sessions["developer"] = "fox-dev-uuid"
    store.save(t)
    out = run_guard(home, "stop", {"session_id": "abcd1234-1111-4111-8111-111111111111"})
    assert out and out["decision"] == "block"
