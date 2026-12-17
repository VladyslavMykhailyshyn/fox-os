"""Task and plan files: parse, validate, write, lock, find."""

from __future__ import annotations

import datetime as dt
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Literal

import yaml
from pydantic import BaseModel, Field, field_validator

from .config import FoxError, Project, load_projects, state_dir

ROLES = ("designer", "developer", "qa", "seo", "devops", "researcher", "writer", "thinker")
NONCODE_ROLES = ("researcher", "writer")
OPTIONAL_REPO_ROLES = ("thinker",)  # code task only when the task names a repo; else a document task
STATUSES = ("todo", "doing", "check", "done")
SECTIONS = ("Goal", "Done when", "Notes", "Result")

Status = Literal["todo", "doing", "check", "done"]
Step = Literal["cases", "author", "verify", "release"]
LaneState = Literal["todo", "doing", "done"]


def now() -> str:
    return dt.datetime.now().replace(microsecond=0).isoformat()


def parse_time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value)
    except ValueError:
        return None


class Task(BaseModel):
    id: str
    title: str
    role: str
    project: str
    step: Step = "author"
    qa: bool = True
    status: Status = "todo"
    check: Literal["result", "question"] | None = None
    repo: str | None = None
    area: str | None = None
    after: list[str] = Field(default_factory=list)  # "ID", "ID:pushed" (code on the target branch) or "ID:closed"
    priority: int = 0  # higher starts first; devops tasks count as 1
    fix_of: str | None = None
    needs: list[str] = Field(default_factory=list)  # owner prerequisites (env vars, accounts, access); the task starts after `fox ready`
    needs_met: str | None = None  # time the owner said the needs are done
    plan: str | None = None
    round: int = 0
    free_rounds: int = 0  # rounds that came from release rebase conflicts: they do not count to the round limit
    branch: str | None = None
    green: list[dict[str, str]] = Field(default_factory=list)  # last green full-suite runs: tree, sha, cmd, lane, at
    red: list[dict[str, Any]] = Field(default_factory=list)  # last failed `fox test` full runs: tree, tier, lane, at, log, failed
    criteria: dict[str, dict[str, dict[str, str]]] = Field(default_factory=dict)  # Done-when marks: D id -> column (claim|verify|release) -> {s, ev, round, at}
    autonomy: int | None = None  # optional: lowers the project's autonomy level for this task (never raises it)
    questions: list[dict[str, Any]] = Field(default_factory=list)  # `fox ask` questions that carry a default: n, lane, text, default, undo, cls, mode, due, state
    pushed: str | None = None  # release lane: time the code reached the target branch (frees the repo lock)
    lanes: dict[str, LaneState] = Field(default_factory=dict)
    sessions: dict[str, str] = Field(default_factory=dict)
    started: dict[str, str] = Field(default_factory=dict)
    attempts: int = 0
    wt_fails: int = 0  # ticks in a row where the stale worktree folder could not be removed (not a launch failure)
    wt_fail_at: str | None = None
    recoveries: dict[str, int] = Field(default_factory=dict)  # automatic stop+relaunch of a stuck lane, per lane
    resolution: Literal["shipped", "accepted", "cancelled", "auto-closed"] | None = None
    created: str = Field(default_factory=now)
    updated: str = Field(default_factory=now)
    sections: dict[str, str] = Field(default_factory=dict, exclude=True)

    @field_validator("role")
    @classmethod
    def _role(cls, v: str) -> str:
        if v not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        return v

    @property
    def code(self) -> bool:
        if self.role in OPTIONAL_REPO_ROLES:
            return bool(self.repo)
        return self.role not in NONCODE_ROLES

    def section(self, name: str) -> str:
        return self.sections.get(name, "").strip()

    @property
    def needs_open(self) -> bool:
        """The task waits for the owner to prepare something before it starts."""
        return bool(self.needs) and not self.needs_met

    def append(self, name: str, text: str) -> None:
        cur = self.sections.get(name, "").rstrip()
        self.sections[name] = (cur + "\n\n" + text.strip()).strip() + "\n"


class Plan(BaseModel):
    id: str
    title: str
    project: str
    status: Literal["check", "approved", "cancelled"] = "check"
    tasks: list[str] = Field(default_factory=list)
    created: str = Field(default_factory=now)
    updated: str = Field(default_factory=now)
    body: str = Field(default="", exclude=True)


# ---------------------------------------------------------------- file format

FM_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", re.S)
FM_ORDER = [
    "id", "title", "project", "role", "step", "qa", "status", "check", "repo", "area",
    "after", "priority", "fix_of", "needs", "needs_met", "plan", "round", "free_rounds", "branch", "green", "red", "criteria", "autonomy", "questions", "pushed", "lanes", "sessions", "started",
    "attempts", "wt_fails", "wt_fail_at", "recoveries", "resolution", "created", "updated",
]


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    m = FM_RE.match(text)
    if not m:
        raise FoxError("file has no YAML frontmatter")
    meta = yaml.safe_load(m.group(1)) or {}
    if not isinstance(meta, dict):
        raise FoxError("frontmatter must be a mapping")
    return meta, m.group(2)


def parse_sections(body: str) -> dict[str, str]:
    out: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    for line in body.splitlines():
        m = re.match(r"^## (.+?)\s*$", line)
        if m and m.group(1) in SECTIONS:
            if current:
                out[current] = "\n".join(buf).strip() + "\n"
            current, buf = m.group(1), []
        elif current:
            buf.append(line)
    if current:
        out[current] = "\n".join(buf).strip() + "\n"
    return out


def dump_task(task: Task) -> str:
    data = task.model_dump()
    meta = {k: data[k] for k in FM_ORDER if k in data}
    fm = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, width=1000).strip()
    parts = [f"---\n{fm}\n---\n"]
    for name in SECTIONS:
        parts.append(f"## {name}\n\n{task.sections.get(name, '').strip()}\n")
    return "\n".join(parts)


def load_task_file(path: Path) -> Task:
    text = path.read_text(encoding="utf-8")
    meta, body = split_frontmatter(text)
    task = Task.model_validate(meta)
    task.sections = parse_sections(body)
    return task


def dump_plan(plan: Plan) -> str:
    data = plan.model_dump()
    fm = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=1000).strip()
    return f"---\n{fm}\n---\n\n{plan.body.strip()}\n"


def load_plan_file(path: Path) -> Plan:
    meta, body = split_frontmatter(path.read_text(encoding="utf-8"))
    plan = Plan.model_validate(meta)
    plan.body = body
    return plan


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    for i in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: reader holds the file open
            time.sleep(0.05 * (i + 1))
    os.replace(tmp, path)


# ---------------------------------------------------------------- locking

@contextmanager
def global_lock(timeout: float = 30.0, stale_after: float = 60.0) -> Iterator[None]:
    """One writer at a time across all fox processes (agents call fox concurrently)."""
    lock = state_dir() / "fox.lock"
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {now()}".encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > stale_after:
                    lock.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            if time.monotonic() > deadline:
                raise FoxError(f"fox is busy: lock {lock} held too long")
            time.sleep(0.1)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


# ---------------------------------------------------------------- repository

ID_RE = re.compile(r"^([A-Z][A-Z0-9]{1,7})-(P?)(\d+)$")


class Store:
    """All projects' tasks and plans. Files are the database."""

    def __init__(self, projects: dict[str, Project] | None = None) -> None:
        self.projects = projects if projects is not None else load_projects()
        self.by_prefix = {p.prefix: p for p in self.projects.values()}

    # ---- lookup
    def project(self, key: str) -> Project:
        if key in self.projects:
            return self.projects[key]
        raise FoxError(f"unknown project '{key}'. Known: {', '.join(self.projects) or 'none (fox init)'}")

    def project_of(self, any_id: str) -> Project:
        m = ID_RE.match(any_id.upper())
        if not m or m.group(1) not in self.by_prefix:
            raise FoxError(f"unknown id '{any_id}'")
        return self.by_prefix[m.group(1)]

    def task_path(self, task_id: str) -> Path:
        proj = self.project_of(task_id)
        return proj.fox_dir / "tasks" / f"{task_id.upper()}.md"

    def plan_path(self, plan_id: str) -> Path:
        proj = self.project_of(plan_id)
        return proj.fox_dir / "plans" / f"{plan_id.upper()}.md"

    def get(self, task_id: str) -> Task:
        path = self.task_path(task_id)
        if not path.exists():
            raise FoxError(f"no task {task_id.upper()}")
        return load_task_file(path)

    def get_plan(self, plan_id: str) -> Plan:
        path = self.plan_path(plan_id)
        if not path.exists():
            raise FoxError(f"no plan {plan_id.upper()}")
        return load_plan_file(path)

    def save(self, task: Task) -> None:
        task.updated = now()
        task.status = derive_status(task)
        atomic_write(self.task_path(task.id), dump_task(task))

    def save_plan(self, plan: Plan) -> None:
        plan.updated = now()
        atomic_write(self.plan_path(plan.id), dump_plan(plan))

    def tasks(self, project: str | None = None) -> list[Task]:
        out: list[Task] = []
        for proj in self.projects.values():
            if project and proj.key != project:
                continue
            folder = proj.fox_dir / "tasks"
            for path in sorted(folder.glob("*.md")) if folder.exists() else []:
                try:
                    out.append(load_task_file(path))
                except Exception as exc:  # a broken file must not stop the board
                    print(f"warning: skip {path}: {exc}")
        return sorted(out, key=lambda t: (t.project, _num(t.id)))

    def plans(self, project: str | None = None) -> list[Plan]:
        out: list[Plan] = []
        for proj in self.projects.values():
            if project and proj.key != project:
                continue
            folder = proj.fox_dir / "plans"
            for path in sorted(folder.glob("*.md")) if folder.exists() else []:
                try:
                    out.append(load_plan_file(path))
                except Exception as exc:
                    print(f"warning: skip {path}: {exc}")
        return out

    def next_id(self, proj: Project, plan: bool = False) -> str:
        folder = proj.fox_dir / ("plans" if plan else "tasks")
        folder.mkdir(parents=True, exist_ok=True)
        counter = state_dir() / f"seq-{proj.prefix}{'-P' if plan else ''}"
        last = int(counter.read_text()) if counter.exists() else 0
        for path in folder.glob("*.md"):
            m = ID_RE.match(path.stem)
            if m:
                last = max(last, int(m.group(3)))
        nxt = last + 1
        counter.write_text(str(nxt))
        return f"{proj.prefix}-{'P' if plan else ''}{nxt}"


def _num(task_id: str) -> int:
    m = ID_RE.match(task_id)
    return int(m.group(3)) if m else 0


def derive_status(task: Task) -> Status:
    """status is derived from lanes, except check/done which flow.py sets explicitly."""
    if task.status in ("check", "done"):
        return task.status
    if any(v == "doing" for v in task.lanes.values()):
        return "doing"
    if task.lanes and all(v == "done" for v in task.lanes.values()):
        return "doing"  # between steps; flow.advance moves it on
    if any(v == "done" for v in task.lanes.values()) or task.step != _first_step(task):
        return "doing"
    return "todo"


def _first_step(task: Task) -> str:
    return "cases" if (task.code and task.qa and task.role != "qa") else "author"
