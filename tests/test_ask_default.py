"""`fox ask` with a default answer, project autonomy levels, `fox correct`, `fox ask-report`."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from foxos import asking, board, cli, flow, sched, watchdog
from foxos.config import FoxError, load_config, load_projects
from foxos.store import Store, now

LATER = dt.datetime.now() + dt.timedelta(hours=2)


def set_level(home: Path, level: int | None, extra: str = "") -> None:
    text = "runner: dry\nmax_parallel: 8\n" + (f"project_autonomy:\n  demo: {level}\n" if level else "") + extra
    (home / "config.yaml").write_text(text, encoding="utf-8")


def make_task(lane_state: str = "doing", role: str = "developer") -> str:
    task = flow.add_tasks(Store(), "demo", flow.parse_new_tasks([{
        "title": "Rounding task", "role": role, "goal": "Round the price of each leg.", "done_when": ["x"], "qa": False}]))[0]
    store = Store()
    fresh = store.get(task.id)
    fresh.lanes = {role: lane_state}
    store.save(fresh)
    return task.id


def ask(task_id: str, text: str = "Round each leg or only the total?", cls: str = "choice", lane: str = "developer",
        default: str | None = "Round each leg", undo: str | None = "Change round_leg() in rounding.py") -> tuple:
    return flow.ask_checked(Store(), task_id, lane, text, default, undo, cls)


# ---------------------------------------------------------------- old behavior

def test_ask_without_default_is_unchanged(home: Path) -> None:
    set_level(home, 3)  # even at level 3: no default, no change
    tid = make_task()
    task, mode = flow.ask_checked(Store(), tid, "developer", "Which colour?")
    assert mode == "plain" and task.status == "check" and task.check == "question"
    assert task.questions == [] and task.lanes == {"developer": "todo"}
    notes = task.section("Notes")
    assert notes.count("QUESTION from developer: Which colour?") == 1 and "DEFAULT" not in notes
    assert flow.ask(Store(), make_task(), "developer", "Another?").check == "question"  # old call shape still works
    answered = flow.answer(Store(), tid, "Blue")
    assert answered.check is None and answered.status == "todo" and "ANSWER from owner: Blue" in answered.section("Notes")
    assert asking.read_log() == []


def test_default_needs_undo_and_class(home: Path) -> None:
    tid = make_task()
    with pytest.raises(FoxError, match="--undo"):
        ask(tid, undo=None)
    with pytest.raises(FoxError, match="--class"):
        ask(tid, cls="")
    with pytest.raises(FoxError, match="--class"):
        ask(tid, cls="whatever")
    assert Store().get(tid).check is None  # nothing was saved


def test_level_1_default_only_a_suggestion(home: Path) -> None:
    tid = make_task()  # no autonomy anywhere
    task, mode = ask(tid)
    assert mode == "block" and task.check == "question" and task.lanes == {"developer": "todo"}
    q = task.questions[0]
    assert q["state"] == "open" and q["due"] is None and q["default"] == "Round each leg"
    assert "DEFAULT (offered; nothing applies by itself): Round each leg" in task.section("Notes")
    assert flow.apply_due_defaults(Store(), LATER) == []
    assert Store().get(tid).check == "question"


# ---------------------------------------------------------------- levels

def test_level_2_choice_answered_by_timer(home: Path) -> None:
    set_level(home, 2)
    tid = make_task()
    task, mode = ask(tid)
    q = task.questions[0]
    assert mode == "timeout" and task.check == "question" and q["due"]
    assert flow.apply_due_defaults(Store(), dt.datetime.now()) == []  # not due yet
    assert Store().get(tid).check == "question"
    msgs = flow.apply_due_defaults(Store(), LATER)
    assert msgs and "default accepted for Q1" in msgs[0]
    after = Store().get(tid)
    assert after.check is None and after.status == "todo" and after.lanes == {"developer": "todo"}
    assert after.questions[0]["state"] == "defaulted"
    assert f"ANSWER from fox (default Q1, owner silent {load_config()['ask_default_minutes']} min): Round each leg" in after.section("Notes")
    assert [r["event"] for r in asking.read_log()] == ["asked", "defaulted"]
    assert flow.apply_due_defaults(Store(), LATER) == []  # once


def test_level_2_scope_waits_level_3_scope_times_out(home: Path) -> None:
    set_level(home, 2)
    assert ask(make_task(), cls="scope")[1] == "block"
    set_level(home, 3)
    task, mode = ask(make_task(), cls="scope")
    assert mode == "timeout" and task.check == "question" and task.questions[0]["due"]


def test_level_3_choice_continues_now(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    set_level(home, 3)
    tid = make_task()
    task, mode = ask(tid)
    assert mode == "auto" and task.status == "doing" and task.check is None and task.lanes == {"developer": "doing"}
    assert task.questions[0]["state"] == "continued"
    assert "DECISION from developer (Q1, default used): Round each leg or only the total? => Round each leg. Undo:" in task.section("Notes")
    assert [r["event"] for r in asking.read_log()] == ["asked", "continued"]
    tid2 = make_task()
    assert cli.main(["ask", tid2, "Pick a name for the helper?", "--lane", "developer", "--default", "round_leg",
                     "--undo", "rename it", "--class", "choice"]) == 0
    assert capsys.readouterr().out.startswith("CONTINUE:")


def test_cli_prints_stop_first_word_when_waiting(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tid = make_task()
    assert cli.main(["ask", tid, "Pick a name?", "--lane", "developer", "--default", "x1", "--undo", "rename", "--class", "choice"]) == 0
    assert capsys.readouterr().out.startswith("STOP:")
    assert cli.main(["ask", make_task(), "plain question", "--lane", "developer"]) == 0
    assert "question sent to the owner. Stop now; you will be restarted" in capsys.readouterr().out


@pytest.mark.parametrize("cls", asking.HARD)
def test_hard_classes_never_continue(home: Path, cls: str) -> None:
    set_level(home, 3)
    task, mode = ask(make_task(), text="Which way do we go here?", cls=cls)
    assert mode == "block" and task.check == "question" and task.questions[0]["state"] == "open"
    assert flow.apply_due_defaults(Store(), LATER) == []
    assert Store().get(task.id).check == "question"


@pytest.mark.parametrize("text,expected", [
    ("Use the real payment API or a stub?", "money"),
    ("Where do we keep the API key?", "secrets"),
    ("Потрібен пароль до бази", "secrets"),
    ("Delete the old table or keep it?", "destructive"),
    ("Видалити стару фічу?", "destructive"),
    ("Is the auth check on this route enough?", "security"),
    ("Which licence do we use?", "legal"),
    ("Publish the page now or later?", "publish"),
    ("Skip the flaky tests for now?", "gate"),
    ("Disable the lint hook?", "gate"),
    ("Does the bot need admin permission on the repo?", "access"),
    ("Потрібен доступ до сервера", "access"),
])
def test_tripwire_raises_the_class(home: Path, text: str, expected: str) -> None:
    set_level(home, 3)
    task, mode = ask(make_task(), text=text, cls="choice")
    q = task.questions[0]
    assert mode == "block" and q["cls"] == expected and q["asked_cls"] == "choice"


@pytest.mark.parametrize("text", [
    "Round each leg or only the total?", "Name the helper round_leg or leg_round?", "Use a list or a tuple here?",
    "Put the author name in the footer?", "Add the column to the left or right side?",
])
def test_tripwire_leaves_neutral_text(text: str) -> None:
    assert asking.tripwire(text, "left", "move it") is None


def test_tripwire_scans_default_and_undo(home: Path) -> None:
    set_level(home, 3)
    task, mode = ask(make_task(), default="Skip the tests", undo="rerun them")
    assert mode == "block" and task.questions[0]["cls"] == "gate"
    task, mode = ask(make_task(), undo="drop table items")
    assert mode == "block" and task.questions[0]["cls"] == "destructive"


def test_access_approval_is_not_an_answer(home: Path) -> None:
    """A permission prompt or an access approval never closes a question: only `fox answer` or the timer does."""
    set_level(home, 3)
    tid = make_task()
    task, mode = ask(tid, text="May I get access to the staging server?", cls="choice")
    assert mode == "block" and task.questions[0]["cls"] == "access"
    flow.note(Store(), tid, "access granted")  # an owner note is not an answer
    assert Store().get(tid).check == "question" and Store().get(tid).questions[0]["state"] == "open"
    assert flow.apply_due_defaults(Store(), LATER) == []


def test_release_lane_blocks_before_pushed(home: Path) -> None:
    set_level(home, 3)
    tid = make_task()
    store = Store()
    t = store.get(tid)
    t.step, t.lanes = "release", {"release": "doing"}
    store.save(t)
    assert ask(tid, lane="release")[1] == "block"
    t = Store().get(tid)
    t.lanes, t.check, t.status = {"release": "doing"}, None, "doing"
    t.pushed = now()
    Store().save(t)
    assert ask(tid, lane="release", cls="scope")[1] == "block"
    assert ask(tid, lane="release", cls="choice")[1] == "auto"


def test_fourth_automatic_decision_blocks(home: Path) -> None:
    set_level(home, 3)
    tid = make_task()
    for i in range(3):
        assert ask(tid, text=f"Name number {i}?")[1] == "auto"
    task, mode = ask(tid, text="Name number 4?")
    assert mode == "block" and task.check == "question"
    assert [r["reason"] for r in asking.read_log() if r["event"] == "asked"][-1] == "limit of automatic decisions per task"


def test_autonomy_sources_only_lower(home: Path, project_dir: Path) -> None:
    store = Store()
    tid = make_task()
    task = store.get(tid)
    proj = store.project("demo")
    cfg = load_config()
    assert asking.autonomy_of(proj, cfg, task) == 1
    set_level(home, 3)
    assert asking.autonomy_of(proj, load_config(), task) == 3
    task.autonomy = 1
    assert asking.autonomy_of(proj, load_config(), task) == 1  # task lowers
    task.autonomy = 3
    set_level(home, 1)
    assert asking.autonomy_of(proj, load_config(), task) == 1  # task never raises
    manifest = project_dir / ".fox" / "project.yaml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "autonomy: 3\n", encoding="utf-8")
    set_level(home, 2)
    assert asking.autonomy_of(load_projects()["demo"], load_config(), task) == 2  # lower of manifest and config
    set_level(home, None)
    assert asking.autonomy_of(load_projects()["demo"], load_config(), task) == 3  # manifest alone switches it on
    set_level(home, None, "project_autonomy:\n  demo: banana\n")
    assert asking.autonomy_of(load_projects()["demo"], load_config(), task) == 1  # unreadable = safe level


def test_new_task_autonomy_field(home: Path) -> None:
    task = flow.add_tasks(Store(), "demo", flow.parse_new_tasks([{
        "title": "Touches payments", "role": "developer", "goal": "Change the payment flow.", "done_when": ["x"], "autonomy": 1}]))[0]
    assert Store().get(task.id).autonomy == 1
    with pytest.raises(FoxError):
        flow.parse_new_tasks([{"title": "Bad level", "role": "developer", "goal": "Change the flow now.", "done_when": ["x"], "autonomy": 4}])


# ---------------------------------------------------------------- answer, timer, scheduler

def test_owner_answer_before_the_timer(home: Path) -> None:
    set_level(home, 2)
    tid = make_task()
    ask(tid)
    task = flow.answer(Store(), tid, "Round the total")
    assert task.questions[0]["state"] == "answered" and task.check is None
    assert "ANSWER from owner (Q1): Round the total" in task.section("Notes")
    assert flow.apply_due_defaults(Store(), LATER) == []
    with pytest.raises(FoxError, match="no open question"):
        flow.answer(Store(), tid, "again")
    assert [r["event"] for r in asking.read_log()] == ["asked", "answered"]


def test_two_questions_stay_until_both_close(home: Path) -> None:
    set_level(home, 2, "check_autoclose_days: 7\n")
    tid = flow.add_tasks(Store(), "demo", flow.parse_new_tasks([{
        "title": "Two lanes ask", "role": "developer", "goal": "Do the thing with two lanes.", "done_when": ["x"], "qa": True}]))[0].id
    store = Store()
    t = store.get(tid)
    t.step, t.lanes = "author", {"developer": "doing", "qa": "doing"}
    store.save(t)
    ask(tid, text="First question?", lane="developer")
    ask(tid, text="Second question?", lane="qa", cls="scope")  # scope waits at level 2
    task = flow.answer(Store(), tid, "ok first", q=1)
    assert task.check == "question" and [q["n"] for q in asking.open_entries(task)] == [2]
    with pytest.raises(FoxError, match="no open question Q1"):
        flow.answer(Store(), tid, "x", q=1)
    assert flow.answer(Store(), tid, "ok second").check is None


def test_tick_applies_due_default_and_relaunches(home: Path) -> None:
    set_level(home, 2)
    tid = make_task("todo")
    ask(tid)
    store = Store()
    t = store.get(tid)
    t.questions[0]["due"] = (dt.datetime.now() - dt.timedelta(minutes=1)).replace(microsecond=0).isoformat()
    store.save(t)
    msgs = sched.tick(Store())
    assert any("default accepted for Q1" in m for m in msgs) and any("started" in m for m in msgs)
    assert Store().get(tid).questions[0]["state"] == "defaulted"


def test_timer_runs_while_paused(home: Path) -> None:
    set_level(home, 2)
    tid = make_task("todo")
    ask(tid)
    store = Store()
    t = store.get(tid)
    t.questions[0]["due"] = "2000-01-01T00:00:00"
    store.save(t)
    sched.set_paused(True, "test")
    try:
        msgs = sched.tick(Store())
    finally:
        sched.set_paused(False)
    assert any("default accepted" in m for m in msgs) and not any("started" in m for m in msgs)
    assert Store().get(tid).status == "todo"


def test_watchdog_ignores_timer_questions(home: Path) -> None:
    set_level(home, 2)
    timer, block = make_task(), make_task()
    ask(timer)
    ask(block, cls="scope")  # waits at level 2
    cfg = {**load_config(), "question_stale_minutes": 0}
    found = watchdog.find_stuck(Store().tasks(), cfg, {}, [], at=dt.datetime.now() + dt.timedelta(minutes=5))
    assert timer not in found
    assert [f["kind"] for f in found[block]] == ["question"]


def test_old_task_file_without_new_fields_loads(home: Path) -> None:
    tid = make_task()
    path = Store().task_path(tid)
    text = path.read_text(encoding="utf-8")
    stripped = "\n".join(ln for ln in text.splitlines() if not ln.startswith(("questions:", "autonomy:")))
    path.write_text(stripped + "\n", encoding="utf-8")
    task = Store().get(tid)
    assert task.questions == [] and task.autonomy is None


# ---------------------------------------------------------------- correct

def decided(home: Path, step: str = "author") -> str:
    set_level(home, 3)
    tid = make_task()
    assert ask(tid)[1] == "auto"
    store = Store()
    t = store.get(tid)
    t.step = step  # type: ignore[assignment]
    t.lanes = {"developer": "doing"} if step == "author" else {"reviewer": "doing"}
    store.save(t)
    return tid


def test_correct_before_push_goes_back_to_work(home: Path) -> None:
    tid = decided(home)
    res = flow.correct(Store(), tid, 1, "Round only the total")
    assert res.fix is None
    task = Store().get(tid)
    assert task.questions[0]["state"] == "corrected" and task.lanes == {"developer": "todo"}
    assert "ANSWER from owner (correction of Q1): Round only the total" in task.section("Notes")
    assert [r["event"] for r in asking.read_log()][-1] == "corrected"
    with pytest.raises(FoxError, match="not an automatic decision"):
        flow.correct(Store(), tid, 1, "again")


def test_correct_in_verify_is_a_free_round(home: Path) -> None:
    tid = decided(home, "verify")
    before = Store().get(tid)
    res = flow.correct(Store(), tid, 1, "Round only the total")
    task = res.task
    assert task.step == "author" and task.lanes == {"developer": "todo"}
    assert task.round == before.round + 1 and task.free_rounds == before.free_rounds + 1
    assert "must: the owner corrects the default of Q1" in task.section("Result")


def test_correct_after_push_creates_fix_task(home: Path) -> None:
    tid = decided(home, "release")
    store = Store()
    t = store.get(tid)
    t.pushed = now()
    store.save(t)
    res = flow.correct(Store(), tid, 1, "Round only the total")
    assert res.fix is not None and res.fix.fix_of == tid and res.stop is None
    assert "Round only the total" in res.fix.section("Done when") and "Round each leg" in res.fix.section("Goal")
    assert Store().get(tid).questions[0]["fix"] == res.fix.id
    done = decided(home)
    store = Store()
    d = store.get(done)
    d.status, d.lanes, d.resolution = "done", {}, "accepted"
    store.save(d)
    assert flow.correct(Store(), done, 1, "Other").fix is not None  # closed task: fix task too


def test_correct_refuses_open_or_missing(home: Path) -> None:
    set_level(home, 2)
    tid = make_task()
    ask(tid)
    with pytest.raises(FoxError, match="not an automatic decision"):
        flow.correct(Store(), tid, 1, "x")
    with pytest.raises(FoxError, match="not an automatic decision"):
        flow.correct(Store(), tid, 9, "x")
    with pytest.raises(FoxError, match="say what you want"):
        flow.correct(Store(), tid, 1, "  ")


def test_cli_correct_and_answer_q(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tid = decided(home)
    assert cli.main(["correct", tid, "Q1", "Round", "the", "total"]) == 0
    assert "correction saved" in capsys.readouterr().out
    assert cli.main(["answer", tid, "x", "--q", "3"]) == 1


# ---------------------------------------------------------------- board and report

def test_board_snapshot_and_actions(home: Path) -> None:
    set_level(home, 2)
    tid = make_task()
    ask(tid)
    state = board.snapshot(None)
    q = state["tasks"][0]["questions"][0]
    assert q["state"] == "open" and q["default"] == "Round each leg" and q["due"]
    assert "answer saved" in board.act("answer", f"{tid}#1", "Round each leg")
    assert Store().get(tid).questions[0]["state"] == "answered"
    set_level(home, 3)
    other = make_task()
    ask(other)
    assert Store().get(other).questions[0]["state"] == "continued"
    assert "correction saved" in board.act("correct", f"{other}#1", "Round the total")
    with pytest.raises(FoxError, match="which decision"):
        board.act("correct", other, "x")


def test_board_page_has_the_default_ui() -> None:
    html = (Path(board.__file__).parent / "board.html").read_text(encoding="utf-8")
    assert "Лишити так" in html and "Прийнято за замовчуванням" in html and "Fox.act('correct'" in html


def test_ask_report(home: Path) -> None:
    assert "0" in asking.report()[0]
    set_level(home, 3)
    for _ in range(2):
        ask(make_task())
    tid = make_task()
    ask(tid)
    flow.correct(Store(), tid, 1, "Other way")
    ask(make_task(), cls="money")
    text = "\n".join(asking.report())
    assert "Питань з дефолтом за 14 дн.: 4" in text and "Продовжено само: 3" in text
    assert "Виправлено тобою: 1 з 3" in text and "Жорстких класів, що продовжились самі: 0" in text
    rows = [json.loads(x) for x in (home / "state" / "ask-log.jsonl").read_text(encoding="utf-8").splitlines()]
    with (home / "state" / "ask-log.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({**rows[0], "event": "continued", "cls": "money"}) + "\n")
    assert "УВАГА: жорсткий клас" in "\n".join(asking.report())


# ---------------------------------------------------------------- prompt

def test_prompt_mentions_default_only_above_level_1(home: Path) -> None:
    def prompt() -> str:
        store = Store()
        return sched.build_prompt(store.project("demo"), store.get(tid), "developer", "author", None, None, "")

    tid = make_task()
    assert "--default" not in prompt()
    set_level(home, 2)
    assert "--default" in prompt() and "CONTINUE" in prompt()
