from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@localhost",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@localhost",
}


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True,
                          env={**os.environ, **GIT_ENV})
    return proc.stdout.strip()


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolated FOX_HOME with one registered project 'demo' (a git repo with one test file)."""
    fox_home = tmp_path / "home"
    (fox_home / "plugins" / "fox").mkdir(parents=True)
    (fox_home / "fox.py").write_text("# stub", encoding="utf-8")
    (fox_home / "config.yaml").write_text("runner: dry\nmax_parallel: 8\n", encoding="utf-8")
    proj = tmp_path / "demo"
    proj.mkdir()
    git(proj, "init", "-q", "-b", "main")
    (proj / "app.py").write_text("x = 1\n", encoding="utf-8")
    (proj / "tests").mkdir()
    (proj / "tests" / "test_app.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    git(proj, "add", "-A")
    git(proj, "commit", "-qm", "init")
    (proj / ".fox").mkdir()
    (proj / ".fox" / "project.yaml").write_text(
        "about: demo\nrepos:\n  app:\n    path: .\n    target: main\n    test: pytest\n    ship: none\n"
        "deny:\n  - host-cli up\n", encoding="utf-8")
    (fox_home / "projects.yaml").write_text(f"demo:\n  path: {proj.as_posix()}\n  prefix: DEMO\n", encoding="utf-8")
    monkeypatch.setenv("FOX_HOME", str(fox_home))
    monkeypatch.setenv("FOX_NO_KICK", "1")
    monkeypatch.delenv("FOX_LANE", raising=False)
    for k, v in GIT_ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr("foxos.sched.claude_exe", lambda: "claude")
    return fox_home


@pytest.fixture()
def project_dir(home: Path) -> Path:
    return home.parent / "demo"
