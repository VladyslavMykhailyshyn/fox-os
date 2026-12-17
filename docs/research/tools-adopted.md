# Tools adopted into Fox

Rule (T-160): before a third-party skill or tool enters this repo, read the full source, pin an exact commit SHA, check the license, and reject network calls, secret reads and permission or hook edits that the item does not need. Install nothing outside this repo.

Review date: 2026-12-17. Reviewer: direct Claude session (batches 1-4 of the owner's tool review plan). Source clones were shallow, in a temporary folder outside the repo, and read as plain text. No source script was run.

Common result for all items below: no network call, no secret read, no permission, hook or settings edit in any copied file. Each copied `SKILL.md` has a header comment with source URL, SHA and license, and a "Fox adaptation" block that overrides the original text where Fox works differently. The original body is unchanged, except for the removals named in the notes.

| ID | Skill (repo path) | Source repo | Commit SHA | License | Used by |
|---|---|---|---|---|---|
| T-163 | `plugins/fox/skills/systematic-debugging/` | obra/superpowers `skills/systematic-debugging/SKILL.md` | 522986dabe61efd8bee711a6ffe30df679cf6195 | MIT | developer, qa |
| T-164 | `plugins/fox/skills/verification-before-completion/` | obra/superpowers `skills/verification-before-completion/SKILL.md` | 522986dabe61efd8bee711a6ffe30df679cf6195 | MIT | developer, qa, reviewer |
| T-165 | `plugins/fox/skills/requesting-code-review/`, `receiving-code-review/` | obra/superpowers `skills/requesting-code-review/SKILL.md`, `skills/receiving-code-review/SKILL.md` | 522986dabe61efd8bee711a6ffe30df679cf6195 | MIT | reviewer (requesting), developer (receiving) |
| T-166 | `plugins/fox/skills/webapp-testing/` | anthropics/skills `skills/webapp-testing/SKILL.md`, `scripts/with_server.py` | c82f95bc9d46711013adb11f692bcd915f559ce0 | Apache-2.0 | qa; developer on demand |
| T-167 | `plugins/fox/skills/frontend-design/` | anthropics/skills `skills/frontend-design/SKILL.md` | c82f95bc9d46711013adb11f692bcd915f559ce0 | Apache-2.0 | designer; developer on demand |
| T-168 | `plugins/fox/skills/silent-failure-hunter/`, `pr-test-analyzer/` | anthropics/claude-plugins-official `plugins/pr-review-toolkit/agents/{silent-failure-hunter,pr-test-analyzer}.md` | 03ee161f621d745fa84a4b88e935cebdbf446fd3 | Apache-2.0 | reviewer, qa (on demand) |
| T-169 | idea only, no file copied | anthropics/claude-plugins-official `plugins/code-review/commands/code-review.md` | 03ee161f621d745fa84a4b88e935cebdbf446fd3 | Apache-2.0 | reviewer (one rule) |

## Review notes

- **T-163 systematic-debugging.** Prose only. The text refers to 3 supporting files and 2 `superpowers:*` skills that are not copied. Adaptation block maps them. The example shell snippet in the text prints only SET/UNSET for secrets: kept, and the adaptation forbids printing secret values. Supporting file `find-polluter.sh` and `condition-based-waiting-example.ts` were not copied and not needed.
- **T-164 verification-before-completion.** Prose only.
- **T-165 requesting/receiving-code-review.** Prose only. The requesting skill tells the agent to dispatch a `general-purpose` subagent with a template (`code-reviewer.md`, read, not copied). That does not fit Fox lanes, so the adaptation block forbids it and keeps only the context list and the severity mapping (Critical/Important = must, Minor = nit). Wired into `reviewer` because the plan asked for it; its value there is small. Candidate to drop if reviewer prompts grow too long.
- **T-166 webapp-testing.** `scripts/with_server.py` read in full (about 110 lines, stdlib only: `subprocess`, `socket`, `argparse`). It opens only a local TCP connection to `localhost:<port>`, no outbound network, no env or secret reads. Risk: it starts the `--server` string with `shell=True`, so the command can do anything, and the Fox guard does not see shell inside a script. It pipes server output without reading it, so a noisy server can block. The adaptation block limits use to the task worktree, project start commands, localhost, and notes both quirks. The 3 files in `examples/` were read and not copied (they write to `/mnt/user-data/outputs`, which is not our layout). Playwright for Python and browsers are not installed. Owner step if wanted: see `owner-checklist.md`.
- **T-167 frontend-design.** Prose only. Overlaps with `ui-ux-pro-max`: the adaptation block says the task wins and `ui-ux-pro-max` supplies palettes and fonts. Frontmatter of `designer` preloads it (about 9 KB).
- **T-168 silent-failure-hunter, pr-test-analyzer.** Converted from subagent definitions to checklist skills (new `name` and `description`, `model` and `color` removed). Project-specific lines from the source repo (Sentry error IDs, `logError`, `logForDebugging`, `logEvent`, `constants/errorIds.ts`) were removed from the silent-failure-hunter body. Other agents of that plugin were not copied (not approved).
- **T-169 code-review recipe.** No file copied and the plugin is not installed. Source read. One rule added to `reviewer.md`: report only high-signal must issues, skip pre-existing and linter-findable issues, re-check each must issue before reporting. The plan text said "confidence threshold 80". That number is not in this commit of the source (the recipe uses a separate validation step instead), so the rule uses the validation step. `manager.md` was not changed: the manager does not review.

## Not adopted in this batch

- T-097 ripgrep: system install, owner step.
- T-059 Telegram: needs owner account and token, owner step.
- T-190..T-216 (orchestration code in `foxos/`): batch 9 of the plan, separate Fox tasks with tests. T-207 (heartbeat hook) skipped: it touches the guard hook and needs its own review.
