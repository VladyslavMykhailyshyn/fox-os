from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from conftest import ROOT

TASKS = """- title: Write the README
  role: writer
  goal: Explain how to run the app locally.
  done_when: [README draft in .fox/out]
"""


def fox(home: Path, *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "FOX_HOME": str(home), "FOX_NO_KICK": "1"}
    return subprocess.run([sys.executable, str(ROOT / "fox.py"), *args], input=stdin, capture_output=True,
                          text=True, encoding="utf-8", env=env, timeout=60)


def test_cli_roundtrip(home: Path) -> None:
    r = fox(home, "add", "demo", stdin=TASKS)
    assert r.returncode == 0 and "added DEMO-1 [writer]" in r.stdout
    r = fox(home, "tick")
    assert "DEMO-1 writer (author): started" in r.stdout
    assert fox(home, "done", "DEMO-1", "--lane", "writer").returncode == 1  # no result yet
    r = fox(home, "result", "DEMO-1", "--lane", "writer", stdin="Draft is in .fox/out/DEMO-1-readme.md. [verified]\nУкраїнський текст теж працює.")
    assert r.returncode == 0, r.stderr
    r = fox(home, "done", "DEMO-1", "--lane", "writer")
    assert "check/result" in r.stdout
    r = fox(home, "show", "DEMO-1")
    assert "Український текст" in r.stdout
    assert fox(home, "ok", "DEMO-1").stdout.strip() == "DEMO-1 done"
    assert fox(home, "show", "NOPE-1").returncode == 1
    launches = (home / "state" / "launches.jsonl").read_text(encoding="utf-8").splitlines()
    cmd = json.loads(launches[0])["cmd"]
    assert "--bg" in cmd and "fox:writer" in cmd and "--session-id" in cmd
    settings = json.loads(cmd[cmd.index("--settings") + 1])
    assert settings["worktree"] == {"bgIsolation": "none"} and settings["env"]["FOX_LANE"] == "writer"


def test_board_api(home: Path) -> None:
    from foxos import board, flow
    from foxos.store import Store

    flow.add_tasks(Store(), "demo", flow.parse_new_tasks([{"title": "Q task", "role": "developer",
        "goal": "Something to do here.", "done_when": ["x"], "qa": False}]))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        state = json.loads(urllib.request.urlopen(base + "/api/state").read())
        assert state["tasks"][0]["id"] == "DEMO-1"
        assert b"Fox Board" in urllib.request.urlopen(base + "/").read()
        body = json.dumps({"action": "note", "id": "DEMO-1", "text": "hi"}).encode()
        req = urllib.request.Request(base + "/api/action", data=body, method="POST")
        try:
            urllib.request.urlopen(req)
            raise AssertionError("POST without X-Fox header must fail")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        req = urllib.request.Request(base + "/api/action", data=body, method="POST",
                                     headers={"X-Fox": "1", "Origin": "http://evil.example"})
        try:
            urllib.request.urlopen(req)
            raise AssertionError("cross-origin POST must fail")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        req = urllib.request.Request(base + "/api/action", data=body, method="POST", headers={"X-Fox": "1"})
        assert json.loads(urllib.request.urlopen(req).read())["ok"] is True
        assert "owner: hi" in Store().get("DEMO-1").section("Notes")
    finally:
        httpd.shutdown()


def test_board_static_routes(home: Path) -> None:
    from foxos import board

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        font = urllib.request.urlopen(base + "/fonts/jbmono-cyr.woff2")
        assert font.headers["Content-Type"] == "font/woff2" and font.read(4) == b"wOF2"
        assert b"<!DOCTYPE html>" in urllib.request.urlopen(base + "/?demo").read()
        for bad in ("/fonts/../board.py", "/fonts/%2e%2e/board.py", "/fonts/missing.woff2", "/board.py"):
            try:
                urllib.request.urlopen(base + bad)
                raise AssertionError(f"{bad} must be 404")
            except urllib.error.HTTPError as exc:
                assert exc.code == 404
    finally:
        httpd.shutdown()


def test_board_tail_cuts_at_entry() -> None:
    from foxos.board import tail

    notes = "brief\n" + "".join(f"- 2026-12-10T10:00:{i:02d} fox: entry {i}\n" for i in range(50))
    out = tail(notes, 200, "\n- ")
    assert out.startswith("- 2026-12-10T10:00:") and out.endswith("entry 49\n") and len(out) <= 200
    assert tail("short", 200, "\n- ") == "short"


def test_board_wait_reasons(home: Path) -> None:
    from foxos import board, flow, sched
    from foxos.store import Store

    base = {"role": "writer", "goal": "Write the page text here.", "done_when": ["x"], "qa": False}
    flow.add_tasks(Store(), "demo", flow.parse_new_tasks([{**base, "title": "First", "ref": "a"},
                                                          {**base, "title": "Second", "after": ["a"]}]))
    waits = sched.wait_reasons(Store(), sched.load_config())
    assert waits == {"DEMO-1": {"why": "next", "who": ""}, "DEMO-2": {"why": "after", "who": "DEMO-1"}}
    sched.set_paused(True)
    assert sched.wait_reasons(Store(), sched.load_config())["DEMO-1"]["why"] == "paused"
    state = board.snapshot(None)
    assert state["tasks"][0]["wait"] == {"why": "paused", "who": ""}


def test_board_toast_ignores_finished_results(home: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    from foxos import board, sched

    def task(tid: str, check: str) -> SimpleNamespace:
        return SimpleNamespace(id=tid, status="check", check=check)

    toasts: list[str] = []
    monkeypatch.setattr(board, "toast", lambda title, text: toasts.append(text))
    monkeypatch.setattr(sched, "held_for_owner", lambda t: False)
    tasks = [task("DEMO-1", "result")]
    monkeypatch.setattr(board.Store, "tasks", lambda self: tasks)
    monkeypatch.setattr(board.Store, "plans", lambda self: [])
    board.STATE.seen_checks = None
    board.watch_checks()
    tasks.extend([task("DEMO-2", "result"), task("DEMO-3", "question")])
    board.watch_checks()
    assert len(toasts) == 1 and "DEMO-3" in toasts[0] and "DEMO-2" not in toasts[0]
