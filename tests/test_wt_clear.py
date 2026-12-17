"""Stale worktree folders: empty ones are removed, folders with files are kept, a busy folder retries."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from test_flow import CODE_TASK, add
from foxos import flow, gitops, sched
from foxos.config import FoxError
from foxos.store import Store


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gitops, "RETRY_DELAYS", (0.0,))
    monkeypatch.setattr(sched, "WT_BUSY_GAP", 0)


def repo_of(project_dir: Path):  # type: ignore[no-untyped-def]
    return Store().project("demo").repo("app")


def wt(project_dir: Path, name: str) -> Path:
    path = project_dir / ".fox" / "wt" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def test_empty_tree_with_subfolder_is_removed(home: Path, project_dir: Path) -> None:
    path = wt(project_dir, "DEMO-1-verify")
    (path / "poc" / "deep").mkdir(parents=True)
    gitops.clear_path(repo_of(project_dir), path)
    assert not path.exists()


def test_read_only_empty_folder_is_removed(home: Path, project_dir: Path) -> None:
    path = wt(project_dir, "DEMO-1-verify")
    (path / "poc").mkdir(parents=True)
    os.chmod(path / "poc", stat.S_IREAD)
    gitops.clear_path(repo_of(project_dir), path)
    assert not path.exists()


def test_folder_with_files_is_kept(home: Path, project_dir: Path) -> None:
    path = wt(project_dir, "DEMO-1-verify")
    (path / "poc").mkdir(parents=True)
    keep = path / "poc" / "notes.txt"
    keep.write_text("x", encoding="utf-8")
    with pytest.raises(gitops.WorktreeBusy):
        gitops.clear_path(repo_of(project_dir), path)
    assert keep.read_text(encoding="utf-8") == "x"


def test_folder_outside_wt_is_not_removed(home: Path, project_dir: Path) -> None:
    other = project_dir / ".fox" / "other"
    other.mkdir(parents=True)
    with pytest.raises(FoxError):
        gitops.clear_path(repo_of(project_dir), other)
    assert other.exists()
    assert not gitops.remove_empty_tree(other / "missing")


def test_symlink_is_not_followed(home: Path, project_dir: Path, tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (target / "f.txt").write_text("keep", encoding="utf-8")
    path = wt(project_dir, "DEMO-1-verify")
    path.mkdir()
    try:
        os.symlink(target, path / "link", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not allowed here")
    with pytest.raises(gitops.WorktreeBusy):
        gitops.clear_path(repo_of(project_dir), path)
    assert (target / "f.txt").exists()


def test_busy_folder_retries_then_asks_owner_once(home: Path, project_dir: Path) -> None:
    add(CODE_TASK)
    (wt(project_dir, "DEMO-1-qa") / "poc").mkdir(parents=True)
    (wt(project_dir, "DEMO-1-qa") / "poc" / "f.txt").write_text("x", encoding="utf-8")
    for n in (1, 2):
        sched.tick()
        t = Store().get("DEMO-1")
        assert t.status == "todo" and t.wt_fails == n and t.attempts == 0
    sched.tick()
    t = Store().get("DEMO-1")
    assert t.status == "check" and t.check == "question" and t.wt_fails == 3
    notes = t.section("Notes")
    assert "QUESTION from fox (system problem" in notes and "Remove-Item" in notes and "DEMO-1-qa" in notes
    (project_dir / ".fox" / "wt" / "DEMO-1-qa" / "poc" / "f.txt").unlink()
    flow.answer(Store(), "DEMO-1", "removed")
    sched.tick()
    t = Store().get("DEMO-1")
    assert t.wt_fails == 0 and t.lanes.get("qa") == "doing"


def test_busy_folder_cleared_by_itself_starts_lane(home: Path, project_dir: Path) -> None:
    add(CODE_TASK)
    (wt(project_dir, "DEMO-1-qa") / "poc").mkdir(parents=True)
    sched.tick()
    t = Store().get("DEMO-1")
    assert t.wt_fails == 0 and t.lanes.get("qa") == "doing"
