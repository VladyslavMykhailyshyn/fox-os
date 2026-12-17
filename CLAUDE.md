# Fox OS (Fox Lite)

Personal, project-agnostic agent system on Claude Code. Design: `docs/DESIGN.md`. Runbook: `docs/START.md`.

- System code and instructions only. Project data lives in each project's `.fox/`. Never put project content here.
- `foxos/`: Python 3.10, pydantic v2, pyyaml, stdlib only otherwise. Entry: `python fox.py <cmd>`.
- Tests: `python -m pytest -q` (isolated FOX_HOME, dry runner, real git in temp dirs). Lint: `ruff check foxos plugins/fox/hooks tests`.
- Local, gitignored: `projects.yaml`, `config.local.yaml`, `state/` (sessions registry, lock, pause flag).
- Agent instructions: `plugins/fox/agents/*.md` and `plugins/fox/skills/`, written in STE (ASD-STE100 style). Owner-facing text is Ukrainian.
- The guard hook `plugins/fox/hooks/guard.py` must stay a no-op for sessions not in `state/sessions.json`.
- Bash heredocs in this environment can eat backslashes. Edit files with backslashes (regex, Windows paths) through the Edit/Write tools.
- Fox-system research, reports and shared agent files go in `docs/research/` or `plugins/fox/`. A project `.fox/` holds only project context: `project.yaml`, `notes.md`, `backlog.md`, tasks, plans, and reports about that project.
- Work or employer projects are out of scope.
- Before you copy a third-party skill or tool into this repo: read the full `SKILL.md` and every script, pin an exact commit SHA or version, check the license, and reject network calls, secret reads and permission or hook edits that the item does not need. Record source, SHA and review note in `docs/research/tools-adopted.md`. Install nothing outside this repo.
