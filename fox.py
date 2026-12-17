"""Entry point: `python /path/to/fox-os/fox.py <command>`. Works from any folder and with any `python` on PATH.

If the current interpreter lacks the dependencies, fox runs itself again with `.venv` (see docs/START.md).
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def venv_python() -> Path | None:
    for rel in (".venv/Scripts/python.exe", ".venv/bin/python"):
        exe = ROOT / rel
        if exe.exists():
            return exe
    return None


def deps_ok() -> bool:
    return all(importlib.util.find_spec(mod) for mod in ("pydantic", "yaml"))


if not deps_ok():
    venv = venv_python()
    if venv is None or Path(sys.executable).resolve() == venv.resolve():
        sys.exit(f"fox: pydantic and pyyaml are missing. Run:\n"
                 f"  python -m venv {ROOT.as_posix()}/.venv\n"
                 f"  {ROOT.as_posix()}/.venv/Scripts/python -m pip install -r {ROOT.as_posix()}/requirements.txt")
    sys.path.insert(0, str(ROOT))
    from foxos.winproc import inherit_flags, stdio_kwargs

    child = subprocess.Popen([str(venv), str(ROOT / "fox.py"), *sys.argv[1:]], creationflags=inherit_flags(), **stdio_kwargs())
    while True:
        try:
            sys.exit(child.wait())
        except KeyboardInterrupt:
            continue  # Ctrl+C reaches the child too; wait for it to exit.

sys.path.insert(0, str(ROOT))

from foxos.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
