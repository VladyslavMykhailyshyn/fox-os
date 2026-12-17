"""Questions with a default answer, and the autonomy level of a project.

A worker may give `fox ask` a reversible default, an undo line and a class. What Fox does with it
depends on the autonomy level (default 1 = a question always waits for the owner):

| level | `choice` with default | `scope` with default | hard class, no default, tripwire |
|---|---|---|---|
| 1 | waits (the default is a button on the board) | waits | waits |
| 2 | Fox answers with the default after `ask_default_minutes` | waits | waits |
| 3 | worker continues at once (`CONTINUE`) | as level 2 timeout | waits |

Hard classes never continue alone: money, secrets, destructive, security, legal, publish, gate
(a weaker check), access (only the owner can give it). A keyword tripwire raises the class of a
question that names such a thing, whatever the worker wrote. A false match only makes the question
wait, so the error is always on the safe side. An approval of access or a permission prompt is never
an answer to a question: only `fox answer` or the timer of a default closes one.

Every event goes to state/ask-log.jsonl; `fox ask-report` reads it."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from .config import Project, state_dir
from .store import Task, now, parse_time

SOFT = ("choice", "scope")
HARD = ("money", "secrets", "destructive", "security", "legal", "publish", "gate", "access")
CLASSES = SOFT + HARD
LOG = "ask-log.jsonl"
AUTO_STATES = ("defaulted", "continued", "corrected")  # states of an entry that Fox decided without the owner
PILOT_MIN_DECISIONS = 10  # the corrected share is judged from this many automatic decisions
PILOT_MAX_CORRECTED = 30  # percent

_I = re.I
TRIPWIRES: dict[str, re.Pattern[str]] = {
    "money": re.compile(r"\b(pay|paid|payments?|prices?|pricing|billing|invoice|charge[ds]?|refunds?|purchase|subscriptions?|budget|costs? money)\b"
                        r"|оплат|платі|платеж|ціну|ціна|гроші|грошей|коштує|вартіст|підписк", _I),
    "secrets": re.compile(r"password|passwd|secret|\btokens?\b|api[ _-]?keys?|credential|private key|\.env\b|парол|секрет|токен|ключ", _I),
    "destructive": re.compile(r"\b(delete[ds]?|deleting|drop|dropping|truncate|wipe|erase|purge|destroy)\b|force[- ]push|reset --hard|rm -rf|irreversib"
                              r"|remove (?:the |all )?(?:data|feature|table|column|records?|files?)|видал|знищ|стер[тт]|незворот", _I),
    "security": re.compile(r"security|\bauth(?:entication|orization|orisation)?\b|\bcors\b|csrf|\bxss\b|injection|encrypt|vulnerab|безпек|автентиф|авториз|шифр|вразлив", _I),
    "legal": re.compile(r"\blegal\b|licen[sc]e|gdpr|privacy|terms of (?:service|use)|copyright|compliance|юридич|ліцензі|приватн|авторськ|договір", _I),
    "publish": re.compile(r"publish|announce|newsletter|broadcast|\bdns\b|app store|play store|make (?:it )?public|go public|public release|опублік|розсил|публічн|анонс", _I),
    "gate": re.compile(r"\bskip(?:ping|s)?\b.{0,30}\b(?:tests?|reviews?|hooks?|checks?|lint|gates?|ci)\b|\bdisabl\w*\b.{0,30}\b(?:tests?|reviews?|hooks?|checks?|lint|gates?|ci)\b"
                       r"|--no-verify|weaken|loosen|relax\w*\b.{0,20}\b(?:tests?|checks?)\b|\bxfail\b|deselect|пропуст\w*.{0,30}(?:тест|рев.ю|перевір|хук)|послаб|вимкн\w*.{0,30}(?:тест|перевір|хук)", _I),
    "access": re.compile(r"\baccess\b|permission|\bgrant\b|admin rights?|allowlist|whitelist|\bsudo\b|доступ|дозвіл|права\b|прав доступу", _I),
}


def log_path():  # type: ignore[no-untyped-def]
    return state_dir() / LOG


def log_event(event: str, task: Task, entry: dict[str, Any], **extra: Any) -> None:
    line = {"at": now(), "event": event, "task": task.id, "project": task.project, "lane": entry.get("lane"),
            "q": entry.get("n"), "cls": entry.get("cls"), "mode": entry.get("mode"), **extra}
    try:
        with log_path().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass  # a log failure must not block a question


def read_log() -> list[dict[str, Any]]:
    path = log_path()
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(raw))
        except ValueError:
            continue
    return rows


# ---------------------------------------------------------------- class and level

def tripwire(*texts: str) -> str | None:
    """First hard class whose keywords appear in the question, default or undo text."""
    blob = "\n".join(t for t in texts if t)
    for cls in HARD:
        if TRIPWIRES[cls].search(blob):
            return cls
    return None


def _level(value: Any) -> int:
    try:
        return min(3, max(1, int(value)))
    except (TypeError, ValueError):
        return 1  # an unreadable level is the safe level


def autonomy_of(project: Project | None, cfg: dict[str, Any], task: Task) -> int:
    """Effective level. Sources: `autonomy:` in the project manifest and `project_autonomy:` in config.
    When both are set the lower one wins. Nothing set means 1. The task field can only lower it."""
    sources: list[int] = []
    if project is not None and project.autonomy is not None:
        sources.append(_level(project.autonomy))
    table = cfg.get("project_autonomy")
    if isinstance(table, dict) and project is not None and project.key in table:
        sources.append(_level(table[project.key]))
    level = min(sources) if sources else 1
    if task.autonomy is not None:
        level = min(level, _level(task.autonomy))
    return level


def auto_count(task: Task) -> int:
    return sum(1 for q in task.questions if q.get("state") in AUTO_STATES)


def decide(task: Task, lane: str, cls: str, level: int, cfg: dict[str, Any]) -> tuple[str, str]:
    """(mode, reason). mode: block | timeout | auto. reason says why a question blocks."""
    if cls in HARD:
        return "block", f"hard class {cls}"
    if lane == "release" and not task.pushed:
        return "block", "release lane before pushed"
    if lane == "release" and cls != "choice":
        return "block", "release lane allows only choice"
    if auto_count(task) >= int(cfg.get("ask_defaults_per_task", 3)):
        return "block", "limit of automatic decisions per task"
    if level <= 1:
        return "block", "autonomy 1"
    if level == 2:
        return ("timeout", "") if cls == "choice" else ("block", "scope waits at autonomy 2")
    return ("auto", "") if cls == "choice" else ("timeout", "")


# ---------------------------------------------------------------- entries

def open_entries(task: Task) -> list[dict[str, Any]]:
    """Questions with a default that still wait, oldest first."""
    return [q for q in task.questions if q.get("state") == "open"]


def due_text(at: str) -> str:
    when = parse_time(at)
    return when.strftime("%H:%M") if when else at


def entry_lines(entry: dict[str, Any]) -> str:
    """The extra line under the QUESTION note."""
    rule = {"timeout": f"applies at {due_text(str(entry.get('due')))} unless you answer",
            "block": "offered; nothing applies by itself"}.get(str(entry["mode"]), "")
    return f"  DEFAULT ({rule}): {entry['default']}. Undo: {entry['undo']}. Class: {entry['cls']}."


def find_entry(task: Task, n: int) -> dict[str, Any] | None:
    for q in task.questions:
        if int(q.get("n") or 0) == n:
            return q
    return None


# ---------------------------------------------------------------- report

def report(days: int = 14, project: str | None = None) -> list[str]:
    """Owner-facing summary (Ukrainian) of state/ask-log.jsonl: automatic decisions and the pilot thresholds."""
    cutoff = time.time() - days * 86400
    rows = []
    for r in read_log():
        when = parse_time(r.get("at"))
        if project not in (None, r.get("project")) or (when and when.timestamp() < cutoff):
            continue
        rows.append(r)
    asked = [r for r in rows if r.get("event") == "asked"]
    if not rows:
        return [f"Питань з дефолтом за {days} дн.: 0. Рівень автономії 1 скрізь або ще ніхто не питав з дефолтом."]
    timed = [r for r in rows if r.get("event") == "defaulted"]
    cont = [r for r in rows if r.get("event") == "continued"]
    fixed = [r for r in rows if r.get("event") == "corrected"]
    owner = [r for r in rows if r.get("event") == "answered"]
    auto = len(timed) + len(cont)
    hard = [r for r in timed + cont if r.get("cls") in HARD]
    blocked = sum(1 for r in asked if r.get("mode") == "block")
    share = 100 * len(fixed) / auto if auto else 0.0
    lines = [
        f"Питань з дефолтом за {days} дн.: {len(asked)}. Чекали на тебе: {blocked}.",
        f"Продовжено само: {auto} (після тайм-ауту {len(timed)}, на рівні 3 одразу {len(cont)}). Відповів ти: {len(owner)}.",
        "Прийнято за замовчуванням (кожне видно на дошці у списку «Прийнято за замовчуванням» з кнопкою «Виправити»).",
        f"Виправлено тобою: {len(fixed)} з {auto} ({share:.0f}%). Поріг пілота: не більше {PILOT_MAX_CORRECTED}% при {PILOT_MIN_DECISIONS} і більше рішень"
        + (" - вибірка ще мала." if auto < PILOT_MIN_DECISIONS else (" - у межах." if share <= PILOT_MAX_CORRECTED else " - ПЕРЕВИЩЕНО: повернути рівень 1.")),
    ]
    if hard:
        lines.append("УВАГА: жорсткий клас продовжився сам: " + ", ".join(sorted({f"{r['task']} Q{r['q']} ({r['cls']})" for r in hard}))
                     + ". Негайно рівень 1 (autonomy: 1) і виправити розтяжку.")
    else:
        lines.append("Жорстких класів, що продовжились самі: 0 (так і має бути).")
    return lines
