# Fox OS: instructions for coding agents (Codex and others)

Fox OS is a small task system for coding agents. Start with `README.md`, section "Using another agent (Codex and others)".

- Run Fox with `python fox.py <command>` (`python fox.py --help`). Design: `docs/DESIGN.md`.
- Role files are in `plugins/fox/agents/*.md`. Shared contract of every worker: `plugins/fox/skills/task-protocol/SKILL.md`. Other skills are folders in `plugins/fox/skills/`.
- Tests: `python -m pytest -q`. Lint: `ruff check foxos plugins/fox/hooks tests`.
- Fox system research goes to `docs/research/` (optional). Project data lives in each project's `.fox/`, never here.

Safety rules:
- Never write secrets (tokens, keys, passwords) into files or commits. Use environment variables.
- Ask the owner before anything that costs money or starts a paid service.
- Never edit the agent's own permission or sandbox settings, or the owner's PATH or global config.
- Do not push or deploy unless your role is `release` and the project's `ship:` policy allows it.
- Stage files by name. Never `git add -A`.
