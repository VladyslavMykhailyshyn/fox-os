"""Task state machine. Every transition goes through here, under the global lock."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, NamedTuple

from pydantic import BaseModel, Field, ValidationError, field_validator

from . import asking, results, severity
from .config import FoxError, load_config
from .store import NONCODE_ROLES, OPTIONAL_REPO_ROLES, ROLES, Plan, Store, Task, global_lock, now, parse_time

AFTER_MODES = ('closed', 'pushed')
STEP_ORDER = ("cases", "author", "verify", "release")


# ---------------------------------------------------------------- lanes

def hidden_qa(task: Task) -> bool:
    """QA writes cases and hidden tests for this task."""
    return task.code and task.qa and task.role != "qa"


def first_step(task: Task) -> str:
    return "cases" if hidden_qa(task) else "author"


def lanes_for(task: Task, step: str) -> dict[str, str]:
    if step == "cases":
        return {"qa": "todo"}
    if step == "author":
        lanes = {task.role: "todo"}
        if hidden_qa(task):
            lanes["qa"] = "todo"
        return lanes
    if step == "verify":
        lanes = {"reviewer": "todo"}
        if hidden_qa(task):
            lanes["qa"] = "todo"
        return lanes
    if step == "release":
        return {"release": "todo"}
    raise FoxError(f"unknown step {step}")


def lane_mode(task: Task, lane: str) -> str:
    """What the lane does in the current step: cases | tests | author | review | verify | release."""
    if lane == "qa" and task.step == "cases":
        return "cases"
    if lane == "qa" and task.step == "author" and task.role != "qa":
        return "tests"
    if lane == "qa" and task.step == "verify":
        return "verify"
    if lane == "reviewer":
        return "review"
    if lane == "release":
        return "release"
    return "author"


def enter_step(task: Task, step: str) -> None:
    task.step = step  # type: ignore[assignment]
    task.lanes = lanes_for(task, step)  # type: ignore[assignment]
    task.attempts = 0
    task.pushed = None


def to_check(task: Task, kind: str, resolution: str | None = None) -> None:
    task.status = "check"
    task.check = kind  # type: ignore[assignment]
    if resolution:
        task.resolution = resolution  # type: ignore[assignment]


def reopen(task: Task) -> None:
    task.status = "todo"
    task.check = None


# ---------------------------------------------------------------- add / plan

class NewTask(BaseModel):
    """One task as the manager sends it to `fox add` / `fox plan`."""

    ref: str | None = None  # local name, so `after` can point to tasks in the same batch
    title: str = Field(min_length=3, max_length=120)
    role: str
    goal: str = Field(min_length=10)
    done_when: list[str] = Field(min_length=1)
    notes: str = ""
    repo: str | None = None
    area: str | None = None
    after: list[str] = Field(default_factory=list)
    priority: int = Field(default=0, ge=0, le=9)
    needs: list[str] = Field(default_factory=list)
    qa: bool | None = None
    fix_of: str | None = None
    autonomy: int | None = Field(default=None, ge=1, le=3)

    @field_validator("role")
    @classmethod
    def _role(cls, v: str) -> str:
        if v not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        return v


def parse_new_tasks(data: Any) -> list[NewTask]:
    items = data.get("tasks") if isinstance(data, dict) else data
    if not isinstance(items, list) or not items:
        raise FoxError("expected a YAML list of tasks (or a mapping with 'tasks:')")
    out: list[NewTask] = []
    for i, item in enumerate(items, 1):
        try:
            out.append(NewTask.model_validate(item))
        except ValidationError as exc:
            raise FoxError(f"task #{i}: {exc}") from exc
    return out


def add_tasks(store: Store, project: str, items: list[NewTask], plan_id: str | None = None) -> list[Task]:
    proj = store.project(project)
    refs: dict[str, str] = {}
    created: list[Task] = []
    for item in items:
        task_id = store.next_id(proj)
        if item.ref:
            refs[item.ref] = task_id
        after: list[str] = []
        for a in item.after:
            name, _, mode = a.partition(":")
            if mode and mode not in AFTER_MODES:
                raise FoxError(f"after '{a}': use {name}, {name}:pushed or {name}:closed")
            suffix = f":{mode}" if mode else ""
            if name in refs:
                after.append(refs[name] + suffix)
            else:
                store.get(name)  # must exist
                after.append(name.upper() + suffix)
        if item.fix_of:
            store.get(item.fix_of)
        code = item.role not in NONCODE_ROLES and (item.role not in OPTIONAL_REPO_ROLES or bool(item.repo))
        repo_key = proj.repo(item.repo).key if code else None  # validates; fails if the project has no repo
        task = Task(
            id=task_id, title=item.title, role=item.role, project=proj.key, repo=repo_key,
            area=item.area, after=after, priority=item.priority, needs=[n.strip() for n in item.needs if n.strip()], fix_of=item.fix_of.upper() if item.fix_of else None,
            plan=plan_id, qa=item.qa if item.qa is not None else code, autonomy=item.autonomy,
        )
        task.sections = {
            "Goal": item.goal.strip() + "\n",
            "Done when": results.format_items(item.done_when),
            "Notes": item.notes.strip() + "\n" if item.notes.strip() else "",
            "Result": "",
        }
        enter_step(task, first_step(task))
        store.save(task)
        created.append(task)
    return created


def add_plan(store: Store, project: str, data: Any) -> tuple[Plan, list[Task]]:
    if not isinstance(data, dict) or not data.get("title") or not data.get("body"):
        raise FoxError("plan needs 'title', 'body' (markdown for the owner) and 'tasks'")
    proj = store.project(project)
    plan_id = store.next_id(proj, plan=True)
    items = parse_new_tasks(data)
    tasks = add_tasks(store, project, items, plan_id=plan_id)
    plan = Plan(id=plan_id, title=str(data["title"]), project=proj.key, tasks=[t.id for t in tasks])
    plan.body = str(data["body"])
    store.save_plan(plan)
    return plan, tasks


# ---------------------------------------------------------------- worker commands

def _active_lane(task: Task, lane: str) -> None:
    if task.status == "done":
        raise FoxError(f"{task.id} is done. Nothing to do. Stop.")
    if lane not in task.lanes:
        raise FoxError(f"{task.id}: lane '{lane}' is not active in step '{task.step}'. Your work is not needed now. Stop.")


def result_header(task: Task, lane: str) -> str:
    return f"### {task.step}/{lane} · round {task.round}"


def add_result(store: Store, task_id: str, lane: str, text: str) -> Task:
    return add_result_checked(store, task_id, lane, text)[0]


def add_result_checked(store: Store, task_id: str, lane: str, text: str) -> tuple[Task, list[str]]:
    """Save the result. Returns the task and the template warnings (`result_format` warn); strict refuses."""
    if not text.strip():
        raise FoxError("result text is empty (send it on stdin)")
    fmt = results.result_format(load_config())
    with global_lock():
        task = store.get(task_id)
        _active_lane(task, lane)
        mode = lane_mode(task, lane)
        warnings: list[str] = []
        if fmt != "off":
            try:
                proj = store.project_of(task_id)
            except FoxError:
                proj = None
            issues = results.lint(task, lane, mode, text, proj)
            warnings = results.require_template(fmt, task, lane, mode, issues)
            if warnings:
                results.log_lint(task, lane, mode, fmt, warnings)
        task.append("Result", f"{result_header(task, lane)} · {now()}\n\n{text.strip()}")
        if fmt != "off":
            results.record_marks(task, lane, mode, text)
        store.save(task)
        return task, warnings


def _require_result(task: Task, lane: str) -> None:
    if result_header(task, lane) not in task.section("Result"):
        raise FoxError(f"write your result first: fox result {task.id} --lane {lane} <<'EOF' ... EOF")


def done(store: Store, task_id: str, lane: str, extra_checks: Any = None) -> Task:
    with global_lock():
        task = store.get(task_id)
        _active_lane(task, lane)
        _require_result(task, lane)
        fmt = results.result_format(load_config())
        gate = results.done_issues(task, lane, lane_mode(task, lane)) if fmt != "off" else []
        if gate and fmt == "strict" and not results.legacy(task):
            raise FoxError(f"{task.id}: " + "; ".join(gate))
        if gate:
            task.append("Result", f"### fox check · {task.step}/{lane} · round {task.round}\n\n" + "\n".join(f"- {g}" for g in gate))
        if extra_checks:
            warning = extra_checks(task, lane)
            if warning:
                task.append("Result", f"### fox check · {task.step}/{lane} · round {task.round}\n\n{warning}")
        task.lanes[lane] = "done"  # type: ignore[assignment]
        if all(v == "done" for v in task.lanes.values()):
            advance(task)
        store.save(task)
        return task


def advance(task: Task) -> None:
    if task.step == "cases":
        enter_step(task, "author")
    elif task.step == "author":
        if task.code:
            enter_step(task, "verify")
        else:
            task.lanes = {}
            to_check(task, "result")
    elif task.step == "verify":
        enter_step(task, "release")
    elif task.step == "release":
        task.lanes = {}
        to_check(task, "result", "shipped")


REBASE_RE = re.compile(r"\b(rebase|rebasing|merge conflicts?|conflicts? (?:with|on|in)|conflicting)\b", re.I)


def is_rebase_bounce(lane: str, reason: str, flagged: bool = False) -> bool:
    """A release bounce caused by a rebase conflict with parallel tasks, not by a defect of the work."""
    return lane == "release" and (flagged or bool(REBASE_RE.search(reason)))


REWORK_RE = re.compile(r"^### rework from (\S+) · round (\d+)[^\n]*\n\n(.*?)(?=^### |\Z)", re.M | re.S)


def rework_history(task: Task) -> list[tuple[str, int, str]]:
    """(lane, round, text) of every rework recorded in the Result section, oldest first."""
    return [(m.group(1), int(m.group(2)), m.group(3).strip()) for m in REWORK_RE.finditer(task.section("Result") + "\n")]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _stop_text(history: list[tuple[str, int, str]], counted: int, hard: int, repeated: bool) -> str:
    """Concrete owner question for a rework stop: what keeps failing, not a generic 'owner decides'."""
    last = history[-1] if history else ("?", 0, "")
    why = ("the same rework text came twice in a row" if repeated
           else f"round {counted} passed the hard limit of {hard} rounds")
    lines = [f"rework stopped: {why}. The author did not fix this:",
             f"Last rework (from {last[0]}, round {last[1]}): {last[2][:600]}"]
    older = history[-4:-1]
    if older:
        lines.append("Earlier reworks: " + " | ".join(f"{ln} r{rd}: {tx[:160]}" for ln, rd, tx in older))
    lines.append("QUESTION to owner: what should change (the criteria, the approach, or accept as is)? "
                 "Answer to run one more round, or cancel.")
    return "\n  ".join(lines).replace("\n\n", "\n")


def rework(store: Store, task_id: str, lane: str, reason: str, rebase: bool = False) -> Task:
    return rework_checked(store, task_id, lane, reason, rebase)[0]


def rework_checked(store: Store, task_id: str, lane: str, reason: str, rebase: bool = False) -> tuple[Task, list[str]]:
    """Send the task back to its author. Release bounces for rebase conflicts (`rebase=True`, or the
    reason names a rebase or conflict) do not count to the round limit, up to `free_rebase_bounces`.
    Returns the task and the severity warnings (`rework_format` warn). Strict refuses a text with no
    `must:` item with evidence; a rebase bounce and a task without D ids are exempt."""
    if not reason.strip():
        raise FoxError("say what must change (text on stdin or as argument)")
    cfg = load_config()
    max_rounds = int(cfg["review_rounds"])
    hard_rounds = max(max_rounds, int(cfg["review_rounds_hard"]))
    with global_lock():
        task = store.get(task_id)
        _active_lane(task, lane)
        if task.step not in ("verify", "release"):
            raise FoxError("rework is for reviewer, qa (verify) and release only")
        rfmt = results.result_format(cfg)
        gate = results.rework_issues(task, lane) if rfmt != "off" else []
        if gate and rfmt == "strict" and not results.legacy(task):
            raise FoxError(f"{task.id}: " + "; ".join(gate))
        bounce = is_rebase_bounce(lane, reason, rebase)
        sfmt = severity.rework_format(cfg)
        sev_issues = severity.lint(reason) if sfmt != "off" and not bounce else []
        if sev_issues and sfmt == "strict" and not results.legacy(task):
            raise FoxError(f"{task.id}: " + "; ".join(sev_issues) + ". Format: `must: file:line - problem - fix` and an "
                           "`  evidence:` line with a command in backticks, file:line, a TC- id or Expected")
        if sev_issues:
            results.log_lint(task, lane, "rework", sfmt, sev_issues)
        free = bounce and task.free_rounds < int(cfg["free_rebase_bounces"])
        label = " (rebase conflict, not counted)" if free else ""
        task.append("Result", f"### rework from {lane} · round {task.round} · {now()}{label}\n\n{reason.strip()}")
        task.round += 1
        results.reset_marks(task)
        if free:
            task.free_rounds += 1
        counted = task.round - task.free_rounds
        if sfmt != "off":
            severity.log_rework(task, lane, reason, counted, free, sev_issues)
        history = rework_history(task)
        repeated = not free and len(history) >= 2 and _norm(history[-1][2]) == _norm(history[-2][2])
        if counted > hard_rounds or repeated:
            task.lanes = {}
            task.append("Notes", f"- {now()} fox: {_stop_text(history, counted, hard_rounds, repeated)}")
            to_check(task, "question")
        else:
            if counted > max_rounds:
                task.append("Notes", f"- {now()} fox: round {counted} is past the soft limit ({max_rounds}); "
                                     f"work continues up to {hard_rounds} rounds.")
            task.step = "author"
            task.lanes = {task.role: "todo"}
            task.attempts = 0
        task.pushed = None
        store.save(task)
        return task, sev_issues


def add_followup(store: Store, task_id: str) -> Task:
    """One new task (`fix_of` this task) whose Done when are the task's `should:` items. Once per task."""
    with global_lock():
        task = store.get(task_id)
        if "should follow-up created" in task.section("Notes"):
            raise FoxError(f"{task.id}: the should follow-up task was already created")
        items = severity.should_items(task)
        if not items:
            raise FoxError(f"{task.id}: no `should:` items in the Result")
        new = NewTask(title=f"Follow-up of {task.id}: {task.title}"[:120], role=task.role,
                      goal=f"Fix the should items that review found in {task.id} and did not block it.",
                      done_when=[i.replace("\n", " ")[:300] for i in items[:10]],
                      repo=task.repo, area=task.area, fix_of=task.id)
        created = add_tasks(store, task.project, [new])[0]
        task = store.get(task_id)
        task.append("Notes", f"- {now()} fox: should follow-up created: {created.id} ({len(items)} items)")
        store.save(task)
        return created


GREEN_KEEP = 6


def tested(store: Store, task_id: str, lane: str, path: Any, cmd: str, passed: bool | None) -> str:
    """Record (passed True/False) or check (passed None) the last full test run of a worktree.

    A green run is stored with the HEAD tree sha. The same tree and command need no second run:
    the tree sha is the content, so a rebase that changes nothing keeps it."""
    from . import gitops  # late: gitops imports store

    sha, tree, dirty = gitops.head_state(path)
    with global_lock():
        task = store.get(task_id)
        if passed is not None:
            _active_lane(task, lane)
        if passed is None:
            if dirty:
                return "RUN: the worktree has uncommitted changes. Commit first, then run the tests."
            for g in reversed(task.green):
                if g.get("tree") == tree and g.get("cmd") == cmd:
                    return (f"REUSE: tests were green on this exact tree (commit {g.get('sha', '')[:10]}, "
                            f"lane {g.get('lane')}, {g.get('at')}): `{cmd}`. Do not run the full suite again.")
            return f"RUN: no green run of `{cmd}` on this tree. Run it, then `fox tested {task.id} --lane {lane} --cmd ... --result pass`."
        if dirty:
            raise FoxError("the worktree has uncommitted changes: commit first, so the record matches the commit")
        task.green = [g for g in task.green if g.get("tree") != tree or g.get("cmd") != cmd]
        if passed:
            task.green.append({"tree": tree, "sha": sha, "cmd": cmd, "lane": lane, "at": now()})
            task.green = task.green[-GREEN_KEEP:]
        store.save(task)
        return f"{task.id}: {'green' if passed else 'failed'} run of `{cmd}` recorded for commit {sha[:10]}"


def pushed(store: Store, task_id: str, lane: str) -> Task:
    """Release reports that the code is on the target branch. The repo release lock is free from now:
    the next release may rebase and push while this one watches the deploy and checks the live result."""
    with global_lock():
        task = store.get(task_id)
        _active_lane(task, lane)
        if task.step != "release" or lane != "release":
            raise FoxError("pushed is for the release lane only")
        if not task.pushed:
            task.pushed = now()
            task.append("Notes", f"- {now()} fox: release pushed; repo release lock is free.")
            store.save(task)
        return task


def ask(store: Store, task_id: str, lane: str, question: str, default: str | None = None,
        undo: str | None = None, cls: str | None = None) -> Task:
    return ask_checked(store, task_id, lane, question, default, undo, cls)[0]


def ask_checked(store: Store, task_id: str, lane: str, question: str, default: str | None = None,
                undo: str | None = None, cls: str | None = None) -> tuple[Task, str]:
    """Ask the owner. Returns the task and what happens next: `plain` (no default: the old behavior),
    `block` (waits for the owner), `timeout` (Fox answers with the default after `ask_default_minutes`),
    `auto` (the worker continues now with the default; autonomy 3 and class `choice` only).

    A default needs `undo` and a class. The class is raised to a hard class when the text names money,
    secrets, destructive actions, security, legal, publishing, a weaker check or access."""
    if not question.strip():
        raise FoxError("question is empty")
    default, undo, cls = (default or "").strip(), (undo or "").strip(), (cls or "").strip().lower()
    if not default:
        with global_lock():
            task = store.get(task_id)
            _active_lane(task, lane)
            task.append("Notes", f"- {now()} QUESTION from {lane}: {question.strip()}")
            task.lanes[lane] = "todo"  # type: ignore[assignment]
            to_check(task, "question")
            store.save(task)
            return task, "plain"
    if not undo:
        raise FoxError("a default needs --undo \"how to revert it\". Without a way back, ask without --default")
    if cls not in asking.CLASSES:
        raise FoxError(f"a default needs --class: {', '.join(asking.CLASSES)}. "
                       "Use choice for a reversible implementation or UX choice; scope when the default changes what the owner gets")
    cfg = load_config()
    with global_lock():
        task = store.get(task_id)
        _active_lane(task, lane)
        try:
            proj = store.project_of(task_id)
        except FoxError:
            proj = None
        level = asking.autonomy_of(proj, cfg, task)
        raised = asking.tripwire(question, default, undo)
        eff = raised if raised and cls not in asking.HARD else cls
        mode, reason = asking.decide(task, lane, eff, level, cfg)
        minutes = max(1, int(cfg.get("ask_default_minutes", 20)))
        due = (dt.datetime.now().replace(microsecond=0) + dt.timedelta(minutes=minutes)).isoformat() if mode == "timeout" else None
        entry: dict[str, Any] = {
            "n": len(task.questions) + 1, "lane": lane, "step": task.step, "round": task.round, "at": now(),
            "text": question.strip(), "default": default, "undo": undo, "cls": eff, "mode": mode, "due": due,
            "state": "continued" if mode == "auto" else "open", "closed_at": now() if mode == "auto" else None, "fix": None,
        }
        if eff != cls:
            entry["asked_cls"] = cls  # the class the worker wrote; the tripwire raised it
        task.questions.append(entry)
        if mode == "auto":
            task.append("Notes", f"- {now()} DECISION from {lane} (Q{entry['n']}, default used): {question.strip()} => {default}. Undo: {undo}")
        else:
            task.append("Notes", f"- {now()} QUESTION from {lane}: {question.strip()}\n{asking.entry_lines(entry)}")
            task.lanes[lane] = "todo"  # type: ignore[assignment]
            to_check(task, "question")
        store.save(task)
        asking.log_event("asked", task, entry, autonomy=level, raised=eff != cls, reason=reason, minutes=minutes if mode == "timeout" else None)
        if mode == "auto":
            asking.log_event("continued", task, entry, autonomy=level)
        return task, mode


def apply_due_defaults(store: Store, at: dt.datetime | None = None) -> list[str]:
    """Answer every open question whose timer ran out with its default. Called at the start of each tick.
    The task leaves `check` only when no other question with a default still waits."""
    at = at or dt.datetime.now()
    msgs: list[str] = []
    for task in store.tasks():
        if task.status != "check" or task.check != "question":
            continue
        if not any(q.get("mode") == "timeout" and q.get("state") == "open" and (parse_time(q.get("due")) or at) <= at
                   for q in task.questions):
            continue
        with global_lock():
            fresh = store.get(task.id)
            if fresh.status != "check" or fresh.check != "question":
                continue
            minutes = max(1, int(load_config().get("ask_default_minutes", 20)))
            applied = False
            for q in fresh.questions:
                if q.get("mode") == "timeout" and q.get("state") == "open" and (parse_time(q.get("due")) or at) <= at:
                    q["state"], q["closed_at"] = "defaulted", now()
                    fresh.append("Notes", f"- {now()} ANSWER from fox (default Q{q['n']}, owner silent {minutes} min): {q['default']}")
                    asking.log_event("defaulted", fresh, q, minutes=minutes)
                    msgs.append(f"{fresh.id} {q['lane']}: default accepted for Q{q['n']} ({q['cls']})")
                    applied = True
            if applied and not asking.open_entries(fresh):
                _resume(fresh)
            store.save(fresh)
    return msgs


# ---------------------------------------------------------------- owner commands (through Fox)

def note(store: Store, task_id: str, text: str, who: str = "owner") -> Task:
    with global_lock():
        task = store.get(task_id)
        task.append("Notes", f"- {now()} {who}: {text.strip()}")
        store.save(task)
        return task


def _resume(task: Task) -> None:
    """The question is closed: the lanes start again with the answer in the Notes."""
    if not task.lanes:  # rework limit: one more round
        task.step = "author"
        task.lanes = {task.role: "todo"}
    task.attempts = 0
    task.wt_fails, task.wt_fail_at = 0, None
    task.recoveries = {}
    reopen(task)


def answer(store: Store, task_id: str, text: str, q: int | None = None) -> Task:
    """Answer the oldest open question (or Q`q`). A task with several questions with a default stays in
    `check` until all of them are closed."""
    with global_lock():
        task = store.get(task_id)
        if task.check != "question":
            raise FoxError(f"{task.id} has no open question")
        waiting = asking.open_entries(task)
        if q is not None and not any(int(e.get("n") or 0) == q for e in waiting):
            raise FoxError(f"{task.id} has no open question Q{q}")
        if waiting:
            entry = next(e for e in waiting if q is None or int(e.get("n") or 0) == q)
            entry["state"], entry["closed_at"] = "answered", now()
            task.append("Notes", f"- {now()} ANSWER from owner (Q{entry['n']}): {text.strip()}")
            minutes = max(0, int((dt.datetime.now() - (parse_time(entry.get("at")) or dt.datetime.now())).total_seconds() // 60))
            asking.log_event("answered", task, entry, minutes=minutes)
            if asking.open_entries(task):
                store.save(task)
                return task
        else:
            task.append("Notes", f"- {now()} ANSWER from owner: {text.strip()}")
        _resume(task)
        store.save(task)
        return task


class Corrected(NamedTuple):
    task: Task
    stop: Task | None  # copy with the running sessions the caller must stop
    fix: Task | None  # new `fix_of` task, when the code is already on the target branch or the task is closed


def correct(store: Store, task_id: str, n: int, text: str) -> Corrected:
    """The owner disagrees with an automatic decision (Qn). Before the code is on the target branch the
    task goes back to the author with the correction (not a counted round). After that, a `fix_of` task
    is created with the correction as its Done when."""
    if not text.strip():
        raise FoxError("say what you want instead (text on stdin or as argument)")
    with global_lock():
        task = store.get(task_id)
        entry = asking.find_entry(task, n)
        if entry is None or entry.get("state") not in ("defaulted", "continued"):
            raise FoxError(f"{task.id}: Q{n} is not an automatic decision that can be corrected "
                           "(it is open, answered by you, already corrected, or does not exist)")
        if task.status == "done" and task.resolution == "cancelled":
            raise FoxError(f"{task.id} is cancelled")
        if task.status == "check" and task.check == "question":
            raise FoxError(f"{task.id} waits for an answer to another question: answer it first")
        shipped = bool(task.pushed) or task.status == "done" or (task.status == "check" and task.check == "result")
        entry["state"], entry["closed_at"] = "corrected", now()
        asking.log_event("corrected", task, entry, fix=shipped)
        if shipped:
            new = NewTask(title=f"Correct {task.id} Q{n}: {task.title}"[:120], role=task.role,
                          goal=(f"The owner corrects an automatic decision in {task.id}. The agent asked: {entry['text'][:300]} "
                                f"Fox used the default: {entry['default'][:300]} The owner wants this instead: {text.strip()[:600]}"),
                          done_when=[f"The behavior matches the owner correction: {text.strip()[:300]}"],
                          repo=task.repo, area=task.area, fix_of=task.id)
            created = add_tasks(store, task.project, [new])[0]
            entry["fix"] = created.id
            task.append("Notes", f"- {now()} ANSWER from owner (correction of Q{n}): {text.strip()} (fix task {created.id})")
            store.save(task)
            return Corrected(task, None, created)
        task.append("Notes", f"- {now()} ANSWER from owner (correction of Q{n}): {text.strip()}")
        running = {k: v for k, v in task.sessions.items() if task.lanes.get(k) == "doing"}
        stop = task.model_copy(update={"sessions": running}) if running else None
        if task.step in ("verify", "release"):
            task.append("Result", f"### rework from owner · round {task.round} · {now()} (correction of Q{n}, not counted)\n\n"
                                  f"must: the owner corrects the default of Q{n}: {text.strip()}")
            task.round += 1
            task.free_rounds += 1
            results.reset_marks(task)
            task.step = "author"
            task.lanes = {task.role: "todo"}
        else:
            task.lanes = {k: ("todo" if v == "doing" else v) for k, v in task.lanes.items()}  # type: ignore[misc]
        task.attempts = 0
        task.pushed = None
        task.recoveries = {}
        store.save(task)
        return Corrected(task, stop, None)


def ready(store: Store, task_id: str, text: str = "") -> Task:
    """The owner did the prerequisites in `needs`. The task may start."""
    with global_lock():
        task = store.get(task_id)
        if not task.needs_open:
            raise FoxError(f"{task.id} has no open needs")
        task.needs_met = now()
        task.append("Notes", f"- {now()} owner: needs done ({'; '.join(task.needs)}). {text.strip()}".strip())
        store.save(task)
        return task


def ok(store: Store, any_id: str) -> str:
    with global_lock():
        if "-P" in any_id.upper():
            plan = store.get_plan(any_id)
            if plan.status != "check":
                raise FoxError(f"{plan.id} is already {plan.status}")
            plan.status = "approved"
            store.save_plan(plan)
            return f"{plan.id} approved: {len(plan.tasks)} tasks can start"
        task = store.get(any_id)
        if task.check == "question":
            raise FoxError(f"{task.id} waits for an answer, not an ok: fox answer {task.id} \"...\"")
        if task.status != "check":
            raise FoxError(f"{task.id} is {task.status}, nothing to accept")
        task.status = "done"
        task.check = None
        task.resolution = task.resolution or "accepted"
        store.save(task)
        return f"{task.id} done"


def cancel(store: Store, any_id: str, reason: str = "") -> list[Task]:
    """Cancel a task or a whole plan. Returns tasks whose sessions the caller must stop."""
    with global_lock():
        if "-P" in any_id.upper():
            plan = store.get_plan(any_id)
            plan.status = "cancelled"
            store.save_plan(plan)
            ids = plan.tasks
        else:
            ids = [any_id]
        out: list[Task] = []
        for tid in ids:
            task = store.get(tid)
            if task.status == "done":
                continue
            task.append("Notes", f"- {now()} cancelled. {reason}".strip())
            task.status = "done"
            task.check = None
            task.resolution = "cancelled"
            running = {k: v for k, v in task.sessions.items() if task.lanes.get(k) == "doing"}
            task.lanes = {}
            store.save(task)
            if running:
                out.append(task.model_copy(update={"sessions": running}))
        return out


def autoclose(store: Store, days: int) -> list[str]:
    closed: list[str] = []
    limit = dt.datetime.now() - dt.timedelta(days=days)
    for task in store.tasks():
        updated = parse_time(task.updated)
        if task.status == "check" and task.check == "result" and updated and updated < limit:
            with global_lock():
                fresh = store.get(task.id)
                if fresh.status == "check" and fresh.check == "result":
                    fresh.status = "done"
                    fresh.check = None
                    fresh.resolution = fresh.resolution or "auto-closed"
                    store.save(fresh)
                    closed.append(fresh.id)
    return closed
