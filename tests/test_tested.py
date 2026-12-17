"""`fox tested`: record the last green full test run, reuse it on the same tree."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import git
from foxos import cli, flow
from foxos.config import FoxError
from foxos.store import Store
from test_flow import CODE_TASK, add


@pytest.fixture()
def wt(home: Path, project_dir: Path) -> Path:
    add(CODE_TASK.replace("area: cli", "area: cli\n  qa: false"))  # first step: author
    path = project_dir / ".fox" / "wt" / "DEMO-1"
    git(project_dir, "worktree", "add", "-q", "-b", "fox/DEMO-1", str(path))
    return path


def test_record_and_reuse_on_same_tree(wt: Path) -> None:
    store = Store()
    assert flow.tested(store, "DEMO-1", "developer", wt, "pytest", None).startswith("RUN")
    assert "recorded" in flow.tested(store, "DEMO-1", "developer", wt, "pytest", True)
    out = flow.tested(Store(), "DEMO-1", "developer", wt, "pytest", None)
    assert out.startswith("REUSE") and "developer" in out
    assert flow.tested(Store(), "DEMO-1", "developer", wt, "pytest -k x", None).startswith("RUN")  # other command


def test_new_content_needs_a_new_run(wt: Path) -> None:
    flow.tested(Store(), "DEMO-1", "developer", wt, "pytest", True)
    (wt / "app.py").write_text("x = 2\n", encoding="utf-8")
    assert flow.tested(Store(), "DEMO-1", "developer", wt, "pytest", None).startswith("RUN: the worktree has uncommitted")
    git(wt, "commit", "-qam", "change")
    assert flow.tested(Store(), "DEMO-1", "developer", wt, "pytest", None).startswith("RUN: no green")


def test_same_tree_other_sha_is_reused(wt: Path) -> None:
    """A commit with the same content (an empty rebase result) keeps the green run."""
    flow.tested(Store(), "DEMO-1", "developer", wt, "pytest", True)
    git(wt, "commit", "-q", "--allow-empty", "-m", "empty")
    assert flow.tested(Store(), "DEMO-1", "release", wt, "pytest", None).startswith("REUSE")


def test_fail_removes_record_and_dirty_is_refused(wt: Path) -> None:
    flow.tested(Store(), "DEMO-1", "developer", wt, "pytest", True)
    flow.tested(Store(), "DEMO-1", "developer", wt, "pytest", False)
    assert Store().get("DEMO-1").green == []
    (wt / "app.py").write_text("x = 3\n", encoding="utf-8")
    with pytest.raises(FoxError):
        flow.tested(Store(), "DEMO-1", "developer", wt, "pytest", True)


def test_cli_uses_repo_test_command(wt: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    assert cli.main(["tested", "DEMO-1", "--lane", "developer", "--dir", str(wt), "--result", "pass"]) == 0
    assert cli.main(["tested", "DEMO-1", "--lane", "reviewer", "--dir", str(wt), "--check"]) == 0
    assert "REUSE" in capsys.readouterr().out
    assert Store().get("DEMO-1").green[0]["cmd"] == "pytest"
    assert cli.main(["tested", "DEMO-1", "--lane", "developer", "--dir", str(wt)]) == 1  # no --result, no --check
