"""Fox Board: local web page with all tasks, agents and what waits for the owner.

Runs the scheduler loop in a background thread, so one process keeps the system moving.
Binds to 127.0.0.1 only. Write actions need the X-Fox header and a same-origin request.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import flow, results, sched, severity, watchdog
from .config import FoxError, load_config
from .notify import toast
from .store import Store

PAGE = Path(__file__).with_name("board.html")
FONTS = Path(__file__).with_name("static") / "fonts"
FONT_RE = re.compile(r"^/fonts/([a-z0-9-]+\.woff2)$")
STATIC_RE = re.compile(r"^/static/([a-z0-9-]+\.(js|css))$")
STATIC_TYPES = {"js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8"}
MAX_BODY = 20_000


def tail(text: str, limit: int, boundary: str) -> str:
    """The last `limit` characters, cut at the start of an entry, so no entry shows half."""
    if len(text) <= limit:
        return text
    cut = text[-limit:]
    i = cut.find(boundary)
    return cut[i + 1:] if i >= 0 else cut


def live_session(store: Store, t: Any, lane: str, live: dict[str, dict[str, Any]] | None,
                 reg: dict[str, dict[str, Any]]) -> str | None:
    """`claude agents` id of the session that runs this lane, or None."""
    if not live:
        return None
    sid = t.sessions.get(lane, "")
    found = sched.live_id(sid, reg.get(sid) or {}, live) if sid else None
    if found:
        return found
    try:
        root = store.project(t.project).root
    except FoxError:
        return None
    return sched.find_live(t, lane, root, live, reg, since=t.started.get(lane))


def snapshot(live: dict[str, dict[str, Any]] | None) -> dict[str, Any]:
    store = Store()
    tasks = store.tasks()
    plans = store.plans()
    cfg = load_config()
    waits = sched.wait_reasons(store, cfg)
    reg = sched.load_registry()
    stuck = watchdog.stuck_now(store, cfg)
    watch = watchdog.load_watch()
    out_tasks = []
    for t in tasks:
        lanes = []
        for lane, state in t.lanes.items():
            sid = t.sessions.get(lane, "")
            lsid = live_session(store, t, lane, live, reg) if state == "doing" else None
            info = (live or {}).get(lsid or "", {})
            w = watch.get(f"{t.id}:{lane}") or {}
            blocked_min = watchdog.minutes_since(w.get("since"), dt.datetime.now()) if sched.live_state(info) == "blocked" and w.get("state") == "blocked" else 0
            quiet = sched.quiet_minutes(t, lane, info, reg) if state == "doing" and info else None
            flag = int(cfg.get("quiet_flag_minutes", 10))
            idle_min = quiet if quiet is not None and flag > 0 and quiet >= flag else 0  # listed working, status idle, no progress
            lanes.append({
                "lane": lane, "state": state, "mode": flow.lane_mode(t, lane),
                "session": (lsid or str((reg.get(sid) or {}).get("bg") or sid))[:8] if sid else "",
                "since": t.started.get(lane, ""), "blocked_min": blocked_min, "idle_min": idle_min,
                "live": info.get("state") or info.get("status") or ("?" if state == "doing" and live is None else ("gone" if state == "doing" else "")),
            })
        out_tasks.append({
            "id": t.id, "title": t.title, "project": t.project, "role": t.role, "step": t.step,
            "status": t.status, "check": t.check, "round": t.round, "repo": t.repo, "area": t.area,
            "after": t.after, "plan": t.plan, "fix_of": t.fix_of, "resolution": t.resolution,
            "updated": t.updated, "lanes": lanes, "wait": waits.get(t.id), "stuck": stuck.get(t.id, []),
            "asked": watchdog.question_since(t) if t.check == "question" else None,
            "needs": t.needs, "needs_open": t.needs_open, "created": t.created,
            "goal": t.section("Goal"), "done_when": t.section("Done when"), "score": results.score(t),
            "should": severity.should_items(t), "questions": t.questions,
            "notes": tail(t.section("Notes"), 6000, "\n- "), "result": tail(t.section("Result"), 8000, "\n### "),
        })
    return {
        "paused": sched.paused(),
        "projects": [{"key": p.key, "about": p.about} for p in store.projects.values()],
        "plans": [{"id": p.id, "title": p.title, "project": p.project, "status": p.status,
                   "tasks": p.tasks, "body": p.body} for p in plans],
        "tasks": out_tasks,
        "max_parallel": cfg["max_parallel"],
        "time": time.strftime("%H:%M:%S"),
    }


class State:
    def __init__(self) -> None:
        self.live: dict[str, dict[str, Any]] | None = None
        self.last_tick: list[str] = []
        self.seen_checks: set[str] | None = None
        self.seen_stuck: set[str] = set()


STATE = State()


def split_q(target: str) -> tuple[str, int | None]:
    """`DEMO-1#2` -> (`DEMO-1`, 2): a task and one of its questions with a default."""
    tid, _, n = target.partition("#")
    return tid, (int(n) if n.isdigit() else None)


def act(action: str, target: str, text: str) -> str:
    store = Store()
    if action == "ok":
        return flow.ok(store, target)
    if action == "ready":
        return f"{flow.ready(store, target, text).id}: needs done"
    if action == "answer":
        tid, q = split_q(target)
        return f"{flow.answer(store, tid, text, q).id}: answer saved"
    if action == "correct":
        tid, q = split_q(target)
        if q is None:
            raise FoxError("say which decision: DEMO-1#2")
        res = flow.correct(store, tid, q, text)
        if res.stop:
            sched.stop_sessions(res.stop)
        return f"{res.task.id}: correction saved" + (f", task {res.fix.id} created" if res.fix else "")
    if action == "followup":
        return f"{flow.add_followup(store, target).id}: follow-up task created from the should items"
    if action == "note":
        return f"{flow.note(store, target, text).id}: note saved"
    if action == "pause":
        sched.set_paused(True, "board")
        return "paused"
    if action == "resume":
        sched.set_paused(False)
        return "resumed"
    raise FoxError(f"unknown action {action}")


class Handler(BaseHTTPRequestHandler):
    server_version = "FoxBoard/0.1"

    def log_message(self, fmt: str, *args: Any) -> None:  # quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        font = FONT_RE.match(path)
        static = STATIC_RE.match(path)
        if path == "/":
            self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif font and (FONTS / font.group(1)).is_file():
            self._send(200, (FONTS / font.group(1)).read_bytes(), "font/woff2", "max-age=86400")
        elif static and (FONTS.parent / static.group(1)).is_file():
            self._send(200, (FONTS.parent / static.group(1)).read_bytes(), STATIC_TYPES[static.group(2)])
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon", "max-age=86400")
        elif path == "/api/state":
            try:
                data = snapshot(STATE.live)
                data["last_tick"] = STATE.last_tick
                self._send(200, json.dumps(data, ensure_ascii=False).encode(), "application/json")
            except Exception as exc:
                self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:  # noqa: N802
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if self.path != "/api/action" or self.headers.get("X-Fox") != "1" or (origin and origin != f"http://{host}"):
            self._send(403, b'{"error":"forbidden"}', "application/json")
            return
        length = int(self.headers.get("Content-Length", "0"))
        if length > MAX_BODY:
            self._send(413, b'{"error":"too large"}', "application/json")
            return
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            action = str(body.get("action", ""))
            target = str(body.get("id", ""))[:40]
            text = str(body.get("text", ""))[:5000]
            msg = act(action, target, text)
            self._send(200, json.dumps({"ok": True, "message": msg}, ensure_ascii=False).encode(), "application/json")
        except FoxError as exc:
            self._send(400, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode(), "application/json")
        except Exception:
            self._send(500, b'{"ok":false,"error":"internal error, see the fox web console"}', "application/json")


def watch_checks() -> None:
    """Toast when something new waits for the owner."""
    try:
        store = Store()
        current = {f"{t.id}:{t.check}" for t in store.tasks() if t.status == "check" and t.check == "question"}
        current |= {p.id for p in store.plans() if p.status == "check"}
        current |= {f"{t.id}:needs" for t in store.tasks() if t.status != "done" and sched.held_for_owner(t)}
    except Exception:
        return
    if STATE.seen_checks is not None:
        new = sorted(current - STATE.seen_checks)
        if new and load_config().get("notify", True):
            toast("Fox: чекає тебе", ", ".join(x.split(":")[0] for x in new) + " · http://127.0.0.1:4777")
    STATE.seen_checks = current


def watch_stuck() -> None:
    """Toast once for each new stuck finding (a lane or an owner question without progress)."""
    try:
        store = Store()
        found = watchdog.stuck_now(store, load_config())
    except Exception:
        return
    current = {f"{tid}:{f['kind']}:{f['lane']}" for tid, items in found.items() for f in items if f["kind"] != "long"}
    new = sorted(current - STATE.seen_stuck)
    STATE.seen_stuck = current
    if new and load_config().get("notify", True):
        toast("Fox: задача без прогресу", ", ".join(sorted({x.split(":")[0] for x in new})) + " · http://127.0.0.1:4777")


def loop(tick_seconds: int, do_tick: bool) -> None:
    while True:
        try:
            STATE.live = sched.active_sessions()
            if do_tick:
                STATE.last_tick = [f"{time.strftime('%H:%M:%S')} {m}" for m in sched.tick(live=STATE.live)][-20:]
            watch_checks()
            watch_stuck()
        except Exception as exc:
            STATE.last_tick = [f"{time.strftime('%H:%M:%S')} tick error: {exc}"]
        time.sleep(tick_seconds)


def serve(port: int | None = None, do_tick: bool = True) -> None:
    cfg = load_config()
    port = port or int(cfg["board_port"])
    threading.Thread(target=loop, args=(int(cfg["tick_seconds"]), do_tick), daemon=True).start()
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Fox Board: http://127.0.0.1:{port}  (scheduler {'on' if do_tick else 'off'}, Ctrl+C to stop)")
    httpd.serve_forever()
