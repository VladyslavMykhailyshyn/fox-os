"""Done-when ids, result template per lane mode, lint (off|warn|strict), marks, score, gates."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from foxos import cli, flow, results, sched
from foxos.checks import done_checks
from foxos.config import FoxError, state_dir
from foxos.store import Store, load_task_file
from test_flow import add

TWO = """
- title: Show total with transfers
  role: developer
  goal: The CLI prints the total travel time including transfers.
  done_when: ["`routecalc 60 90` prints `Total: 180 min`", "`pytest` passes with no skipped tests"]
  qa: %s
"""
DOC = """
- title: Write the routing note
  role: writer
  goal: A short note explains how the routing works.
  done_when: ["The note exists in .fox/out", "The note names two examples"]
"""
GOOD_AUTHOR = """Summary: done [verified]
Branch: fox/DEMO-1
Verified: pytest -> 4 passed [verified]
Done when:
D1: pass - `routecalc 60 90` -> Total: 180 min
D2: pass - `pytest` -> 12 passed, 0 skipped
Decisions: none
"""


def set_format(home: Path, fmt: str) -> None:
    (home / "config.yaml").write_text(f"runner: dry\nmax_parallel: 8\nresult_format: {fmt}\n", encoding="utf-8")


def at_step(task_id: str, step: str) -> None:
    store = Store()
    task = store.get(task_id)
    flow.enter_step(task, step)
    store.save(task)


def lint_lines() -> list[dict]:
    path = state_dir() / "result-lint.jsonl"
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def test_add_writes_d_ids_and_reads_old_format(home: Path) -> None:
    add(TWO % "false")
    task = Store().get("DEMO-1")
    assert "- [D1] `routecalc" in task.section("Done when") and "- [D2] `pytest`" in task.section("Done when")
    assert results.done_items(task)[1][0] == "D2" and not results.legacy(task)
    # an old file: no ids; the file text stays, ids come at read time
    task.sections["Done when"] = "- first thing\n- second thing\n- [D5] fixed id\n- fourth\n"
    ids = [d for d, _ in results.done_items(task)]
    assert ids == ["D1", "D2", "D5", "D3"]
    task.sections["Done when"] = "- first thing\n- second thing\n"
    assert results.legacy(task) and [d for d, _ in results.done_items(task)] == ["D1", "D2"]


def test_add_keeps_given_id_text_clean(home: Path) -> None:
    assert results.format_items(["[D9] already numbered", "plain"]) == "- [D1] already numbered\n- [D2] plain\n"


@pytest.mark.parametrize("step,lane,must", [
    ("author", "developer", ["Summary:", "Branch:", "Verified:", "Done when:", "D1:", "D2:", "Decisions:"]),
    ("verify", "reviewer", ["Verdict: APPROVE|CHANGES", "Issues:", "Commands:", "Done when:", "D1:", "D2:"]),
    ("release", "release", ["Live:", "Commit:", "Verified live:", "Not verified:", "Owner checks:", "Rollback:", "D1:", "D2:"]),
])
def test_template_per_mode(home: Path, step: str, lane: str, must: list[str]) -> None:
    add(TWO % "false")
    at_step("DEMO-1", step)
    task = Store().get("DEMO-1")
    text = results.template(task, lane, flow.lane_mode(task, lane))
    for item in must:
        assert item in text


def test_template_qa_modes(home: Path) -> None:
    add(TWO % "true")
    store = Store()
    task = store.get("DEMO-1")
    assert flow.lane_mode(task, "qa") == "cases"
    assert "Covers:" in results.template(task, "qa", "cases")
    at_step("DEMO-1", "author")
    task = Store().get("DEMO-1")
    assert "Automated:" in results.template(task, "qa", "tests")
    at_step("DEMO-1", "verify")
    task = Store().get("DEMO-1")
    text = results.template(task, "qa", "verify")
    assert "Verdict: PASS|FAIL" in text and "Failed cases:" in text and "Screenshots:" in text and "D2:" in text
    # with hidden QA the reviewer does not mark the D items
    assert "Done when" not in results.template(task, "reviewer", "review")


def test_template_document_task(home: Path) -> None:
    add(DOC)
    task = Store().get("DEMO-1")
    text = results.template(task, "writer", "author")
    assert "Deliverables:" in text and "Branch:" not in text


def test_template_option_prints_without_saving(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    add(TWO % "false")
    assert cli.main(["result", "DEMO-1", "--lane", "developer", "--template"]) in (0, None)
    out = capsys.readouterr().out
    assert "D1: pass|fail|not-verified" in out and "Result" not in Store().get("DEMO-1").section("Result")


def test_warn_saves_and_logs(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    add(TWO % "false")
    store = Store()
    task, warnings = flow.add_result_checked(store, "DEMO-1", "developer", "Everything done. [verified]")
    assert any("missing key `Summary`" in w for w in warnings) and any("D1" in w for w in warnings)
    assert "Everything done" in Store().get("DEMO-1").section("Result")
    line = lint_lines()[-1]
    assert line["task"] == "DEMO-1" and line["format"] == "warn" and line["issues"]


def test_cli_result_warns_but_saves(home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    add(TWO % "false")
    monkeypatch.setattr(cli, "read_stdin", lambda: "short text")
    cli.main(["result", "DEMO-1", "--lane", "developer"])
    out = capsys.readouterr().out
    assert "result saved" in out and "WARNING" in out and "--template" in out


def test_good_result_has_no_warning_and_no_log(home: Path) -> None:
    add(TWO % "false")
    _, warnings = flow.add_result_checked(Store(), "DEMO-1", "developer", GOOD_AUTHOR)
    assert warnings == [] and lint_lines() == []


def test_strict_names_missing_key_and_d_id(home: Path) -> None:
    set_format(home, "strict")
    add(TWO % "false")
    text = "Summary: x\nBranch: b\nVerified: v\nDecisions: none\nDone when:\nD1: pass - `routecalc` printed the total\n"
    with pytest.raises(FoxError) as err:
        flow.add_result_checked(Store(), "DEMO-1", "developer", text)
    assert "missing line for D2" in str(err.value) and "--template" in str(err.value)
    with pytest.raises(FoxError) as err:
        flow.add_result_checked(Store(), "DEMO-1", "developer", "Summary: only\n")
    assert "missing key `Branch`" in str(err.value) and "missing key `Decisions`" in str(err.value)
    assert Store().get("DEMO-1").section("Result") == ""
    flow.add_result_checked(Store(), "DEMO-1", "developer", GOOD_AUTHOR)


def test_strict_only_warns_for_old_task(home: Path) -> None:
    set_format(home, "strict")
    add(TWO % "false")
    store = Store()
    task = store.get("DEMO-1")
    task.sections["Done when"] = "- old item one\n- old item two\n"
    store.save(task)
    _, warnings = flow.add_result_checked(Store(), "DEMO-1", "developer", "just text")
    assert warnings and "Result" in Store().get("DEMO-1").sections and "just text" in Store().get("DEMO-1").section("Result")


def test_off_skips_all_checks(home: Path) -> None:
    set_format(home, "off")
    add(TWO % "false")
    _, warnings = flow.add_result_checked(Store(), "DEMO-1", "developer", "x")
    assert warnings == [] and lint_lines() == [] and Store().get("DEMO-1").criteria == {}
    assert "<your result in STE, with [verified]/[assumed] marks>" in prompt_for("DEMO-1", "developer")


def test_unknown_format_means_warn(home: Path) -> None:
    set_format(home, "banana")
    assert results.result_format({"result_format": "banana"}) == "warn"


def test_short_evidence_and_size_limit(home: Path) -> None:
    add(TWO % "false")
    text = GOOD_AUTHOR.replace("D1: pass - `routecalc 60 90` -> Total: 180 min", "D1: pass - ok")
    _, warnings = flow.add_result_checked(Store(), "DEMO-1", "developer", text)
    assert any("D1: evidence is shorter" in w for w in warnings)
    _, warnings = flow.add_result_checked(Store(), "DEMO-1", "developer", GOOD_AUTHOR + "x" * 6100)
    assert any("limit 6000" in w for w in warnings)


def test_deliverables_must_exist(home: Path, project_dir: Path) -> None:
    add(DOC)
    (project_dir / ".fox" / "out").mkdir(exist_ok=True)
    (project_dir / ".fox" / "out" / "DEMO-1-note.md").write_text("n", encoding="utf-8")
    base = "Summary: s\nVerified: v [verified]\nDecisions: none\nDone when:\nD1: pass - the note file exists in out\nD2: pass - the note has two examples\n"
    _, warnings = flow.add_result_checked(Store(), "DEMO-1", "writer", base + "Deliverables: `.fox/out/DEMO-1-note.md`\n")
    assert warnings == []
    _, warnings = flow.add_result_checked(Store(), "DEMO-1", "writer", base + "Deliverables: `.fox/out/missing.md`\n")
    assert any("deliverable does not exist: .fox/out/missing.md" in w for w in warnings)


def test_cases_must_cover_every_d(home: Path) -> None:
    add(TWO % "true")
    _, warnings = flow.add_result_checked(Store(), "DEMO-1", "qa", "Cases: TC-1-1 total\nCovers: D1 by TC-1-1\n")
    assert warnings == ["`Covers` does not name D2"]


def prompt_for(task_id: str, lane: str) -> str:
    store = Store()
    task = store.get(task_id)
    proj = store.project_of(task_id)
    return sched.build_prompt(proj, task, lane, flow.lane_mode(task, lane), None, None, "")


def test_prompt_has_template(home: Path) -> None:
    add(TWO % "false")
    text = prompt_for("DEMO-1", "developer")
    assert "Summary: <" in text and "D1: pass|fail|not-verified" in text and "D2: pass|fail|not-verified" in text


def verify_result(verdict: str, d1: str = "pass", d2: str = "pass") -> str:
    return (f"Verdict: {verdict}\nDone when:\nD1: {d1} - `routecalc 60 90` -> Total: 180 min\n"
            f"D2: {d2} - `pytest` -> 12 passed\nFailed cases: none\nScreenshots: none\n")


def test_marks_by_lane(home: Path) -> None:
    add(TWO % "true")
    store = Store()
    at_step("DEMO-1", "author")
    flow.add_result_checked(store, "DEMO-1", "developer", GOOD_AUTHOR)
    cols = Store().get("DEMO-1").criteria["D1"]
    assert list(cols) == ["claim"]  # an author result sets neither verify nor release
    at_step("DEMO-1", "verify")
    flow.add_result_checked(store, "DEMO-1", "qa", verify_result("PASS", d2="fail"))
    task = Store().get("DEMO-1")
    assert task.criteria["D1"]["verify"]["s"] == "pass" and task.criteria["D2"]["verify"]["s"] == "fail"
    assert "release" not in task.criteria["D1"]
    at_step("DEMO-1", "release")
    rel = ("Live: yes\nCommit: abc\nVerified live: GET /x -> 200\nNot verified: none\nOwner checks: none\nRollback: revert\n"
           "Done when:\nD1: pass - GET https://x/api -> 200 with two legs\nD2: not-verified - only on prod. Owner check: open the page\n")
    flow.add_result_checked(store, "DEMO-1", "release", rel)
    task = Store().get("DEMO-1")
    assert task.criteria["D1"]["release"]["s"] == "pass" and task.criteria["D2"]["release"]["s"] == "not-verified"


def test_reviewer_marks_verify_only_without_hidden_qa(home: Path) -> None:
    add(TWO % "false")
    at_step("DEMO-1", "verify")
    text = verify_result("APPROVE").replace("Failed cases: none\nScreenshots: none\n", "Issues: none\nCommands: pytest -> ok\n")
    flow.add_result_checked(Store(), "DEMO-1", "reviewer", text)
    assert Store().get("DEMO-1").criteria["D1"]["verify"]["s"] == "pass"


def test_score_on_snapshot_and_board_line(home: Path) -> None:
    from foxos import board

    add(TWO % "false")
    assert board.snapshot(None)["tasks"][0]["score"]["total"] == 2
    assert results.score_text(Store().get("DEMO-1")) == ""
    flow.add_result_checked(Store(), "DEMO-1", "developer", GOOD_AUTHOR.replace("D2: pass", "D2: fail"))
    task = Store().get("DEMO-1")
    s = board.snapshot(None)["tasks"][0]["score"]
    assert (s["passed"], s["total"], s["level"]) == (1, 2, "claim")
    assert cli.fmt_task_line(task).endswith("[1/2]")


def test_score_prefers_release_over_verify(home: Path) -> None:
    add(TWO % "true")
    task = Store().get("DEMO-1")
    task.criteria = {"D1": {"verify": {"s": "pass", "ev": "e" * 12}, "release": {"s": "fail", "ev": "e" * 12}},
                     "D2": {"verify": {"s": "pass", "ev": "e" * 12}}}
    s = results.score(task)
    assert (s["passed"], s["level"]) == (1, "release")


def finish_result(task_id: str, lane: str, text: str) -> None:
    flow.add_result_checked(Store(), task_id, lane, text)


def test_strict_done_gates(home: Path) -> None:
    set_format(home, "strict")
    add(TWO % "true")
    store = Store()
    at_step("DEMO-1", "verify")
    finish_result("DEMO-1", "qa", verify_result("FAIL", d2="fail"))
    with pytest.raises(FoxError) as err:
        flow.done(store, "DEMO-1", "qa", done_checks(store.project_of("DEMO-1")))
    assert "Verdict: FAIL" in str(err.value) and "D2 is fail" in str(err.value)
    flow.rework(store, "DEMO-1", "qa", "D2 fails: expected two legs, got one")
    # release: not-verified without Owner check is refused
    at_step("DEMO-1", "release")
    rel = ("Live: yes\nCommit: abc\nVerified live: GET /x -> 200\nNot verified: the button\nOwner checks: none\nRollback: revert\n"
           "Done when:\nD1: pass - GET https://x/api -> 200 with two legs\nD2: not-verified - only on prod, nobody checked it\n")
    finish_result("DEMO-1", "release", rel)
    with pytest.raises(FoxError) as err:
        flow.done(store, "DEMO-1", "release")
    assert "D2 is not-verified without an `Owner check:` line" in str(err.value)
    finish_result("DEMO-1", "release", rel.replace("nobody checked it", "Owner check: open the page"))
    assert flow.done(store, "DEMO-1", "release").status == "check"


def test_strict_rework_refuses_pass(home: Path) -> None:
    set_format(home, "strict")
    add(TWO % "true")
    at_step("DEMO-1", "verify")
    finish_result("DEMO-1", "qa", verify_result("PASS"))
    with pytest.raises(FoxError) as err:
        flow.rework(Store(), "DEMO-1", "qa", "please change it")
    assert "Verdict: PASS" in str(err.value) and Store().get("DEMO-1").step == "verify"


def test_warn_done_adds_check_block_not_error(home: Path) -> None:
    add(TWO % "true")
    at_step("DEMO-1", "verify")
    finish_result("DEMO-1", "qa", verify_result("FAIL", d1="fail"))
    store = Store()
    task = flow.done(store, "DEMO-1", "qa")
    assert "fox check" in task.section("Result") and "Verdict: FAIL" in task.section("Result")


def test_old_task_done_gate_only_warns_in_strict(home: Path) -> None:
    set_format(home, "strict")
    add(TWO % "true")
    store = Store()
    task = store.get("DEMO-1")
    task.sections["Done when"] = "- old one\n- old two\n"
    store.save(task)
    at_step("DEMO-1", "verify")
    finish_result("DEMO-1", "qa", "Verdict: FAIL\nbroken")
    assert flow.done(Store(), "DEMO-1", "qa").lanes["qa"] == "done"


def test_rework_resets_verify_and_release_marks(home: Path) -> None:
    add(TWO % "true")
    at_step("DEMO-1", "author")
    flow.add_result_checked(Store(), "DEMO-1", "developer", GOOD_AUTHOR)
    at_step("DEMO-1", "verify")
    finish_result("DEMO-1", "qa", verify_result("FAIL", d2="fail"))
    assert "verify" in Store().get("DEMO-1").criteria["D1"]
    flow.rework(Store(), "DEMO-1", "qa", "D2 fails: expected two legs, got one")
    task = Store().get("DEMO-1")
    assert list(task.criteria["D1"]) == ["claim"]
    assert results.score(task)["level"] == "claim"


def test_criteria_survive_file_roundtrip(home: Path, project_dir: Path) -> None:
    add(TWO % "false")
    finish_result("DEMO-1", "developer", GOOD_AUTHOR)
    loaded = load_task_file(project_dir / ".fox" / "tasks" / "DEMO-1.md")
    assert loaded.criteria["D2"]["claim"]["s"] == "pass"
    assert "criteria" in yaml.safe_load((project_dir / ".fox" / "tasks" / "DEMO-1.md").read_text(encoding="utf-8").split("---")[1])
