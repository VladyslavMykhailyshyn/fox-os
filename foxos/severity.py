"""Severity of review findings: `must:`, `should:`, `nit:` lines in a rework text.

Only `must` opens a review round. `should` and `nit` never block: `should` items are read back from the
Result section as follow-ups (board count and one `fix_of` task); `nit` stays in the Result.

`rework_format` (config): off (no check), warn (default: accept, print, log to state/result-lint.jsonl),
strict (refuse a rework with no `must:` item that has evidence). A `--rebase` rework and old tasks
without D ids are exempt from the refusal. Every rework is also logged to state/rework-log.jsonl;
`fox round-report` reads it (counted round 3 is the trigger for the arbiter decision)."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from .config import state_dir
from .store import Task, now, parse_time

FORMATS = ("off", "warn", "strict")
TRIGGER_TASKS = 2  # arbiter trigger: this many tasks at counted round 3 ...
TRIGGER_DAYS = 14  # ... within this many days
STRICT_SHARE = 90  # percent of reworks with a proven `must:` before `strict` is advised
WATCH_ROUND = 3  # counted round that the report watches

FINDING_RE = re.compile(r"^\s*(?:[-*]\s*)?\**(must|should|nit)\**\s*:\**\s*(.*\S)?\s*$", re.I)
EVIDENCE_RE = re.compile(r"`[^`\n]+`|[\w./\\-]+\.\w+:\d+|\bTC-[\w-]+|\bExpected\b", re.I)
LOG = "rework-log.jsonl"


def rework_format(cfg: dict[str, Any]) -> str:
    raw = cfg.get("rework_format", "warn")
    if raw is False:  # YAML reads a bare `off` as false
        return "off"
    value = str(raw).strip().lower()
    return value if value in FORMATS else "warn"


def parse(text: str) -> list[dict[str, str]]:
    """[{sev, text}] per finding. Indented lines after a finding belong to it (evidence lines)."""
    out: list[dict[str, str]] = []
    for line in text.splitlines():
        m = FINDING_RE.match(line)
        if m:
            out.append({"sev": m.group(1).lower(), "text": (m.group(2) or "").strip()})
        elif out and line[:1] in (" ", "\t") and line.strip():
            out[-1]["text"] += "\n" + line.strip()
    return out


def lint(text: str) -> list[str]:
    """Problems of a rework text: no `must:` item, or a `must:` item without evidence. Empty = fine."""
    musts = [f for f in parse(text) if f["sev"] == "must"]
    if not musts:
        return ["No must issue with evidence. Put should/nit in your result and run fox done"]
    return [f"must issue {i} has no evidence (code in backticks, file:line, a TC- id or Expected)"
            for i, f in enumerate(musts, 1) if not EVIDENCE_RE.search(f["text"])]


def counts(text: str) -> dict[str, int]:
    found = parse(text)
    return {s: sum(1 for f in found if f["sev"] == s) for s in ("must", "should", "nit")}


def should_items(task: Task) -> list[str]:
    """Texts of every `should:` line in the Result section, once each, oldest first."""
    seen: set[str] = set()
    out: list[str] = []
    for f in parse(task.section("Result")):
        key = re.sub(r"\s+", " ", f["text"]).strip().lower()
        if f["sev"] == "should" and f["text"] and key not in seen:
            seen.add(key)
            out.append(f["text"])
    return out


def log_rework(task: Task, lane: str, text: str, counted: int, free: bool, issues: list[str]) -> None:
    line = {"at": now(), "task": task.id, "project": task.project, "lane": lane, "round": task.round,
            "counted": counted, "free": free, **counts(text), "ok": not issues}
    try:
        with (state_dir() / LOG).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass  # a log failure must not block a rework


def read_log() -> list[dict[str, Any]]:
    path = state_dir() / LOG
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(raw))
        except ValueError:
            continue
    return rows


def report(days: int = TRIGGER_DAYS, project: str | None = None) -> list[str]:
    """Owner-facing summary (Ukrainian) of state/rework-log.jsonl: the arbiter trigger and the strict threshold."""
    cutoff = time.time() - days * 86400
    rows = []
    for r in read_log():
        when = parse_time(r.get("at"))
        if project not in (None, r.get("project")) or (when and when.timestamp() < cutoff):
            continue
        rows.append(r)
    if not rows:
        return [f"Повернень за {days} дн.: 0. Тригер арбітра не спрацював."]
    paid = [r for r in rows if not r.get("free")]
    hit = sorted({str(r["task"]) for r in rows if not r.get("free") and int(r.get("counted") or 0) >= WATCH_ROUND})
    checked = paid  # rebase bounces are exempt from the format
    good = sum(1 for r in checked if r.get("ok"))
    share = 100 * good / len(checked) if checked else 0.0
    shoulds = sum(int(r.get("should") or 0) for r in rows)
    nits = sum(int(r.get("nit") or 0) for r in rows)
    lines = [
        f"Повернень за {days} дн.: {len(rows)} (з них rebase, не зараховано: {len(rows) - len(paid)}).",
        f"З доведеним `must:` (з доказом): {good} з {len(checked)} ({share:.0f}%). "
        f"Поріг для `rework_format: strict`: не менше {STRICT_SHARE}%"
        + (" - досягнуто." if checked and share >= STRICT_SHARE else " - ще ні."),
        f"Зауважень у повтореннях: should {shoulds}, nit {nits} (не блокують).",
        f"Задач, що дійшли до зарахованого раунду {WATCH_ROUND}: {len(hit)}"
        + (f" ({', '.join(hit)})" if hit else "") + f". Поріг тригера арбітра: {TRIGGER_TASKS} за {TRIGGER_DAYS} дн.",
    ]
    if len(hit) >= TRIGGER_TASKS:
        lines.append("Тригер арбітра СПРАЦЮВАВ: рішення будувати арбітра (design, розділ 2.4) за власником.")
    else:
        lines.append("Тригер арбітра не спрацював: арбітра не будувати.")
    return lines
