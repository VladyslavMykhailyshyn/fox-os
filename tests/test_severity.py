"""must/should/nit severity of rework texts: lint modes, counted round 3 log and report, should follow-ups."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from foxos import board, cli, flow, severity
from foxos.config import FoxError, state_dir
from foxos.store import Store
from test_results import TWO, add, at_step, lint_lines

MUST = "must: app.py:3 - total ignores transfers - add them\n  evidence: `pytest -k total` -> AssertionError"


def set_rework_format(home: Path, fmt: str) -> None:
    (home / "config.yaml").write_text(f"runner: dry\nmax_parallel: 8\nrework_format: {fmt}\n", encoding="utf-8")


def rework(text: str, lane: str = "qa", rebase: bool = False) -> tuple[object, list[str]]:
    at_step("DEMO-1", "verify")
    return flow.rework_checked(Store(), "DEMO-1", lane, text, rebase=rebase)


def rework_log() -> list[dict]:
    path = state_dir() / severity.LOG
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def test_parse_levels_and_continuation_lines() -> None:
    text = "- must: a.py:1 - bad\n  evidence: `x`\n**should**: docs missing\nnit: rename\nplain prose"
    found = severity.parse(text)
    assert [f["sev"] for f in found] == ["must", "should", "nit"]
    assert "evidence" in found[0]["text"] and found[1]["text"] == "docs missing"
    assert severity.counts(text) == {"must": 1, "should": 1, "nit": 1}


@pytest.mark.parametrize("evidence", ["`pytest -k x` -> failed", "backend/app.py:212", "case TC-DEMO-1-2", "Expected 409, Actual 200"])
def test_lint_accepts_each_kind_of_evidence(evidence: str) -> None:
    assert severity.lint(f"must: old Work is deleted silently\n  evidence: {evidence}") == []


def test_lint_refuses_text_without_must_or_evidence() -> None:
    assert "No must issue with evidence" in severity.lint("should: docs missing\nnit: rename")[0]
    assert "no evidence" in severity.lint("must: it is wrong")[0]
    assert severity.lint("fix the total") != []


def test_warn_is_default_accepts_and_logs(home: Path) -> None:
    add(TWO % "true")
    task, warnings = rework("D2 fails: expected two legs, got one")
    assert task.round == 1 and task.lanes == {"developer": "todo"}
    assert warnings and "No must issue" in warnings[0]
    line = [x for x in lint_lines() if x["mode"] == "rework"][0]
    assert line["format"] == "warn" and line["lane"] == "qa"


def test_off_skips_check_and_log(home: Path) -> None:
    set_rework_format(home, "off")
    add(TWO % "true")
    _, warnings = rework("D2 fails: expected two legs, got one")
    assert warnings == [] and lint_lines() == [] and rework_log() == []


def test_strict_refuses_without_must_and_keeps_round(home: Path) -> None:
    set_rework_format(home, "strict")
    add(TWO % "true")
    with pytest.raises(FoxError) as err:
        rework("should: API.md misses the 409\nnit: rename tmp")
    assert "No must issue with evidence" in str(err.value)
    task = Store().get("DEMO-1")
    assert task.round == 0 and task.step == "verify"  # a should/nit text opens no round
    _, warnings = rework(MUST)
    assert warnings == [] and Store().get("DEMO-1").round == 1


def test_strict_refuses_must_without_evidence(home: Path) -> None:
    set_rework_format(home, "strict")
    add(TWO % "true")
    with pytest.raises(FoxError) as err:
        rework("must: it is wrong")
    assert "no evidence" in str(err.value)


def test_strict_exempts_rebase_bounce_and_old_tasks(home: Path) -> None:
    set_rework_format(home, "strict")
    add(TWO % "true")
    at_step("DEMO-1", "release")
    task, warnings = flow.rework_checked(Store(), "DEMO-1", "release", "conflict in routes.py, not additive", rebase=True)
    assert warnings == [] and task.free_rounds == 1
    store = Store()
    old = store.get("DEMO-1")
    old.sections["Done when"] = "- old one\n- old two\n"
    store.save(old)
    _, warnings = rework("D2 fails: expected two legs, got one")
    assert warnings  # legacy task: warned, not refused


def test_rework_log_counts_levels_and_free_bounces(home: Path) -> None:
    add(TWO % "true")
    rework(MUST + "\nshould: docs\nnit: name")
    at_step("DEMO-1", "release")
    flow.rework_checked(Store(), "DEMO-1", "release", "rebase conflict", rebase=True)
    first, second = rework_log()
    assert (first["must"], first["should"], first["nit"], first["ok"], first["free"], first["counted"]) == (1, 1, 1, True, False, 1)
    assert second["free"] is True and second["counted"] == 1


def test_report_trigger_needs_two_tasks_at_counted_round_3(home: Path) -> None:
    add(TWO % "true")
    assert "Повернень за 14 дн.: 0" in severity.report()[0]
    for n in range(1, 4):
        rework(f"must: app.py:{n} - bad {n}\n  evidence: `pytest` -> failed {n}")
    out = "\n".join(severity.report())
    assert "раунду 3: 1 (DEMO-1)" in out and "Тригер арбітра не спрацював" in out  # one task is not enough
    add(TWO % "true")
    store = Store()
    at_step("DEMO-2", "verify")
    for n in range(1, 4):
        at_step("DEMO-2", "verify")
        flow.rework_checked(store, "DEMO-2", "qa", f"must: app.py:{n} - other {n}\n  evidence: `pytest` -> failed {n}")
    out = "\n".join(severity.report())
    assert "раунду 3: 2 (DEMO-1, DEMO-2)" in out and "СПРАЦЮВАВ" in out


def test_report_ignores_rebase_bounces_for_round_3(home: Path) -> None:
    add(TWO % "true")
    rework(MUST)
    for _ in range(3):
        at_step("DEMO-1", "release")
        flow.rework_checked(Store(), "DEMO-1", "release", "rebase conflict", rebase=True)
    assert "раунду 3: 0" in "\n".join(severity.report())


def test_report_share_of_proven_must(home: Path) -> None:
    add(TWO % "true")
    rework(MUST)
    rework("D2 fails: expected two legs, got one")
    out = "\n".join(severity.report())
    assert "1 з 2 (50%)" in out and "ще ні" in out


def test_should_items_from_result_deduplicated(home: Path) -> None:
    add(TWO % "true")
    store = Store()
    task = store.get("DEMO-1")
    task.append("Result", "### verify/qa · round 1 · now\n\nVerdict: PASS\nshould: API.md misses 409\nnit: rename")
    task.append("Result", "### verify/reviewer · round 1 · now\n\nshould:  api.md misses 409\nshould: log the retry")
    store.save(task)
    assert severity.should_items(Store().get("DEMO-1")) == ["API.md misses 409", "log the retry"]


def test_add_followup_creates_fix_of_task_once(home: Path) -> None:
    add(TWO % "true")
    store = Store()
    task = store.get("DEMO-1")
    task.append("Result", "### verify/qa · round 1 · now\n\nshould: API.md misses 409\nshould: log the retry")
    store.save(task)
    created = flow.add_followup(Store(), "DEMO-1")
    assert created.fix_of == "DEMO-1" and created.role == "developer"
    done_when = Store().get(created.id).section("Done when")
    assert "[D1] API.md misses 409" in done_when and "[D2] log the retry" in done_when
    assert "should follow-up created" in Store().get("DEMO-1").section("Notes")
    with pytest.raises(FoxError):
        flow.add_followup(Store(), "DEMO-1")


def test_add_followup_needs_should_items(home: Path) -> None:
    add(TWO % "true")
    with pytest.raises(FoxError):
        flow.add_followup(Store(), "DEMO-1")


def test_board_snapshot_and_action(home: Path) -> None:
    add(TWO % "true")
    store = Store()
    task = store.get("DEMO-1")
    task.append("Result", "### verify/qa · round 1 · now\n\nshould: log the retry")
    store.save(task)
    snap = [t for t in board.snapshot(None)["tasks"] if t["id"] == "DEMO-1"][0]
    assert snap["should"] == ["log the retry"]
    assert "created" in board.act("followup", "DEMO-1", "")
    with pytest.raises(FoxError):
        board.act("followup", "DEMO-1", "")


def test_cli_rework_prints_warning_and_round_report(home: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    add(TWO % "true")
    at_step("DEMO-1", "verify")
    monkeypatch.setenv("FOX_LANE", "qa")
    assert cli.main(["rework", "DEMO-1", "D2", "fails"]) == 0
    assert "WARNING: the rework does not match the severity format" in capsys.readouterr().out
    assert cli.main(["round-report", "--days", "7"]) == 0
    assert "Повернень за 7 дн.: 1" in capsys.readouterr().out
