"""runner: cmd starts any agent CLI from a command template."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from foxos import flow, sched
from foxos.config import FoxError
from foxos.store import Store


def add_task() -> None:
    text = "- {title: Cmd task, role: developer, goal: Change the app in some way., done_when: [x], area: cli, qa: false}\n"
    flow.add_tasks(Store(), "demo", flow.parse_new_tasks(yaml.safe_load(text)))


def set_cfg(home: Path, extra: str) -> None:
    (home / "config.yaml").write_text("runner: cmd\nmax_parallel: 8\n" + extra, encoding="utf-8")


def test_cmd_runner_expands_placeholders_and_writes_prompt(home: Path) -> None:
    set_cfg(home, 'runner_cmd: ["agent", "--cd", "{cwd}", "--file", "{prompt_file}", "{task_id}", "{lane}"]\n')
    add_task()
    seen: list[list[str]] = []
    sched.tick(runner=lambda cmd, cwd: seen.append(cmd) or "cmd pid 1", live=None)
    assert seen, "the runner was not called"
    cmd = seen[0]
    assert cmd[0] == "agent" and cmd[-2].startswith("DEMO-")
    prompt = Path(cmd[cmd.index("--file") + 1]).read_text(encoding="utf-8")
    assert "Your role file:" in prompt and "task-protocol" in prompt and "Fox task DEMO-" in prompt


def test_cmd_runner_needs_runner_cmd(home: Path) -> None:
    set_cfg(home, "")
    add_task()
    msgs = sched.tick(runner=lambda cmd, cwd: "x", live=None)
    assert any("runner_cmd" in m for m in msgs)


def test_run_cmd_starts_process(home: Path, tmp_path: Path) -> None:
    out = sched.run_cmd([sys.executable, "-c", "pass"], tmp_path)
    assert out.startswith("cmd pid ")


def test_runner_from_config_picks_cmd() -> None:
    assert sched.runner_from_config({"runner": "cmd"}) is sched.run_cmd
    with pytest.raises(FoxError):
        sched.build_cmd_command(None, None, "developer", "developer", "p", {})  # type: ignore[arg-type]


def test_prompt_placeholder_holds_full_text(home: Path) -> None:
    set_cfg(home, 'runner_cmd: ["agent", "{prompt}"]\n')
    add_task()
    seen: list[list[str]] = []
    sched.tick(runner=lambda cmd, cwd: seen.append(cmd) or "x", live=None)
    assert "Fox task DEMO-" in seen[0][1] and "Your role file:" in seen[0][1]
