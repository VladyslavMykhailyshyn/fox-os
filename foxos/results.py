"""Done-when ids (D1..Dn), the result template per lane mode, the lint of `fox result`, and the marks per D.

Modes of `result_format` (config): off (no check), warn (default: save, print the problems, log them),
strict (refuse a result with problems). Old tasks without `[D1]` ids always get warnings only."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .config import FoxError, Project, state_dir
from .store import Task, now

FORMATS = ("off", "warn", "strict")
MAX_RESULT_CHARS = 6000
MIN_EVIDENCE = 10
STATUSES = ("pass", "fail", "not-verified")
COLUMNS = ("claim", "verify", "release")  # weight grows to the right

ITEM_RE = re.compile(r"^\s*[-*]\s+(?:\[(D\d+)\]\s*)?(.*\S)\s*$")
D_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?\**(D\d+)\**\s*[:\-]\s*\**(pass|fail|not-verified)\**\s*(?:[-:–—]\s*)?(.*)$", re.I)
KEY_RE = re.compile(r"^\s*(?:[-*#]+\s*)?\**([A-Za-z][A-Za-z ]{1,24}?)\**\s*:\**\s*(.*)$")
VERDICT_RE = re.compile(r"^\s*(?:[-*#]+\s*)?\**Verdict\**\s*:\**\s*(APPROVE|CHANGES|PASS|FAIL)\b", re.I | re.M)

# required keys per lane mode; "Done when" means one line per D id
KEYS: dict[str, tuple[str, ...]] = {
    "author": ("Summary", "Branch", "Verified", "Done when", "Decisions"),
    "author-doc": ("Summary", "Deliverables", "Verified", "Done when", "Decisions"),
    "cases": ("Cases", "Covers"),
    "tests": ("Summary", "Automated", "Manual", "Commands"),
    "review": ("Verdict", "Issues", "Commands", "Done when"),
    "verify": ("Verdict", "Done when", "Failed cases", "Screenshots"),
    "release": ("Live", "Commit", "Verified live", "Not verified", "Owner checks", "Rollback", "Done when"),
}
HINTS = {
    "Summary": "2-5 lines", "Branch": "branch name, or none", "Verified": "command -> outcome [verified]",
    "Decisions": "choices made without the owner, or none", "Deliverables": "paths that exist",
    "Cases": "TC-<task>-<n> lines", "Covers": "each D id and the TC ids that cover it",
    "Automated": "tests written", "Manual": "cases left manual, or none", "Commands": "commands run -> outcome",
    "Verdict": "APPROVE or CHANGES", "Issues": "must:/should:/nit: file:line - problem - fix, or none",
    "Failed cases": "TC id, Expected, Actual, or none", "Screenshots": "paths, or none",
    "Live": "what is live now, or none", "Commit": "sha and deploy id, or none",
    "Verified live": "check -> outcome", "Not verified": "what you did not check, or none",
    "Owner checks": "one line per check, or none", "Rollback": "how to roll back, or none",
}
ALL_KEYS = {k.lower() for ks in KEYS.values() for k in ks} | {"follow-ups", "follow ups"}


# ---------------------------------------------------------------- Done-when ids

def done_items(task: Task) -> list[tuple[str, str]]:
    """(id, text) of every Done-when item. An item without `[Dn]` gets the next free number at read time
    (old task files are not rewritten)."""
    raw: list[tuple[str | None, str]] = []
    for line in task.section("Done when").splitlines():
        m = ITEM_RE.match(line)
        if m:
            raw.append((m.group(1), m.group(2)))
    used = {int(i[1:]) for i, _ in raw if i}
    out: list[tuple[str, str]] = []
    nxt = 1
    for did, text in raw:
        if not did:
            while nxt in used:
                nxt += 1
            did = f"D{nxt}"
            used.add(nxt)
        out.append((did, text))
    return out


def legacy(task: Task) -> bool:
    """No item has an explicit id: an old task. The checks only warn for it, in every mode."""
    items = [ITEM_RE.match(ln) for ln in task.section("Done when").splitlines()]
    items = [m for m in items if m]
    return not any(m.group(1) for m in items)


def format_items(items: list[str]) -> str:
    """Done-when text for a new task: `- [D1] text` per item."""
    out = []
    for i, text in enumerate(items, 1):
        clean = re.sub(r"^\[D\d+\]\s*", "", text.strip())
        out.append(f"- [D{i}] {clean}")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- template

def result_mode(task: Task, lane: str, mode: str) -> str:
    """Key set name: `author` splits into code and document tasks."""
    if mode == "author" and not task.code:
        return "author-doc"
    return mode


def required_keys(task: Task, mode: str) -> tuple[str, ...]:
    from . import flow  # late: flow imports this module

    keys = KEYS[mode]
    if mode == "review" and flow.hidden_qa(task):
        keys = tuple(k for k in keys if k != "Done when")  # QA marks the D items in verify
    return keys


def template(task: Task, lane: str, mode: str) -> str:
    kmode = result_mode(task, lane, mode)
    lines: list[str] = []
    for key in required_keys(task, kmode):
        if key == "Done when":
            lines.append("Done when:")
            for did, _ in done_items(task):
                lines.append(f"{did}: pass|fail|not-verified - <evidence, at least {MIN_EVIDENCE} characters>")
        elif key == "Verdict":
            lines.append(f"Verdict: {'APPROVE|CHANGES' if mode == 'review' else 'PASS|FAIL'}")
        else:
            lines.append(f"{key}: <{HINTS.get(key, 'text')}>")
    return "\n".join(lines)


# ---------------------------------------------------------------- parse and lint

def parse_keys(text: str) -> dict[str, str]:
    """Known keys at line start -> text until the next known key."""
    out: dict[str, list[str]] = {}
    cur: str | None = None
    for line in text.splitlines():
        m = KEY_RE.match(line)
        name = m.group(1).strip().lower() if m else ""
        if m and name in ALL_KEYS and not D_LINE_RE.match(line):
            cur = name
            out.setdefault(cur, []).append(m.group(2))
        elif cur:
            out[cur].append(line)
    return {k: "\n".join(v).strip() for k, v in out.items()}


def parse_marks(text: str) -> dict[str, dict[str, str]]:
    """`D1: pass - evidence` lines -> {D1: {s, ev}}. The last line of an id wins."""
    marks: dict[str, dict[str, str]] = {}
    for line in text.splitlines():
        m = D_LINE_RE.match(line)
        if m:
            marks[m.group(1).upper()] = {"s": m.group(2).lower(), "ev": m.group(3).strip()}
    return marks


def lint(task: Task, lane: str, mode: str, text: str, proj: Project | None = None) -> list[str]:
    """Problems of a result text against the template of its lane mode. Empty list = fine."""
    kmode = result_mode(task, lane, mode)
    keys = parse_keys(text)
    issues: list[str] = []
    if len(text.strip()) > MAX_RESULT_CHARS:
        issues.append(f"result is {len(text.strip())} characters (limit {MAX_RESULT_CHARS}): put details in "
                      f".fox/out/{task.id}-{lane}/ and link them")
    for key in required_keys(task, kmode):
        k = key.lower()
        if k not in keys or not keys[k].strip():
            issues.append(f"missing key `{key}`")
    marks = parse_marks(text)
    if "Done when" in required_keys(task, kmode):
        for did, _ in done_items(task):
            if did not in marks:
                issues.append(f"missing line for {did}")
        for did, mark in marks.items():
            if len(mark["ev"]) < MIN_EVIDENCE:
                issues.append(f"{did}: evidence is shorter than {MIN_EVIDENCE} characters")
    if kmode in ("review", "verify"):
        m = VERDICT_RE.search(text)
        allowed = ("APPROVE", "CHANGES") if kmode == "review" else ("PASS", "FAIL")
        if m and m.group(1).upper() not in allowed:
            issues.append(f"`Verdict` must be {' or '.join(allowed)}")
    if kmode == "cases":
        if not re.search(r"\bTC-[\w-]+", keys.get("cases", "")):
            issues.append("`Cases` has no TC- id")
        covers = keys.get("covers", "")
        for did, _ in done_items(task):
            if not re.search(rf"\b{did}\b", covers):
                issues.append(f"`Covers` does not name {did}")
    if kmode == "author-doc" and proj is not None and "deliverables" in keys:
        for path in deliverable_paths(keys["deliverables"]):
            p = Path(path)
            if not (p if p.is_absolute() else proj.root / p).exists():
                issues.append(f"deliverable does not exist: {path}")
    return issues


def deliverable_paths(value: str) -> list[str]:
    out: list[str] = []
    for line in value.splitlines():
        line = line.strip()
        if not line or line.lower() == "none":
            continue
        ticks = re.findall(r"`([^`]+)`", line)
        cand = ticks or [re.sub(r"^[-*]\s*", "", line).split(" - ")[0].split()[0] if line.split() else ""]
        out += [c.strip() for c in cand if c.strip() and ("/" in c or "\\" in c or "." in c)]
    return out


def lint_message(task: Task, lane: str, mode: str, issues: list[str]) -> str:
    return (f"result of {task.id}/{lane} does not match the template: " + "; ".join(issues) +
            f". Template (also: fox result {task.id} --lane {lane} --template):\n{template(task, lane, mode)}")


def log_lint(task: Task, lane: str, mode: str, fmt: str, issues: list[str]) -> None:
    line = {"at": now(), "task": task.id, "project": task.project, "lane": lane, "mode": mode,
            "step": task.step, "round": task.round, "format": fmt, "issues": issues}
    try:
        with (state_dir() / "result-lint.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass  # a log failure must not block a result


def result_format(cfg: dict[str, Any]) -> str:
    raw = cfg.get("result_format", "warn")
    if raw is False:  # YAML reads a bare `off` as false
        return "off"
    value = str(raw).strip().lower()
    return value if value in FORMATS else "warn"


# ---------------------------------------------------------------- marks, score

def lane_result(task: Task, lane: str) -> str:
    """Text of the newest result block of this lane in this step and round."""
    header = f"### {task.step}/{lane} · round {task.round}"
    body = task.section("Result")
    best = ""
    for m in re.finditer(rf"^{re.escape(header)} \u00b7 [^\n]*\n\n(.*?)(?=^### |\Z)", body + "\n", re.M | re.S):
        best = m.group(1).strip()
    return best


def column_for(task: Task, lane: str, mode: str) -> str | None:
    from . import flow

    if mode == "release":
        return "release"
    if mode == "verify" or (mode == "review" and not flow.hidden_qa(task)):
        return "verify"
    if mode == "author":
        return "claim"
    return None


def record_marks(task: Task, lane: str, mode: str, text: str) -> None:
    """Store the D marks of a result in the column of its lane. Only ids of the task count."""
    col = column_for(task, lane, mode)
    if not col:
        return
    ids = {d for d, _ in done_items(task)}
    for did, mark in parse_marks(text).items():
        if did in ids:
            task.criteria.setdefault(did, {})[col] = {**mark, "round": str(task.round), "at": now()}


def reset_marks(task: Task) -> None:
    """New round: the code changed, so the old verify and release marks no longer hold."""
    for cols in task.criteria.values():
        cols.pop("verify", None)
        cols.pop("release", None)


def effective(cols: dict[str, dict[str, str]]) -> dict[str, str] | None:
    for col in reversed(COLUMNS):
        if col in cols:
            return {**cols[col], "col": col}
    return None


def score(task: Task) -> dict[str, Any]:
    """{passed, total, level, items}. level = the highest column that has a mark: release > verify > claim."""
    items = []
    passed = 0
    level = ""
    for did, text in done_items(task):
        cols = task.criteria.get(did, {})
        eff = effective(cols)
        ok = bool(eff and eff["s"] == "pass")
        passed += ok
        if eff and (not level or COLUMNS.index(eff["col"]) > COLUMNS.index(level)):
            level = eff["col"]
        items.append({"id": did, "text": text, "s": eff["s"] if eff else "", "col": eff["col"] if eff else "",
                      "ev": eff["ev"] if eff else ""})
    return {"passed": passed, "total": len(items), "level": level, "items": items}


def score_text(task: Task) -> str:
    s = score(task)
    return f"{s['passed']}/{s['total']}" if s["level"] else ""


# ---------------------------------------------------------------- gates (strict) for done and rework

def verdict_of(task: Task, lane: str) -> str:
    m = VERDICT_RE.search(lane_result(task, lane))
    return m.group(1).upper() if m else ""


def done_issues(task: Task, lane: str, mode: str) -> list[str]:
    issues: list[str] = []
    verdict = verdict_of(task, lane)
    if verdict in ("CHANGES", "FAIL"):
        issues.append(f"your result says Verdict: {verdict}. Use `fox rework {task.id} --lane {lane}`, not `fox done`")
    marks = parse_marks(lane_result(task, lane))
    if mode == "verify":
        bad = sorted(d for d, m in marks.items() if m["s"] == "fail")
        if bad:
            issues.append(f"{', '.join(bad)} is fail. Use `fox rework {task.id} --lane {lane}`")
    if mode == "release":
        text = lane_result(task, lane)
        for d, m in marks.items():
            if m["s"] == "fail":
                issues.append(f"{d} is fail. Use `fox rework {task.id} --lane {lane}`")
            elif m["s"] == "not-verified" and "owner check:" not in (m["ev"] + " " + text).lower():
                issues.append(f"{d} is not-verified without an `Owner check:` line")
    return issues


def rework_issues(task: Task, lane: str) -> list[str]:
    verdict = verdict_of(task, lane)
    if verdict in ("APPROVE", "PASS"):
        return [f"your result says Verdict: {verdict}. Use `fox done {task.id} --lane {lane}`, not `fox rework`"]
    return []


def require_template(fmt: str, task: Task, lane: str, mode: str, issues: list[str]) -> list[str]:
    """Apply the format switch to issues. Returns the warnings; raises in strict mode for a task with D ids."""
    if not issues or fmt == "off":
        return []
    if fmt == "strict" and not legacy(task):
        raise FoxError(lint_message(task, lane, mode, issues))
    return issues

