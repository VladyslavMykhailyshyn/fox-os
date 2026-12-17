"""Child processes without console windows on Windows. Stdlib only: fox.py and the guard hook import it too.

A console program (git, claude, python, powershell) that starts from a process without a visible console
gets a new console window, which flashes open and closed. CREATE_NO_WINDOW gives the child a hidden console
instead; its own children inherit that hidden console. Pipes and capture_output work as before.
On other platforms every helper returns no flags.
"""

from __future__ import annotations

import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200


def is_windows() -> bool:
    return sys.platform == "win32"


def no_window_flags() -> int:
    """creationflags for a non-interactive child: hidden console on Windows, 0 elsewhere."""
    return getattr(subprocess, "CREATE_NO_WINDOW", CREATE_NO_WINDOW) if is_windows() else 0


def background_flags() -> int:
    """creationflags for a fire-and-forget child (kick tick): hidden console, own Ctrl+C group."""
    if not is_windows():
        return 0
    return no_window_flags() | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", CREATE_NEW_PROCESS_GROUP)


def has_console() -> bool:
    """True when this process has a console (visible or hidden). Always True off Windows."""
    if not is_windows():
        return True
    try:
        import ctypes

        return bool(ctypes.windll.kernel32.GetConsoleWindow())  # type: ignore[attr-defined]
    except Exception:
        return True


def inherit_flags() -> int:
    """creationflags for a child that may be interactive: share our console, or hide a new one if we have none."""
    return 0 if has_console() else no_window_flags()


def stdio_kwargs() -> dict[str, object]:
    """Pass our own stdin, stdout and stderr to a child explicitly.

    Without this, a child created with CREATE_NO_WINDOW by a parent that has no console (a background
    Claude session) gets the new hidden console as its standard streams, not the parent's pipes:
    its output is lost and its stdin (a heredoc) is empty. That made every `fox` command of a worker
    exit 1 with no text (2026-12-11)."""
    out: dict[str, object] = {}
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        try:
            if stream is not None and stream.fileno() >= 0:
                out[name] = stream
        except (OSError, ValueError, AttributeError):
            pass
    return out
