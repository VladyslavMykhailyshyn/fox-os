"""`fox test`: tiers, short output, reuse of green runs, known-red record, run log."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

from conftest import git
from foxos import cli, sched, testrun
from foxos.config import FoxError, load_config
from foxos.config import test_wrapper_on as wrapper_on
from foxos.store import Store
from test_flow import CODE_TASK, add

PY = f'"{Path(sys.executable).as_posix()}"'

FAKE = """\
import os, sys
from pathlib import Path
here = Path(__file__).parent
n = here / "count.txt"
n.write_text(str(int(n.read_text() if n.exists() else 0) + 1))
mode = (here / "mode.txt").read_text().strip() if (here / "mode.txt").exists() else "pass"
tier = sys.argv[1]
if tier == "fast":
    (here / "changed.txt").write_text(Path(os.environ["FOX_CHANGED"]).read_text())
if mode == "pass":
    print("all good")
elif mode == "fail":
    print("collected 3 items")
    for i in range(20):
        print(f"FAILED tests/test_x.py::test_{i} - boom")
        print("E   assert 0")
    print("20 failed in 1s")
    sys.exit(1)
elif mode == "unknown":
    for i in range(100):
        print(f"noise {i}")
    sys.exit(1)
elif mode == "big":
    for i in range(500):
        print(f"line {i}")
elif mode == "hang":
    import time
    time.sleep(60)
"""


@pytest.fixture()
def rig(home: Path, project_dir: Path, tmp_path: Path):  # type: ignore[no-untyped-def]
    add(CODE_TASK.replace("area: cli", "area: cli\n  qa: false"))
    wt = project_dir / ".fox" / "wt" / "DEMO-1"
    git(project_dir, "worktree", "add", "-q", "-b", "fox/DEMO-1", str(wt))
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "fake.py").write_text(FAKE, encoding="utf-8")
    manifest = project_dir / ".fox" / "project.yaml"

    def configure(**extra: object) -> None:
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["repos"]["app"].update({"test": f"{PY} {tools.as_posix()}/fake.py full", **extra})
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    configure(test_fast=f"{PY} {tools.as_posix()}/fake.py fast")

    def runs() -> int:
        f = tools / "count.txt"
        return int(f.read_text()) if f.exists() else 0

    def mode(m: str) -> None:
        (tools / "mode.txt").write_text(m, encoding="utf-8")

    class Rig:
        pass

    r = Rig()
    r.wt, r.tools, r.configure, r.runs, r.mode, r.project_dir = wt, tools, configure, runs, mode, project_dir  # type: ignore[attr-defined]
    return r


def call(rig, *extra: str, lane: str = "developer"):  # type: ignore[no-untyped-def]
    return cli.main(["test", "DEMO-1", "--lane", lane, "--dir", str(rig.wt), *extra])


def log_rows() -> list[dict]:  # type: ignore[type-arg]
    return testrun.read_log()


def test_full_runs_logs_and_records_green(rig, capsys) -> None:  # type: ignore[no-untyped-def]
    assert call(rig) == 0
    out = capsys.readouterr().out
    assert out.startswith("PASS tier=full") and "log=" in out
    assert rig.runs() == 1
    green = Store().get("DEMO-1").green
    assert green[-1]["tier"] == "full" and green[-1]["lane"] == "developer"
    logs = list((rig.project_dir / ".fox" / "out" / "DEMO-1-test").glob("developer-full-*.log"))
    assert len(logs) == 1 and "all good" in logs[0].read_text(encoding="utf-8")


def test_second_call_reuses_without_running(rig, capsys) -> None:  # type: ignore[no-untyped-def]
    call(rig)
    capsys.readouterr()
    assert call(rig, lane="reviewer") == 0
    assert capsys.readouterr().out.startswith("REUSE")
    assert rig.runs() == 1
    assert [r["result"] for r in log_rows()] == ["pass", "reuse"]


def test_fail_records_red_and_known_red_blocks_rerun(rig, capsys) -> None:  # type: ignore[no-untyped-def]
    rig.mode("fail")
    assert call(rig) == 1
    out = capsys.readouterr().out
    assert out.startswith("FAIL tier=full") and "FAILED tests/test_x.py::test_0" in out
    assert "more failure lines" in out
    assert len(out.splitlines()) <= 40
    red = Store().get("DEMO-1").red
    assert red[0]["tree"] and red[0]["failed"][0] == "tests/test_x.py::test_0"
    assert call(rig, lane="qa") == 3
    out = capsys.readouterr().out
    assert out.startswith("KNOWN-RED") and "Do not rerun" in out
    assert rig.runs() == 1
    assert [r["result"] for r in log_rows()] == ["fail", "known-red"]


def test_new_commit_after_known_red_runs_again(rig) -> None:  # type: ignore[no-untyped-def]
    rig.mode("fail")
    call(rig)
    (rig.wt / "app.py").write_text("x = 2\n", encoding="utf-8")
    git(rig.wt, "commit", "-qam", "change")
    rig.mode("pass")
    assert call(rig) == 0
    assert rig.runs() == 2
    task = Store().get("DEMO-1")
    assert task.green and len(task.red) == 1  # the red record of the old tree stays


def test_rerun_flag_runs_again_and_green_clears_red(rig) -> None:  # type: ignore[no-untyped-def]
    rig.mode("fail")
    call(rig)
    rig.mode("pass")
    assert call(rig, "--rerun") == 0
    assert rig.runs() == 2
    task = Store().get("DEMO-1")
    assert task.red == [] and task.green
    assert [r["mode"] for r in log_rows()] == ["run", "rerun"]


def test_same_failures_on_new_tree_are_flagged(rig, capsys) -> None:  # type: ignore[no-untyped-def]
    rig.mode("fail")
    call(rig)
    (rig.wt / "app.py").write_text("x = 2\n", encoding="utf-8")
    git(rig.wt, "commit", "-qam", "change")
    capsys.readouterr()
    assert call(rig) == 1
    assert "SAME-FAILURES" in capsys.readouterr().out


def test_dirty_full_refused_fast_runs_and_is_not_recorded(rig, capsys) -> None:  # type: ignore[no-untyped-def]
    (rig.wt / "app.py").write_text("x = 9\n", encoding="utf-8")
    assert call(rig) == 1
    assert capsys.readouterr().out.startswith("REFUSED") and rig.runs() == 0
    assert call(rig, "--tier", "fast") == 0
    assert "not recorded" in capsys.readouterr().out
    task = Store().get("DEMO-1")
    assert task.green == [] and task.red == []


def test_fast_gets_changed_paths_committed_and_uncommitted(rig) -> None:  # type: ignore[no-untyped-def]
    (rig.wt / "a.txt").write_text("a", encoding="utf-8")
    git(rig.wt, "add", "a.txt")
    git(rig.wt, "commit", "-qm", "a")
    (rig.wt / "app.py").write_text("x = 5\n", encoding="utf-8")
    (rig.wt / "new.txt").write_text("n", encoding="utf-8")
    assert call(rig, "--tier", "fast") == 0
    changed = (rig.tools / "changed.txt").read_text(encoding="utf-8").split()
    assert {"a.txt", "app.py", "new.txt"} <= set(changed)


def test_fast_without_test_fast_exits_2(rig, capsys) -> None:  # type: ignore[no-untyped-def]
    rig.configure(test_fast="")
    assert call(rig, "--tier", "fast") == 2
    assert "no fast tier" in capsys.readouterr().out and rig.runs() == 0


def test_output_is_at_most_40_lines_for_big_and_unknown_output(rig, capsys) -> None:  # type: ignore[no-untyped-def]
    rig.mode("unknown")
    assert call(rig) == 1
    out = capsys.readouterr().out.splitlines()
    assert len(out) <= 40 and out[-1] == "noise 99" and len(out) == 31  # header + last 30
    (rig.wt / "app.py").write_text("x = 7\n", encoding="utf-8")
    git(rig.wt, "commit", "-qam", "c")
    rig.mode("big")
    assert call(rig) == 0
    assert len(capsys.readouterr().out.splitlines()) <= 40


def test_timeout_stops_the_process(rig, capsys) -> None:  # type: ignore[no-untyped-def]
    rig.mode("hang")
    rig.configure(test_timeout_minutes=1)
    import foxos.testrun as tr

    orig = tr.run_command

    def quick(cmd, cwd, env, logfile, timeout_s, shell):  # type: ignore[no-untyped-def]
        return orig(cmd, cwd, env, logfile, 1.5, shell)

    tr.run_command = quick  # type: ignore[assignment]
    try:
        assert call(rig) != 0
    finally:
        tr.run_command = orig  # type: ignore[assignment]
    assert capsys.readouterr().out.startswith("FAIL timeout")
    assert log_rows()[-1]["result"] == "timeout"


def test_old_green_without_tier_is_reused_for_full(rig, capsys) -> None:  # type: ignore[no-untyped-def]
    from foxos import flow

    flow.tested(Store(), "DEMO-1", "developer", rig.wt, Store().project("demo").repo("app").test, True)
    assert "tier" not in Store().get("DEMO-1").green[0]
    assert call(rig, lane="reviewer") == 0
    assert capsys.readouterr().out.startswith("REUSE") and rig.runs() == 0


def test_fox_tested_still_sees_a_fox_test_green(rig, capsys) -> None:  # type: ignore[no-untyped-def]
    call(rig)
    capsys.readouterr()
    cmd = Store().project("demo").repo("app").test
    assert cli.main(["tested", "DEMO-1", "--lane", "reviewer", "--dir", str(rig.wt), "--cmd", cmd, "--check"]) == 0
    assert "REUSE" in capsys.readouterr().out


def test_extra_arguments_are_rejected(rig) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(SystemExit):
        cli.main(["test", "DEMO-1", "--lane", "developer", "-k", "foo"])
    with pytest.raises(SystemExit):
        cli.main(["test", "DEMO-1", "--lane", "developer", "extra"])


def test_logs_keep_the_ten_newest(rig) -> None:  # type: ignore[no-untyped-def]
    folder = rig.project_dir / ".fox" / "out" / "DEMO-1-test"
    folder.mkdir(parents=True)
    import os
    for i in range(12):
        f = folder / f"old-{i}.log"
        f.write_text("x", encoding="utf-8")
        os.utime(f, (1000 + i, 1000 + i))
    call(rig)
    names = sorted(p.name for p in folder.glob("*.log"))
    assert len(names) == 10 and "old-0.log" not in names and "old-1.log" not in names


def test_wrapper_switch_defaults_off_and_prompt_follows(home: Path, project_dir: Path) -> None:
    assert wrapper_on(load_config(), "demo") is False
    add(CODE_TASK.replace("area: cli", "area: cli\n  qa: false"))
    store = Store()
    task, proj = store.get("DEMO-1"), store.project("demo")

    def prompt() -> str:
        return sched.build_prompt(proj, task, "developer", "author", None, None, "")

    assert "fox.py test" not in prompt() and "Tests: pytest." in prompt()
    (home / "config.local.yaml").write_text("test_wrapper: [demo]\n", encoding="utf-8")
    assert wrapper_on(load_config(), "demo") and not wrapper_on(load_config(), "other")
    assert 'fox.py test DEMO-1 --lane developer --tier fast|full' in prompt()
    (home / "config.local.yaml").write_text("test_wrapper: all\n", encoding="utf-8")
    assert wrapper_on(load_config(), "other")


def test_report_counts_reuse_and_minutes(rig, capsys) -> None:  # type: ignore[no-untyped-def]
    call(rig)
    call(rig, lane="reviewer")
    capsys.readouterr()
    assert cli.main(["test-report"]) == 0
    out = capsys.readouterr().out
    assert "REUSE 1 (50%)" in out and "Пороги" in out
    row = json.loads(testrun.log_path().read_text(encoding="utf-8").splitlines()[0])
    assert {"at", "task", "lane", "mode", "tier", "tree", "result", "seconds", "log", "cmd"} <= set(row)
    assert "Найдовші команди:" in out and row["cmd"][:20] in out


def test_report_lists_longest_commands_first(rig, capsys) -> None:  # type: ignore[no-untyped-def]
    for sec, cmd in ((5, "slow-one"), (90, "slowest"), (1, "quick")):
        testrun.append_log({"at": "x", "task": "DEMO-1", "project": "demo", "lane": "developer", "tier": "full",
                            "mode": "run", "result": "pass", "seconds": sec, "log": "", "cmd": cmd})
    capsys.readouterr()
    assert cli.main(["test-report"]) == 0
    out = capsys.readouterr().out
    assert out.index("slowest") < out.index("slow-one") < out.index("quick")
    assert "1.5 хв" in out


def test_no_test_command_is_an_error(rig) -> None:  # type: ignore[no-untyped-def]
    rig.configure(test="")
    with pytest.raises(FoxError):
        testrun.run_tests(Store(), "DEMO-1", "developer", rig.wt, "full", False)
