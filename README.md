# Fox OS

License: MIT (see `LICENSE`). Third-party skills under `plugins/fox/skills` keep their own licenses (a `LICENSE` file next to each skill).
Fox OS (also called "Fox Lite") is a small agent system on top of Claude Code. You keep tasks for many projects. Fox starts background Claude Code sessions with roles (developer, QA, reviewer, release, and more) and shows the work on a local web board.

The owner-facing text (the board, the reports, `fox test-report`) is in Ukrainian. Agent instructions and this README are in English.

## Requirements

- Python 3.10 or newer. Dependencies: `pydantic` and `pyyaml` only (`requirements.txt`).
- `git`.
- Claude Code (`claude` on PATH) with background sessions (`claude --bg`, `claude agents`). Tested with Claude Code 2.1.x. For another agent see "Using another agent (Codex and others)".
- Optional: `gh` (GitHub CLI), only for projects that ship through pull requests.
- Operating system: developed and tested on Windows 11 (Git Bash). The code has Windows-specific parts (`foxos/winproc.py`, toast notifications) and a POSIX launcher (`bin/fox`). It is NOT verified on macOS or Linux. Expect to fix small problems there.

## Install by giving this to your agent

Give this file to Claude Code and say: "Install Fox OS by following the README." The steps below are written for the agent. Run each step. Check the result. Do not skip the safety rules at the end.

1. Clone and enter the repo. Use any folder you own.

   ```bash
   git clone https://github.com/VladyslavMykhailyshyn/fox-os.git fox-os
   cd fox-os
   ```

2. Create a virtual environment and install the dependencies.

   ```bash
   python -m venv .venv
   # Windows (Git Bash):  .venv/Scripts/python -m pip install -r requirements.txt pytest ruff
   # macOS / Linux:       .venv/bin/python -m pip install -r requirements.txt pytest ruff
   ```

   `fox.py` switches to `.venv` by itself when the current Python has no `pydantic`.

3. Create the local config files from the examples. Both are gitignored. Do not put secrets in them.

   ```bash
   cp projects.yaml.example projects.yaml
   cp config.local.yaml.example config.local.yaml
   ```

   `config.local.yaml.example` sets `runner: dry`. In this mode Fox only logs the `claude` commands and starts nothing. Keep it for the first run.

4. Edit `projects.yaml`. Remove the `demo` example entry, or point `path` to a real git repo (absolute path, forward slashes). The easier way is step 5.

5. Register your first project. The folder must be a git repo.

   ```bash
   python fox.py init /absolute/path/to/your/project --key myproj --prefix MYP --about "One line about it"
   ```

   This creates `.fox/project.yaml`, `.fox/notes.md` and `.fox/tasks/` in the project, and adds the project to `projects.yaml`. Then edit `/absolute/path/to/your/project/.fox/project.yaml`. Set `test:` (the test command), `ship:` (`none`, `push-main`, `pr-automerge` or `deploy-cmd`), `deny:` (command fragments that agents must never run) and `owner_only:`. The default `ship: none` is safe. Details: `docs/DESIGN.md`, section 4.

6. Check the registry and the CLI.

   ```bash
   python fox.py --help
   python fox.py projects
   ```

7. Smoke test, no real agent starts (needs `runner: dry`). Use your project key.

   ```bash
   python fox.py add myproj <<'EOF'
   - title: Smoke task
     role: developer
     area: cli
     goal: Print hello.
     done_when:
       - "prints hello"
   EOF
   python fox.py board
   python fox.py tick
   python fox.py board
   ```

   Expected: the task appears as `MYP-1 todo`, then `tick` prints `MYP-1 qa (cases): started ... dry-run`, and the board shows `qa:doing`. Cancel it with `python fox.py cancel MYP-1`.

8. Start the board and the scheduler. Keep it running.

   ```bash
   python fox.py web
   ```

   Open http://127.0.0.1:4777 (it listens on localhost only). Use `--port N` to change the port and `--no-tick` for the board without the scheduler.

9. Run the tests and the linter.

   ```bash
   python -m pytest -q
   ruff check foxos plugins/fox/hooks tests
   ```

   Tests use an isolated `FOX_HOME`, the dry runner and temporary git repos. They do not touch your projects. Expected: all pass (one skip).

10. Go live. Only after the owner says yes: remove `runner: dry` from `config.local.yaml` (the default is `bg`). Make sure `claude --version` works and that you started `claude` once in the project folder and accepted the trust prompt. Then talk to Fox with `python fox.py chat` (add `--rc` for Remote Control) or add tasks with `fox add`.

You do not need to install the plugin by hand. Fox passes `--plugin-dir plugins/fox` to every session it starts, so the agents (`fox:developer`, `fox:qa`, ...) and the skills load from this repo. `.claude-plugin/marketplace.json` lists the same plugin, if you want to add this repo as a Claude Code plugin marketplace yourself.

## Using another agent (Codex and others)

Fox OS is built for Claude Code. This section says what works with another agent. It comes from reading the code and the Codex docs; no real Codex run was made. "Not verified" means exactly that.

| Feature | Claude Code | Other agent (Codex or similar) |
|---|---|---|
| Task files, board, `fox add/show/ok/answer/result/done`, flow, git worktrees, tests | Works | Works. Plain Python and git, no agent code. Needs only `python fox.py ...` |
| Role prompts `plugins/fox/agents/*.md`, skills, `task-protocol` | Loaded by `--agent fox:<role>` and `--plugin-dir` | Plain Markdown. The agent must read them itself. `runner: cmd` puts their paths at the top of the prompt. The `model:`, `tools:` and `skills:` lines in the frontmatter are ignored. Read-only roles (researcher, reviewer) lose the tool limit, so the prompt must be obeyed |
| Start a worker | `runner: bg` runs `claude --bg` | `runner: cmd` with `runner_cmd:` (see below). Replaceable by hand: run the prompt from `state/prompts/<task>-<lane>.md` yourself |
| Guard hook `guard.py` | Automatic (PreToolUse and Stop hooks from `hooks.json`) | Not automatic. Codex documents hooks with a similar JSON protocol (`PreToolUse` deny, `Stop` block), but `guard.py` matches Claude tool names and its payload. Not verified; do not rely on it. Without it nothing stops a worker from pushing or writing outside its worktree |
| Live session list, stuck detection, auto-recovery, `fox stop` | Uses `claude agents`, `claude stop`, `claude logs` | Missing with `runner: cmd`. Lanes stay `doing` until the agent calls `fox done`. Stop the process yourself, then `python fox.py run <id> --restart` |
| Per-lane models (`models:` in config) | Passed as `--model` | Ignored. Put the model flag in `runner_cmd` |
| `fox chat` (owner interface, `fox:fox` agent) | Works | Not available. Talk to the agent directly and let it run `python fox.py` commands |
| Remote Control, `--rc` | Works | Missing |

### Facts about Codex (checked on the OpenAI docs on 2026-12-17)

- `codex exec "<prompt>"` runs without the TUI; with no argument it reads the prompt from stdin. Default sandbox is read-only; `--sandbox workspace-write` allows edits. `--full-auto` is no longer supported. `-o/--output-last-message <path>` and `--json` exist. Source: https://learn.chatgpt.com/docs/non-interactive-mode (redirect target of https://developers.openai.com/codex/noninteractive).
- Codex reads `AGENTS.md` from the Git root down to the current directory (32 KiB limit by default). Source: https://learn.chatgpt.com/docs/agent-configuration/agents-md. This repo has an `AGENTS.md`.
- Codex has hooks (`PreToolUse`, `Stop`, config in `hooks.json` or `config.toml`; hooks must be trusted first). Source: https://learn.chatgpt.com/docs/hooks.
- Not verified: Codex subagents or custom agent files (the docs page I tried returned 404), MCP, whether `workspace-write` lets the worker write to the Fox worktrees and `state/` outside the project root, and any Windows behaviour.

### Procedure for an agent that is not Claude Code

1. Follow "Install by giving this to your agent", steps 1 to 9, as written. They need no Claude Code, except that `claude` is not needed while `runner: dry`.
2. Read `AGENTS.md`, `docs/DESIGN.md`, `plugins/fox/skills/task-protocol/SKILL.md`.
3. Choose a mode in `config.local.yaml`:
   - Manual: keep `runner: dry`. `python fox.py tick` records the launch in `state/launches.jsonl` and starts nothing. You, the agent, act as each lane: read the role file `plugins/fox/agents/<lane>.md`, work in the worktree that the prompt names, and report with the `fox result` and `fox done` commands that `task-protocol` describes.
   - Semi-automatic: set `runner: cmd` and `runner_cmd:` as a list. Placeholders: `{prompt}` (full text), `{prompt_file}`, `{cwd}` (project root), `{task_id}`, `{lane}`, `{role_file}`. The command must start the agent and return at once; Fox starts it detached and writes its output to `state/prompts/runner.log`. Example, not verified: `runner_cmd: ["codex", "exec", "--sandbox", "workspace-write", "{prompt}"]`. Add a model flag here if you want one.
4. Run `python fox.py add ...` and `python fox.py tick`. Check `python fox.py board`.
5. Watch for lanes that stay `doing`. There is no stuck detection in `cmd` mode: check the process, then `python fox.py run <id> --restart`.
6. Keep the safety rules below. They bind you even when the guard hook does not run: no push or deploy unless your role is `release`, no writes outside your worktree and `.fox/out`, no reading hidden QA tests.

## Short command `fox`

`bin/fox` (POSIX) and `bin/fox.cmd` (Windows) call `fox.py` with the `.venv` Python. Add the `bin` folder to PATH if you want `fox ...` instead of `python fox.py ...`. This is optional. Changing PATH is the owner's decision.

## Add a project

```bash
python fox.py init /path/to/project --key key --prefix KEY --about "text"
# then edit /path/to/project/.fox/project.yaml
python fox.py add key < tasks.yaml      # YAML list of tasks on stdin
python fox.py board key
```

Useful commands: `board`, `show <id>`, `ok <id>` (accept a result), `answer <id> "text"`, `stop <id>`, `pause` / `resume`, `projects`. The full list: `python fox.py --help`.

## Architecture map

| Path | What it is |
|---|---|
| `fox.py` | Entry point. Switches to `.venv` if dependencies are missing. |
| `foxos/` | Python package: CLI (`cli.py`), scheduler (`sched.py`), task flow (`flow.py`), task store (`store.py`), board server (`board.py`, `board.html`, `static/`), watchdog, test runner, config. |
| `plugins/fox/agents/` | Role prompts: fox (owner interface), manager, developer, qa, reviewer, release, researcher, thinker, writer, designer, devops, seo. |
| `plugins/fox/skills/` | Shared skills. `task-protocol` is the contract of every worker. Some skills are adapted third-party skills; each has its LICENSE file. |
| `plugins/fox/hooks/` | `guard.py`: hard limits for Fox worker sessions. |
| `config.yaml` | Defaults. Override in `config.local.yaml`. |
| `docs/` | `DESIGN.md` (design), `START.md` (original runbook, partly specific to the author's machine), `research/` (author's research notes). |
| `tests/` | pytest suite. |
| `<project>/.fox/` | Per-project data: `project.yaml`, `notes.md`, tasks, plans, reports. Lives in the project, not here. |

Local and gitignored: `projects.yaml`, `config.local.yaml`, `state/` (session registry, lock, pause flag), `.venv/`.

## Troubleshooting

- Bash heredocs on Windows can eat backslashes. Write files that contain backslashes (regex, Windows paths) with a file editor tool, not with `cat <<EOF`. Use forward slashes in paths.
- `fox ask` on Python 3.10: put the options before the text, or the text before them, but not options between the id and the text. `fox ask ID --lane L "text"` fails with `unrecognized arguments`. Use `fox ask ID "text" --lane L` or `fox ask --lane L ID "text"`.
- A session stays `blocked` or idle for a long time: look with `claude agents` and `fox board` (lines with `!`). Fox stops its own stale `blocked` sessions, and sessions listed as `idle` without progress for `idle_grace_minutes` (20, 0 = off), by itself (after `blocked_grace_minutes`, before a relaunch, and for closed tasks after `closed_session_cleanup_minutes`) and recovers stuck lanes (`stuck_recoveries`). Manual stop stays as a fallback: `claude stop <id>` (or `fox stop <task-id>`), then `fox tick`.
- `claude CLI not found`: put `claude` on PATH or set `claude_path:` in `config.local.yaml`. On Windows, Fox resolves npm `.cmd` shims to the real binary.
- `pydantic and pyyaml are missing`: redo step 2.
- Restart `fox web` any time (Ctrl+C, run again). Worker sessions and all state live outside that process. Use `fox pause` first if you want no launches in between.
- Why a task waits: `state/wait-log.jsonl`. Failed worker commands: `state/cli-errors.jsonl`.

## Safety notes for the agent that installs this

- Ask the owner before anything that costs money or starts a paid service. Real agent sessions (`runner: bg`) use the owner's Claude quota.
- Secrets go only into environment variables. Never write tokens, keys or passwords into `projects.yaml`, `config.local.yaml`, `.fox/` files or commits.
- Never edit Claude Code permission settings (`settings.json`, `settings.local.json`, allow lists) and never change the owner's PATH or global config without asking.
- Do not register employer or client projects unless the owner says so.
- The guard hook (`plugins/fox/hooks/guard.py`) limits only sessions that Fox started and recorded in `state/sessions.json`. For all other Claude Code sessions it does nothing. It blocks actions such as `git push` from workers, and the `deny:` fragments of the project. Do not weaken it.
- Fox never pushes or deploys by itself. Only the `release` role ships, by the project's `ship:` policy. Keep `ship: none` until the owner chooses otherwise.
- Docs under `docs/` (especially `START.md` and `docs/research/`) describe the author's own machine, paths and projects. Treat them as examples, not as instructions for your machine.
