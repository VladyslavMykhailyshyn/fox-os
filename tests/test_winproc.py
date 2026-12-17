"""Child processes start without console windows on Windows; no flags elsewhere."""

from __future__ import annotations

import subprocess
import sys

import pytest

from pathlib import Path

from foxos import cli, gitops, sched, winproc


def test_flags_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(winproc.sys, "platform", "win32")
    assert winproc.no_window_flags() & winproc.CREATE_NO_WINDOW
    assert winproc.background_flags() & winproc.CREATE_NO_WINDOW
    assert winproc.background_flags() & winproc.CREATE_NEW_PROCESS_GROUP
    assert not winproc.background_flags() & 0x00000008  # no DETACHED_PROCESS: grandchildren share the hidden console
    monkeypatch.setattr(winproc, "has_console", lambda: False)
    assert winproc.inherit_flags() & winproc.CREATE_NO_WINDOW
    monkeypatch.setattr(winproc, "has_console", lambda: True)
    assert winproc.inherit_flags() == 0


def test_no_flags_elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(winproc.sys, "platform", "linux")
    assert winproc.no_window_flags() == 0
    assert winproc.background_flags() == 0
    assert winproc.inherit_flags() == 0


def test_call_sites_pass_flags(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(winproc.sys, "platform", "win32")
    seen: list[int] = []

    def fake_run(cmd, **kw):  # type: ignore[no-untyped-def]
        seen.append(kw.get("creationflags", 0))
        return subprocess.CompletedProcess(cmd, 0, "[]", "")

    monkeypatch.setattr(gitops.subprocess, "run", fake_run)
    gitops.git(tmp_path, "status", check=False)
    monkeypatch.setattr(sched, "claude_exe", lambda: "claude")
    sched.run_bg(["claude", "--bg"], tmp_path)
    sched.active_sessions()
    assert seen and all(f & winproc.CREATE_NO_WINDOW for f in seen)

    popen: list[int] = []
    monkeypatch.delenv("FOX_NO_KICK", raising=False)
    monkeypatch.setattr(cli.subprocess, "Popen", lambda cmd, **kw: popen.append(kw.get("creationflags", 0)))
    cli.kick()
    assert popen and popen[0] & winproc.CREATE_NO_WINDOW


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_capture_still_works_on_windows() -> None:
    proc = subprocess.run([sys.executable, "-c", "print('ok')"], capture_output=True, text=True,
                          creationflags=winproc.no_window_flags())
    assert proc.stdout.strip() == "ok"


def test_stdio_kwargs_passes_open_streams() -> None:
    kw = winproc.stdio_kwargs()
    assert set(kw) <= {"stdin", "stdout", "stderr"}


def test_stdio_kwargs_skips_missing_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", None)
    assert "stdin" not in winproc.stdio_kwargs()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_fox_reexec_keeps_stdin_and_stdout_without_console(home, project_dir) -> None:  # type: ignore[no-untyped-def]
    """A worker session has no console. fox.py re-runs itself in .venv: stdin (heredoc) and output must survive.
    `-S` hides site-packages, so the re-run path is taken."""
    fox = Path(__file__).resolve().parents[1] / "fox.py"
    if not (fox.parent / ".venv" / "Scripts" / "python.exe").exists():
        pytest.skip("no .venv")
    yaml_in = b"- {title: Probe task, role: writer, goal: Write a probe note for the test, done_when: [ok]}\n"
    proc = subprocess.run([sys.executable, "-S", str(fox), "add", "demo"], input=yaml_in, capture_output=True,
                          creationflags=0x00000008, timeout=60, env={**__import__("os").environ})
    assert proc.returncode == 0, proc.stderr
    assert b"added DEMO-1" in proc.stdout
