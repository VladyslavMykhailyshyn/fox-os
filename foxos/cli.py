"""`fox` command line. Agents and the owner's Fox session use it; it is the only writer of task files."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import yaml

from . import asking, flow, results, sched, severity, testrun, watchdog
from .checks import done_checks
from .config import FoxError, fox_home, load_config, load_projects, save_project_entry
from .store import Store, Task, dump_task
from .winproc import background_flags


def read_stdin() -> str:
    if sys.stdin is None or sys.stdin.isatty():
        return ""
    data = sys.stdin.buffer.read()
    return data.decode("utf-8-sig", errors="replace")


def lane_arg(args: argparse.Namespace) -> str:
    lane = args.lane or os.environ.get("FOX_LANE")
    if not lane:
        raise FoxError("say which lane you are: --lane <role>")
    return lane


def text_arg(args: argparse.Namespace) -> str:
    parts = getattr(args, "text", None) or []
    text = " ".join(parts).strip()
    return text or read_stdin().strip()


def fmt_task_line(t: Task) -> str:
    lanes = " ".join(f"{k}:{v}" for k, v in t.lanes.items())
    state = t.status + (f"/{t.check}" if t.check else "")
    sc = results.score_text(t)
    return f"{t.id:<10} {state:<15} {t.step:<8} {t.role:<10} {t.title[:60]}  {lanes}" + (f"  [{sc}]" if sc else "")


# ---------------------------------------------------------------- commands

def cmd_projects(args: argparse.Namespace) -> None:
    for p in load_projects().values():
        repos = ", ".join(f"{r.key}({r.ship})" for r in p.repos.values()) or "no repo"
        print(f"{p.key:<14} {p.prefix:<6} {p.root.as_posix():<34} {repos}  {p.about}")


def cmd_init(args: argparse.Namespace) -> None:
    root = Path(args.path).resolve()
    if not root.is_dir():
        raise FoxError(f"{root} is not a folder")
    key = args.key or root.name.lower()
    (root / ".fox" / "tasks").mkdir(parents=True, exist_ok=True)
    (root / ".fox" / "out").mkdir(parents=True, exist_ok=True)
    manifest = root / ".fox" / "project.yaml"
    if not manifest.exists():
        manifest.write_text(
            "# Fox project manifest. See /path/to/fox-os/docs/DESIGN.md section 4.\n"
            f"about: {args.about or key}\n"
            "repos:\n"
            "  main:\n"
            "    path: .\n"
            "    target: main\n"
            "    test: \"\"            # command that runs the tests\n"
            "    ship: none          # push-main | pr-automerge | deploy-cmd | none\n"
            "    verify: \"\"          # how to check the live result\n"
            "owner_only: []         # actions only the owner does\n"
            "deny: []               # command fragments agents must never run (besides release)\n"
            "changelog: CHANGES.md\n",
            encoding="utf-8",
        )
    notes = root / ".fox" / "notes.md"
    if not notes.exists():
        notes.write_text("# Lessons for agents (STE). One line each.\n", encoding="utf-8")
    save_project_entry(key, root, args.about or key, args.prefix)
    print(f"registered {key} -> {root.as_posix()}. Edit {manifest.as_posix()} (repos, test, ship).")


def cmd_board(args: argparse.Namespace) -> None:
    store = Store()
    for plan in store.plans(args.project):
        if plan.status == "check":
            print(f"{plan.id:<10} check/plan      {plan.title}")
    tasks = [t for t in store.tasks(args.project) if args.all or t.status != "done"]
    stuck = watchdog.stuck_now(store, load_config())
    for t in tasks:
        print(fmt_task_line(t) + (" WAITING OWNER: " + "; ".join(t.needs) if t.needs_open else ""))
        for f in stuck.get(t.id, []):
            print(f"{'':<10} ! {f['text']}")
    if not tasks:
        print("no open tasks")
    if sched.paused():
        print("PAUSED: no new launches (fox resume)")


def cmd_show(args: argparse.Namespace) -> None:
    store = Store()
    if "-P" in args.id.upper():
        plan = store.get_plan(args.id)
        print(f"{plan.id} [{plan.status}] {plan.title}\nTasks: {', '.join(plan.tasks)}\n\n{plan.body}")
    else:
        print(dump_task(store.get(args.id)))


def cmd_add(args: argparse.Namespace) -> None:
    data = yaml.safe_load(read_stdin())
    tasks = flow.add_tasks(Store(), args.project, flow.parse_new_tasks(data))
    for t in tasks:
        print(f"added {t.id} [{t.role}] {t.title}" + (f" (holds for the owner: {'; '.join(t.needs)})" if t.needs else ""))


def cmd_plan(args: argparse.Namespace) -> None:
    plan, tasks = flow.add_plan(Store(), args.project, yaml.safe_load(read_stdin()))
    print(f"plan {plan.id} waits for the owner's ok. Tasks on hold: {', '.join(t.id for t in tasks)}")


def cmd_tick(args: argparse.Namespace) -> None:
    for line in sched.tick() or ["nothing to start"]:
        print(line)


def cmd_run(args: argparse.Namespace) -> None:
    if args.restart:
        print(sched.restart(Store(), args.id))
    for line in sched.tick():
        print(line)


def cmd_result(args: argparse.Namespace) -> None:
    store = Store()
    lane = lane_arg(args)
    if args.template:
        task = store.get(args.id)
        print(results.template(task, lane, flow.lane_mode(task, lane)))
        return
    task, warnings = flow.add_result_checked(store, args.id, lane, read_stdin())
    print(f"{task.id}: result saved")
    if warnings:
        print("WARNING: the result does not match the template: " + "; ".join(warnings))
        print(f"Template: fox result {task.id} --lane {lane} --template. The result is saved. Run `fox done` now; "
              "use the template in your next result.")


def cmd_done(args: argparse.Namespace) -> None:
    store = Store()
    proj = store.project_of(args.id)
    task = flow.done(store, args.id, lane_arg(args), done_checks(proj))
    print(f"{task.id}: {task.status}{'/' + task.check if task.check else ''}, step {task.step}. Your work is finished. Stop now.")
    kick()


def cmd_rework(args: argparse.Namespace) -> None:
    task, warnings = flow.rework_checked(Store(), args.id, lane_arg(args), text_arg(args), rebase=args.rebase)
    if warnings:
        print("WARNING: the rework does not match the severity format: " + "; ".join(warnings))
        print("Format: `must: file:line - problem - fix` with an evidence line; `should:` and `nit:` do not block. "
              "The rework is saved. Use the format next time.")
    print(f"{task.id}: back to {task.role} (round {task.round}) " if task.status != "check" else f"{task.id}: rework stopped, owner question is on the task")
    print("Your work is finished. Stop now.")
    kick()


def cmd_pushed(args: argparse.Namespace) -> None:
    task = flow.pushed(Store(), args.id, lane_arg(args))
    print(f"{task.id}: pushed at {task.pushed}. The repo release lock is free. Now watch the deploy and verify live.")
    kick()


def cmd_tested(args: argparse.Namespace) -> None:
    store = Store()
    task = store.get(args.id)
    lane = lane_arg(args)
    path = Path(args.dir) if args.dir else lane_worktree()
    if path is None:
        raise FoxError("this lane has no worktree: pass --dir <worktree>")
    cmd = args.cmd or (store.project(task.project).repo(task.repo).test if task.repo else "")
    if not cmd:
        raise FoxError("say which test command: --cmd \"...\" (the repo has no `test:` in project.yaml)")
    passed = None if args.check else (args.result == "pass")
    if not args.check and args.result not in ("pass", "fail"):
        raise FoxError("say --result pass|fail, or --check")
    print(flow.tested(store, args.id, lane, path, cmd, passed))


def cmd_test(args: argparse.Namespace) -> int:
    store = Store()
    lane = lane_arg(args)
    path = Path(args.dir) if args.dir else lane_worktree()
    if path is None:
        raise FoxError("this lane has no worktree: pass --dir <worktree>")
    code, lines = testrun.run_tests(store, args.id, lane, path, args.tier, args.rerun)
    print("\n".join(lines))
    return code


def cmd_test_report(args: argparse.Namespace) -> None:
    print("\n".join(testrun.report(args.project)))


def cmd_round_report(args: argparse.Namespace) -> None:
    print("\n".join(severity.report(args.days, args.project)))


def lane_worktree() -> Path | None:
    """Worktree of the current session (FOX_SESSION in the session env)."""
    info = sched.load_registry().get(os.environ.get("FOX_SESSION", "")) or {}
    return Path(info["worktree"]) if info.get("worktree") else None


def cmd_ask(args: argparse.Namespace) -> None:
    task, mode = flow.ask_checked(Store(), args.id, lane_arg(args), text_arg(args), args.default, args.undo, args.cls)
    if mode == "plain":
        print(f"{task.id}: question sent to the owner. Stop now; you will be restarted with the answer.")
        return
    entry = task.questions[-1]
    if mode == "auto":
        print(f"CONTINUE: the default is accepted for now (Q{entry['n']}). Do not stop. Write it under Decisions: "
              f"{entry['default']}. The owner can correct it later.")
    elif mode == "timeout":
        print(f"STOP: question Q{entry['n']} sent to the owner. If the owner does not answer by {asking.due_text(str(entry['due']))}, "
              "Fox applies your default and restarts you with it. Stop now.")
    else:
        why = f" (class {entry['cls']}" + (f", raised from {entry['asked_cls']}" if entry.get("asked_cls") else "") + ")"
        print(f"STOP: question Q{entry['n']} sent to the owner{why}. It waits for the owner; your default is only a suggestion. "
              "Stop now; you will be restarted with the answer.")


def cmd_note(args: argparse.Namespace) -> None:
    print(f"{flow.note(Store(), args.id, text_arg(args)).id}: note saved")


def cmd_answer(args: argparse.Namespace) -> None:
    task = flow.answer(Store(), args.id, text_arg(args), args.q)
    if task.check == "question":
        print(f"{task.id}: answered; {len(asking.open_entries(task))} more question(s) with a default still wait")
        return
    print(f"{task.id}: answered, will continue")
    kick()


def cmd_correct(args: argparse.Namespace) -> None:
    res = flow.correct(Store(), args.id, int(args.q.lstrip("Qq")), text_arg(args))
    if res.stop:
        sched.stop_sessions(res.stop)
    if res.fix:
        print(f"{res.task.id}: the code is already shipped or closed. Correction task {res.fix.id} created (fix_of {res.task.id})")
    else:
        print(f"{res.task.id}: correction saved; back to the work (step {res.task.step}), not a counted round")
    kick()


def cmd_ask_report(args: argparse.Namespace) -> None:
    print("\n".join(asking.report(args.days, args.project)))


def cmd_ready(args: argparse.Namespace) -> None:
    print(f"{flow.ready(Store(), args.id, text_arg(args)).id}: needs done, the task can start")
    kick()


def cmd_ok(args: argparse.Namespace) -> None:
    print(flow.ok(Store(), args.id))
    kick()


def cmd_cancel(args: argparse.Namespace) -> None:
    for task in flow.cancel(Store(), args.id, text_arg(args)):
        sched.stop_sessions(task)
    print(f"{args.id}: cancelled")


def cmd_stop(args: argparse.Namespace) -> None:
    print(sched.restart(Store(), args.id).replace("will restart on the next tick", "stopped; will restart on the next tick unless cancelled"))


def cmd_pause(args: argparse.Namespace) -> None:
    sched.set_paused(True, " ".join(args.reason or []))
    print("paused: running sessions continue, no new launches")


def cmd_resume(args: argparse.Namespace) -> None:
    sched.set_paused(False)
    print("resumed")
    kick()


def cmd_web(args: argparse.Namespace) -> None:
    from .board import serve

    serve(args.port, do_tick=not args.no_tick)


def cmd_chat(args: argparse.Namespace) -> None:
    exe = sched.claude_exe()
    cmd = [exe, "--agent", "fox:fox", "--plugin-dir", (fox_home() / "plugins" / "fox").as_posix(),
           "-n", "fox", "--allowedTools", f"Bash({sched.fox_cmd()}:*)"]
    if args.rc:
        cmd += ["--remote-control", "fox"]
    os.chdir(fox_home())
    raise SystemExit(subprocess.call(cmd, env=sched.clean_env()))


def kick() -> None:
    """Start what became ready, without waiting for the next scheduler loop. Never fails the caller."""
    if os.environ.get("FOX_NO_KICK"):
        return
    try:
        subprocess.Popen([sys.executable, str(fox_home() / "fox.py"), "tick"], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, creationflags=background_flags(),
                         env=sched.clean_env())
    except OSError:
        pass


# ---------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fox", description="Fox Lite: tasks and agent sessions for many projects.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name: str, fn, help_: str):  # type: ignore[no-untyped-def]
        sp = sub.add_parser(name, help=help_)
        sp.set_defaults(fn=fn)
        return sp

    add("projects", cmd_projects, "list registered projects")
    sp = add("init", cmd_init, "register a project folder")
    sp.add_argument("path")
    sp.add_argument("--key")
    sp.add_argument("--prefix")
    sp.add_argument("--about")
    sp = add("board", cmd_board, "tasks in the terminal")
    sp.add_argument("project", nargs="?")
    sp.add_argument("--all", action="store_true")
    sp = add("show", cmd_show, "print a task or plan")
    sp.add_argument("id")
    sp = add("add", cmd_add, "add tasks (YAML on stdin)")
    sp.add_argument("project")
    sp = add("plan", cmd_plan, "add a plan with its tasks (YAML on stdin)")
    sp.add_argument("project")
    add("tick", cmd_tick, "start every ready lane within limits")
    sp = add("run", cmd_run, "tick now; --restart restarts a task's running lanes")
    sp.add_argument("id")
    sp.add_argument("--restart", action="store_true")
    for name, fn, h in (("result", cmd_result, "write your step result (stdin); --template prints the template"),
                        ("done", cmd_done, "finish your lane"),
                        ("pushed", cmd_pushed, "release: code is on the target branch; free the repo release lock")):
        sp = add(name, fn, h)
        sp.add_argument("id")
        sp.add_argument("--lane")
        if name == "result":
            sp.add_argument("--template", action="store_true", help="print the result template of this lane with the D ids")
    sp = add("rework", cmd_rework, "send back to the author")
    sp.add_argument("id")
    sp.add_argument("text", nargs="*")
    sp.add_argument("--lane")
    sp.add_argument("--rebase", action="store_true", help="release only: a rebase conflict you cannot resolve; does not count to the round limit")
    sp = add("tested", cmd_tested, "record or check the last green full test run on this commit's tree")
    sp.add_argument("id")
    sp.add_argument("--lane")
    sp.add_argument("--cmd", help="test command (default: the repo's `test:`)")
    sp.add_argument("--result", choices=["pass", "fail"])
    sp.add_argument("--check", action="store_true", help="print REUSE or RUN; record nothing")
    sp.add_argument("--dir", help="worktree (default: the lane's worktree)")
    sp = add("test", cmd_test, "run the repo tests (tier fast|full), short output, log file, reuse of green runs")
    sp.add_argument("id")
    sp.add_argument("--lane")
    sp.add_argument("--tier", choices=["fast", "full"], default="full")
    sp.add_argument("--rerun", action="store_true", help="run again although this tree has a green or red record")
    sp.add_argument("--dir", help="worktree (default: the lane's worktree)")
    sp = add("test-report", cmd_test_report, "owner: numbers from the `fox test` run log")
    sp.add_argument("project", nargs="?")
    sp = add("round-report", cmd_round_report, "owner: reworks by severity and tasks at counted round 3 (arbiter trigger)")
    sp.add_argument("project", nargs="?")
    sp.add_argument("--days", type=int, default=severity.TRIGGER_DAYS)
    sp = add("ask", cmd_ask, "ask the owner")
    sp.add_argument("id")
    sp.add_argument("text", nargs="*")
    sp.add_argument("--lane")
    sp.add_argument("--default", help="a reversible default answer; needs --undo and --class")
    sp.add_argument("--undo", help="how to revert the default")
    sp.add_argument("--class", dest="cls", help="choice | scope | money | secrets | destructive | security | legal | publish | gate | access")
    for name, fn, h in (("note", cmd_note, "add an owner note"), ("answer", cmd_answer, "answer a question"),
                        ("cancel", cmd_cancel, "cancel a task or plan")):
        sp = add(name, fn, h)
        sp.add_argument("id")
        sp.add_argument("text", nargs="*")
        if name == "answer":
            sp.add_argument("--q", type=int, help="answer question Qn (default: the oldest open one)")
    sp = add("correct", cmd_correct, "owner: correct an automatic decision (default) Qn")
    sp.add_argument("id")
    sp.add_argument("q", help="question number, for example 2 or Q2")
    sp.add_argument("text", nargs="*")
    sp = add("ask-report", cmd_ask_report, "owner: questions answered by a default, corrections, pilot thresholds")
    sp.add_argument("project", nargs="?")
    sp.add_argument("--days", type=int, default=14)
    sp = add("ready", cmd_ready, "the owner did the task's `needs`: it can start")
    sp.add_argument("id")
    sp.add_argument("text", nargs="*")
    sp = add("ok", cmd_ok, "accept a result or approve a plan")
    sp.add_argument("id")
    sp = add("stop", cmd_stop, "stop a task's running sessions")
    sp.add_argument("id")
    sp = add("pause", cmd_pause, "no new launches")
    sp.add_argument("reason", nargs="*")
    add("resume", cmd_resume, "allow launches again")
    sp = add("web", cmd_web, "Fox Board + scheduler loop")
    sp.add_argument("--port", type=int)
    sp.add_argument("--no-tick", action="store_true")
    sp = add("chat", cmd_chat, "start the Fox interface session")
    sp.add_argument("--rc", action="store_true", help="enable Remote Control (phone)")
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    args = build_parser().parse_args(argv)
    try:
        rc = args.fn(args)
    except FoxError as exc:
        print(f"fox: {exc}", file=sys.stderr)
        watchdog.log_cli_error(str(args.cmd), str(exc))
        return 1
    except Exception as exc:  # never a silent exit 1: say what failed, and let the watchdog see it
        print(f"fox: internal error: {type(exc).__name__}: {exc}", file=sys.stderr)
        watchdog.log_cli_error(str(args.cmd), f"internal error: {type(exc).__name__}: {exc}")
        return 1
    return rc if isinstance(rc, int) else 0
