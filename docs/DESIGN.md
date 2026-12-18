# Fox Lite — design

**Date:** 2026-12-10
**Goal:** one person, one Windows machine, many personal projects. The owner gives input and looks at the final live result. Agents do everything between: plan, build, review, merge, deploy, verify.
**Scope:** personal projects only. Employer and client projects are out of scope and never registered.
**Reference way of working:** my-app.
- Continuous deployment: the agent pushes tested changes to `main` and the host deploys.
- Every change gets a `CHANGES.md` entry.
- The agent verifies on prod and reports honestly what was not verified.
- Checks that cost money (real prod searches) are given to the owner as one-line commands.

Fox generalises this to every project.

## 1. Principles

1. **Input in, live result out.** The owner never merges, reviews diffs or deploys. Corrections arrive as new input.
2. **Claude Code is the platform.** Background sessions, agent view, subagents, plugins, skills, hooks, Remote Control. We write configuration, one script and one local page.
3. **Files are the database.** One Markdown task file per task in the project.
4. **Four statuses:** `todo → doing → check → done`.
5. **Everything ready runs in parallel**, up to the quota.
6. **Fox talks, never works.**

## 2. Pipeline

```text
Owner -> Fox -> manager (background subagent) -> fox add -> DEMO-7 [todo]
   big request? -> plan P-xxx [check: plan] -> owner "ok" -> its tasks start | correction -> manager revises
fox tick -> qa: test cases (code tasks, qa: true)           [doing]
qa cases done -> author ∥ qa: hidden E2E tests, separate worktrees   [doing]
both done -> reviewer ∥ qa: run hidden tests + walk P1 cases (verify)   [doing]
reviewer/qa: rework -> author (soft limit 3 rounds, hard stop at 6) | both done -> release session (repo lock)   [doing]
release: rebase, tests, CHANGES.md, push/merge, watch deploy, verify live -> fox done
                                                          [check: result]  "it is live, look here"
any step blocked: fox ask                                 [check: question]
Owner: silence or "ok" -> [done] (auto after 7 days) | correction -> manager -> new task fix_of: T-xxx
```

- Non-code tasks (researcher, writer, thinker without repo, design spec) skip review and release unless the task says so. The owner reads the deliverable.
- Repos with `ship: none` stop after review with the branch pushed. `check` says where the branch is.

### Plan gate

A request is big if it has 3+ tasks, spans more than one project or repo, touches DB schema, payments, auth or infrastructure, costs money, removes a feature, or needs more than about 3 hours of agent work.

- The manager writes the plan `.fox/plans/P-xxx.md` in the owner's language: what you get, steps, not included, decisions, risks.
- Its tasks carry `plan: P-xxx` and do not start until the owner says "ok".
- Plans never auto-approve.
- Small requests start at once.

## 3. What we reuse vs build

| Need | Use (exists) | Build |
|---|---|---|
| Talk to Fox on PC | `claude --agent fox:fox` in `/path/to/fox-os` | role file |
| Talk to Fox from phone | Remote Control (`--rc`) | — |
| Telegram (optional) | Channels plugin `telegram@claude-plugins-official` | — |
| Turn input into tasks | `manager` as background subagent | role file |
| Run steps | `claude --bg --agent fox:<role>`, cwd = project root | — |
| Live sessions | `claude agents`, `claude logs` | — |
| Roles | plugin subagents | 11 role files (done) |
| Worker contract | plugin skill | `task-protocol` (done) |
| Existing know-how | user skills: `seo-audit`, `ui-ux-pro-max`, `security-review`, ... | — |
| Tasks, scheduling, locks, worktrees | Markdown + git worktree | `fox.py` (Python stdlib) |
| Visual control | — | **Fox Board** (`fox web`), part of MVP |
| Project rules (CD, CHANGES.md, prod limits) | project `CLAUDE.md` and memory, loaded natively | — |

## 4. Layout

Rule: Fox-system research, reports and shared agent files live in `/path/to/fox-os/docs/research/` or `plugins/fox/`. A project `.fox/` holds only project context: `project.yaml`, `notes.md`, `backlog.md`, tasks, plans, and reports about that project.

```text
/path/to/fox-os/                              SYSTEM (git, no project data)
  fox.py                                entry: python /path/to/fox-os/fox.py <cmd>
  bin/fox, bin/fox.cmd                  short wrappers (add /path/to/fox-os/bin to PATH)
  foxos/                                config, store (task files), flow (state machine),
                                        sched (tick, worktrees, launch), checks, board, cli
  plugins/fox/
    agents/  fox manager developer reviewer qa designer seo devops researcher writer thinker release
    skills/  task-protocol/ ste-writing/
    hooks/   hooks.json + guard.py      hard limits for fox sessions (no-op for others)
  tests/                                pytest: flow, guard, cli, board
  config.yaml (defaults)  config.local.yaml + projects.yaml + state/ (local, gitignored)

<project>/                              PROJECT (system writes only into .fox/)
  CLAUDE.md                             project rules (agents read it natively)
  .fox/
    project.yaml                        repos + ship policy + deny list
    tasks/DEMO-7.md                      task files (ids: <PREFIX>-<n>)
    plans/DEMO-P2.md                     plans for big requests
    wt/DEMO-7, DEMO-7-qa, DEMO-7-verify    worktrees made by fox (excluded via .git/info/exclude)
    notes.md                            lessons for agents
    out/                                reports, specs, screenshots, drafts
```

### `.fox/project.yaml`: example for my-app

```yaml
about: Multimodal travel routing startup
repos:
  backend:
    path: travel-mvp-scoring
    target: main
    test: "uv run --python 3.13 ... python -m pytest tests -q"
    ship: push-main            # the host deploys on push
    verify: "host deploy status; docker logs travel_app"
  web:
    path: my-app-web
    target: main
    test: "npm run build && npx vitest run && npx playwright test"
    ship: push-main
    verify: "host deploy status; open https://... and check the changed screen"
owner_only:
  - Real searches on prod (cost). Give the owner a one-line command.
changelog: CHANGES.md          # non-technical Ukrainian entry per change
```

Ship policies: `push-main` | `pr-automerge` | `deploy-cmd` | `none`.

**Why the session cwd is the project root:**
- Claude Code loads the root `CLAUDE.md` and the project's existing auto-memory (my-app has 100+ memory notes) only when the session starts in the project root.
- Starting in a repo subfolder or a Claude-made worktree would lose both.

So fox creates the git worktrees itself and passes the path in the prompt:
- `.fox/wt/<id>` on `fox/<id>`: the author (the reviewer reads it);
- `.fox/wt/<id>-qa` on `fox/<id>-qa`: QA cases and hidden tests;
- `.fox/wt/<id>-verify` on `fox/<id>-verify`: author branch + QA branch, rebuilt when the author or QA branch has new commits (a new round). A relaunch in the same round reuses it, so QA keeps its fixes. Release ships this branch.

New branches start from the newest target state: `origin/<target>` (fox fetches it, at most once a minute per repo), or the local `<target>` when that is ahead (ship `none`). Reason: with `push-main` the release pushes to origin and the local `main` stays behind. The `fox done` test-tamper diff uses the same base. An existing worktree folder is reused. A stale folder at a worktree path (only directly inside `.fox/wt/`) is cleared like this (2026-12-17): a registered worktree goes through `git worktree remove --force`; a folder with only empty folders is removed bottom-up with `os.rmdir` (short retries, read-only reset, symlinks never followed); an unregistered folder with files is never deleted by fox. If the folder stays, the lane is not a launch failure: it stays `todo`, the task keeps `wt_fails` (one per tick, at least 15 s apart) and the next tick retries. After 3 failed ticks the task goes to `check: question` with one note `QUESTION from fox (system problem, not a worker question)` that names the folder and the exact command. `fox answer` resets the counter. Cause seen: a session that ends in the worktree keeps its folder open for a few seconds on Windows; 3 launch tries inside 7 s used up the old 3-attempt limit.

Claude Code blocks writes from background sessions outside a Claude-made worktree. Fox launches every session with `--settings '{"worktree": {"bgIsolation": "none"}}'` to turn that off (owner approved 2026-12-10); the fox guard hook sets the write limits instead (section 6).

## 5. Task file

```markdown
---
id: T-007
title: Route page shows return leg
role: developer
step: author            # cases | author (+ qa tests) | verify | release  (set by fox)
qa: true                # default for code tasks: test cases -> hidden E2E -> verify; false only for typos/docs/pure config
status: todo            # todo | doing | check | done
check: null             # result | question
repo: web
area: src/routes
after: []               # [ID] waits for closed; [ID:pushed] waits for the code on the target branch
priority: 0             # higher starts first (devops counts as 1)
needs: []              # owner prerequisites (env vars, accounts); task is held until `fox ready <id>`
fix_of: null
round: 0
branch: null
session: null
---
## Goal
## Done when        (what is true on the live product)
## Notes            (owner corrections, dated)
## Result           (one block per step: author, review, qa, release)
```

## 6. `fox` CLI

`fox` = `python /path/to/fox-os/fox.py` (or `/path/to/fox-os/bin/fox`). It is the only writer of task files. A global lock file serializes writers.

```text
fox init <folder> --key k --prefix PFX   register a project, create .fox/
fox projects | board [project] [--all] | show <id>
fox add <project>              tasks from YAML on stdin; validated (pydantic); ids assigned
fox plan <project>             plan + its tasks from YAML on stdin; tasks wait for `fox ok <P-id>`
fox tick                       auto-close old checks, reap lost sessions, start ready lanes
fox run <id> [--restart]       tick now; --restart stops and relaunches the task's running lanes
fox result <id> --lane L [--template]   save the lane's Result block (stdin), checked against the template; --template prints it with the D ids
fox done <id> --lane L         lane finished (refused without a result) -> next step when all lanes done
fox rework <id> --lane L       reviewer / qa verify / release -> back to the author (soft limit 3 rounds, hard stop at 6)
fox tested <id> --lane L --check | --result pass|fail   last green full test run per commit tree (REUSE or RUN)
fox test <id> --lane L [--tier fast|full] [--rerun]   run repo tests, <=40 lines, log file, auto-record (REUSE / KNOWN-RED)
fox test-report [project]     owner: numbers from state/test-log.jsonl (REUSE share, minutes per task)
fox ready <id> ["note"]        the owner did the task's `needs`; the task may start
fox pushed <id> --lane release  release: code is on the target branch; frees the repo release lock
fox ask <id> "q" --lane L [--default D --undo U --class C]   -> check: question; `fox answer <id> [--q N] "a"` relaunches. With a default: see "Ask with a default"
fox correct <id> <N> "text"    owner: correct an automatic decision (default) Qn
fox ask-report [project]       owner: decisions taken by default, corrections, pilot thresholds
fox note <id> "text" | ok <id|P-id> | cancel <id|P-id> | stop <id>
fox pause | resume             stop or allow new launches
fox web [--no-tick]            Fox Board on 127.0.0.1:4777 + scheduler loop (every 60 s) + toasts
fox chat [--rc]                start Fox (claude --agent fox:fox), --rc adds Remote Control
```

**Lanes.** Each step has one or two lanes that run in parallel:

| step | lanes |
|---|---|
| cases | qa (test cases) |
| author | author role + qa (hidden tests) |
| verify | reviewer + qa (run hidden tests) |
| release | release |

Without hidden QA (`qa: false`, or role `qa`), `cases` is skipped and only the reviewer verifies. Non-code roles (researcher, writer) have only `author`, then `check`. `thinker` is non-code without `repo` (a design document in `.fox/out`). With `repo` it is a code task: it works in the author lane on its own branch, the reviewer checks the branch, and QA runs unless `qa: false`.

**Launch.** `claude --bg --session-id <uuid> -n "<id> <lane>" --agent fox:<lane> --plugin-dir /path/to/fox-os/plugins/fox --permission-mode auto --settings {env: FOX_*} --allowedTools "Bash(python /path/to/fox-os/fox.py:*)"`, cwd = project root, `ANTHROPIC_API_KEY` removed from the environment. On Windows fox calls the real `claude.exe`, not the npm `.cmd` shim (cmd.exe breaks multi-line prompts).

**Session ids (found 2026-12-10).** `claude --bg` gives the background session its own id. The `--session-id` fox passes is not the id that `claude agents` lists or that hooks receive. Fox therefore records three keys per launch in `state/sessions.json`:
- the fox uuid (task file `sessions:`, registry key, env `FOX_SESSION`);
- `bg`: the short id that `claude --bg` prints (`backgrounded · 46d1578d · APP-17 release`);
- the session name `<id> <lane>` with cwd = project root.

Liveness, cleanup, `fox stop` and the guard hook resolve a session through these keys. Before the fix every lane longer than 10 minutes looked lost, was relaunched (duplicate sessions in one worktree), and the guard hook never matched a background session.

**Hard limits: the guard hook** (`plugins/fox/hooks/guard.py`). Fox records each session id with its task, lane and worktree in `state/sessions.json`. The plugin hook looks the session up, so the rules do not depend on prompts or env:
- `git push`, `gh pr merge`: release only. `git rebase`: release, and lanes that own a branch (author, QA cases/tests) for their own branch only. `git merge`: release, QA verify, and own-branch lanes for their own branch only.
- Own-branch update (needed for release rework "rebase on origin/<target>"): only `git rebase|merge origin/<target>` (or the local `<target>`) and `--continue|--abort|--skip`, and only inside the lane's worktree. The hook follows `cd` and `git -C` from the session cwd. No `--onto`, `--root`, `--exec`, other branches, or the main checkout. `reset` and `cherry-pick` by these lanes are denied outside their worktree. Commands the hook cannot parse (for example `bash -c '...'`) are denied.
- Force push, `+refspec`, `--delete`, `--mirror`: never.
- The author cannot read the QA worktree or branch.
- Edit/Write only inside the lane's worktree or `.fox/out`; never in `/path/to/fox-os`, with one exception: agents may write files inside `/path/to/fox-os/docs/research/` (path normalized, `..` and symlinks resolved, case-insensitive; owner approved 2026-12-17). Everything else in `/path/to/fox-os` stays blocked; outside the project only temp and the project's own auto-memory folder `~/.claude/projects/<key>/memory/`. The rest of `~/.claude` (CLAUDE.md, rules, skills, settings, other projects' memory) loads in every project, employer ones too, so agents never write it (decided 2026-12-11). Limit: this covers the Edit/Write tools; a shell command that writes a file is not path-checked.
- Project `deny:` fragments are blocked for every lane except release.
- Stop hook: a worker that stops before `done | rework | ask` is told to finish (once).

**Reliability.**
- A lane whose session disappeared or finished without `fox done` (after 10 min) is relaunched. After 3 attempts the task goes to `check: question`. A session counts as alive when its id or `bg` id is listed and not finished (`blocked` included, but only for `blocked_grace_minutes`, see Blocked sessions), or when a session with the lane's name in the project root is `working` and started after the lane's last launch.
- No duplicates: fox does not launch a lane while a live session of the same task and lane works (for example after a false "lost", or a launch that reported an error but started).
- `fox done` and `rework` start a tick at once, so the next step does not wait for the loop.
- `fox done` on an author lane runs the test-tamper check: edited or deleted existing tests and new skip markers go into the Result for the reviewer.

## 7. Parallelism and locks

| Rule | Default |
|---|---|
| `max_parallel` sessions | 8, all projects (raise in `config.local.yaml`) |
| Per project | optional `max_parallel:` in `.fox/project.yaml`, or `project_max_parallel: {key: N}` in `config.local.yaml` |
| Overlapping `area` in one repo | one task at a time |
| Release: rebase + test + push | one per repo at a time (lock); the others wait in `todo` |
| Release: deploy watch + live verify | parallel: `fox pushed` frees the lock |
| Review rounds | soft 3 (continues by itself), hard 6 (`review_rounds_hard`: stop with a concrete question; also stops when the same rework text comes twice in a row). (release rebase-conflict bounces do not count, up to `free_rebase_bounces` = 5 per task) |
| `check: result` auto-close | 7 days |
| Usage limit hit | `fox pause`, then resume after reset |

Tasks in `check` never block other work.

**Areas.** `area` is one or more paths (comma or space separated). Two tasks overlap when a path of one equals or contains a path of the other: `backend/apps/workflow` blocks `backend/apps/workflow/files`, not `backend/apps/users`. Tasks without an area overlap only with each other (old rule). Before 2026-12-10 the rule was an exact string match, so nested areas ran together and collided (two migrations in one app).

**Release split (decided 2026-12-10).** Each task already has its own branches and worktrees, so authors, QA and reviewers run in parallel. The bottleneck was the release: one session per repo did rebase, tests, push, then waited for the deploy and the live check, and every other verified task waited. Only rebase + test + push must be serial: each release rebases on the previous push. The release now runs `fox pushed <id> --lane release` right after the push; fox clears the repo lock, and the next release starts while the first one watches its deploy.

**Rebase bounces (decided 2026-12-11, from the my-app time analysis).** Release rebases on `origin/<target>` itself and resolves additive conflicts. A bounce for a conflict it cannot resolve (`fox rework <id> --lane release --rebase`, or a reason that names a rebase or conflict) raises `round` but also `free_rounds`, so it does not count to `review_rounds`. Cap: `free_rebase_bounces` per task (default 5), then bounces count again.

**Test-run record (decided 2026-12-11).** The analysis showed 207 full test runs = 11.5 h, repeated by developer, qa, reviewer and release. `fox tested` stores the last green runs in the task (`green:` tree sha, commit, command, lane, time). `--check` prints `REUSE` when the HEAD tree and the command match a green run, else `RUN`. The tree sha is the content, so an empty rebase keeps it. A dirty worktree always gets `RUN`.

**`fox test` (batch 9c, 2026-12-17).** `foxos/testrun.py`. Runs `test:` (tier `full`, default) or `test_fast:` (tier `fast`) from `project.yaml` in the lane's worktree, through Git Bash (`test_shell: auto|bash|cmd`), with `test_timeout_minutes` (default 20). All output goes to `.fox/out/<id>-test/<lane>-<tier>-<time>.log` (10 newest kept). It prints at most 40 lines: `PASS|FAIL tier= seconds exit= log=`, then on failure up to 15 failure lines (pytest `FAILED|ERROR`, `E   `, vitest `FAIL`, Playwright numbered errors), a count of the rest and the last 5 lines; unknown format: last 30 lines. `fast` gets `FOX_CHANGED` (a file with committed, staged, unstaged and untracked paths), `FOX_BASE`, `FOX_TASK`; it never reads or writes records and may run on a dirty tree. `full` refuses a dirty tree. Records in the task: `green:` gets `tier: full` (an old entry without `tier` counts as full when its `cmd` is the repo `test:`, so `fox tested` and `fox test` share records); new `red:` (tree, lane, time, log, failed test ids; 3 newest). On a tree with a green record `fox test` prints `REUSE` (exit 0); on a tree with a red record it prints `KNOWN-RED` (exit 3) and does not run; `--rerun` forces a run. A failed run whose failed-test list equals an earlier red record is marked `SAME-FAILURES`: this is the known-red mark for tests that fail because of the environment (a missing tool or package), so agents name them and do not chase them. No free arguments (`fox` runs without a permission prompt); the command text comes from `project.yaml`. Every call adds a line to `state/test-log.jsonl` (`at, task, project, lane, mode run|rerun|reuse, tier, tree, result pass|fail|timeout|reuse|known-red, seconds, log, cmd`). `fox test-report` prints the pilot numbers in Ukrainian and the 5 longest commands. Check limits: `task-protocol` section "Check limits" bans the full backend suite for frontend, CSS, text and docs tasks, requires `timeout 300` on long checks (`not-verified: timed out` when exceeded), and allows one wait loop of 2 checks; the manager writes no backend suite into `Done when` of such tasks.
**Rollout and rollback.** Off by default: config key `test_wrapper` (`config.local.yaml`) is a list of project keys or `all`; empty means off. Only for listed projects the prompt line says `Tests: run "fox test ..."`; the role files say to use `fox test` only when the prompt says so, otherwise `fox tested` as before. A project also needs `test:` (and optionally `test_fast:`) in `project.yaml`. Pilot: 20 code tasks of one project with the log. Thresholds to keep it on: full-run minutes per task per round at most 10; REUSE share of reviewer full calls at least 80%; zero returns caused by a regression that the author's full run would have caught. Rollback: remove the project from `test_wrapper` (and `test_fast:` from `project.yaml`); `fox tested` was never changed.

**Done-when ids and result template (batch 9d, 2026-12-17).** `foxos/results.py`. `fox add` writes the items as `- [D1] text`, `- [D2] text`. `done_items(task)` reads old files too: an item without an id gets the next free number at read time, the file is not rewritten; a task with no id at all is "legacy". `fox result` checks the text against a template per lane mode (keys at line start, value or `none`): author code `Summary, Branch, Verified, Done when, Decisions`; author without code `Deliverables` (each path must exist) instead of `Branch`; cases `Cases` (a `TC-` id) and `Covers` (every D); tests `Summary, Automated, Manual, Commands`; reviewer `Verdict, Issues, Commands` and `Done when` when the task has no QA; qa verify `Verdict, Done when, Failed cases, Screenshots`; release `Live, Commit, Verified live, Not verified, Owner checks, Rollback, Done when`. `Done when` needs one line per D: `D1: pass|fail|not-verified - evidence` (evidence at least 10 characters). A result is at most 6000 characters. `fox result --template` prints the template; the launch prompt carries it in place of the free-text placeholder. Marks go into the task file (`criteria:`) by column: author `claim`, qa verify (or the reviewer when the task has no QA) `verify`, release `release`; a rework clears `verify` and `release`. The score is the number of D items whose strongest mark is `pass` (release over verify over claim). The board shows `4/5` with the level (claimed, verified, live) and the checklist; `fox board` ends a task line with `[4/5]`. Not in scope of the design and not done: the owner card with `Live` on top, the `Not verified` list as its own block, the 10 to 200 character check in `fox add` (only in `manager.md`).

**Rollout and rollback (d).** Config key `result_format` (`config.local.yaml`; quote the value, YAML reads a bare `off` as false and Fox accepts that too): `warn` (default) saves every result, prints `WARNING` with the missing keys and writes one line per problem result to `state/result-lint.jsonl` (`at, task, project, lane, mode, step, round, format, issues`); `done` and `rework` with a contradiction (`Verdict: CHANGES|FAIL` with `done`, a `fail` D in verify or release, `not-verified` without `Owner check:` in release, `APPROVE|PASS` with `rework`) go through and add a `fox check` block to the Result. `strict` refuses the result or the command with the list of problems and the template; for a legacy task (no D ids) it only warns. `off` skips every check and the prompt template. Pilot: 2 weeks of `warn` on all projects. Thresholds for `strict` (from the design): at least 90% of results without warnings in the log; at least 95% of release results with every D marked; at most 1 lane stuck by the lint per 50 sessions. Rollback: `result_format: "off"`. The `criteria:` fields stay in the files and do no harm.

**Severity must/should/nit (batch 9b, 2026-12-17).** `foxos/severity.py`. A rework text is lines `must|should|nit: file:line - problem - fix`; an indented `evidence:` line follows a `must` (a command in backticks, `file:line`, a `TC-` id, or `Expected`). Only `must` opens a round: reviewer, qa and release role files define the three levels (by effect: unmet `Done when`, failed P1/P2, regression, security, red build = must; defect outside `Done when`, P3, flaky without P1 effect = should; style = nit), and `should`/`nit` go to the result, not to `fox rework`. Config `rework_format` (`config.local.yaml`): `warn` (default) accepts any text, prints `WARNING` and logs the problem to `state/result-lint.jsonl` (mode `rework`); `strict` refuses a text with no `must:` item with evidence (the round is not opened); `off` skips the check. Exempt in every mode: a rebase bounce (`--rebase`, or a reason that names a rebase) and a task without D ids (legacy: warn only). Compatibility: in `warn` and `off` a text without `must` still counts as a round as before; only `strict` makes the round limit count `must` alone. `review_rounds` 3 (soft), `review_rounds_hard` 6 and the stop on a repeated text are unchanged. The `should:` lines of the Result are read back (not stored): the board card shows `Не блокувало: N` and a button `Зробити задачею`, which calls `flow.add_followup`: one task with `fix_of` and the should items as `Done when`, once per task. The config choice `should_followup: task` (create it by itself) is not built: the owner decides with the button. Every rework adds a line to `state/rework-log.jsonl` (`at, task, project, lane, round, counted, must, should, nit, free, ok`).

**Arbiter trigger (not built).** The arbiter agent (`fox rule`, step `arbiter`) is NOT built. Build it only if 2 or more tasks reach counted round 3 (`round - free_rounds` at least 3) within 14 days. `fox round-report [project] [--days N]` prints that count, the share of reworks with a proven `must:` (advice for `strict`: 90% or more) and the trigger verdict. Rollback of the severity check: `rework_format: "off"`. Pilot: 1 week of `warn`, then `strict` by the owner's decision.

**Ask with a default and autonomy (batch 9a, 2026-12-17).** `foxos/asking.py`. `fox ask <id> "q" --lane L --default D --undo U --class C` lets a worker offer a reversible default. A default needs `--undo` and a class (`choice`, `scope` or a hard class) or `fox ask` refuses. Without `--default` the command is exactly the old one. Autonomy level per project: key `project_autonomy: {<project>: 1|2|3}` in `config.local.yaml`, or `autonomy:` in the project's `project.yaml` (the lower one wins when both exist; absent or unreadable = 1); the optional task field `autonomy:` can only lower it (the manager sets 1 on tasks about schema, payments, auth, infrastructure, secrets, deletion, public release). Level 1 (default, today's behavior): every question waits; the default is shown as a button. Level 2: a `choice` with a default waits `ask_default_minutes` (20), then `flow.apply_due_defaults` (first thing in each `sched.tick`, also while paused) answers `ANSWER from fox (default Qn, owner silent 20 min)` and the lane restarts; a `scope` question waits. Level 3: a `choice` does not block (`CONTINUE:` printed, lane stays `doing`, note `DECISION from <lane> (Qn, default used)`); `scope` uses the timer. **Always waiting, at every level:** hard classes `money`, `secrets`, `destructive`, `security`, `legal`, `publish`, `gate` (weaker check), `access`; the keyword tripwire (EN and UK regexes over question, default and undo; a match raises the class to a hard one, a false match only makes the question wait); the `release` lane before `fox pushed` (after it only `choice`); the 4th automatic decision of one task (`ask_defaults_per_task`, 3). An access approval or a permission prompt is never an answer: only `fox answer` or the timer closes a question. Data: `Task.questions` (n, lane, text, default, undo, cls, mode block|timeout|auto, due, state open|answered|defaulted|continued|corrected, fix); old files load without it. `fox answer` closes the oldest open question (`--q N`); the task leaves `check` when none is open. The watchdog gives no `question` finding for a task that waits only on timer questions. Board: the question card shows the agent's default, the time left and a button "Лишити так" (Enter); the view "Без тебе" (key 5) lists decisions taken by default for open tasks and tasks closed in the last 7 days, with "Виправити". `fox correct <id> N "text"`: before the code is on the target branch the task goes back to the author (step `verify`/`release`: a not counted round via `free_rounds`; step `cases`/`author`: the running lanes restart) with the correction in Notes; after `fox pushed`, or when the task is in `check: result` or done, a `fix_of` task is created. The launch prompt mentions `--default` only when the level is above 1. Log: `state/ask-log.jsonl` (`at, event asked|answered|defaulted|continued|corrected, task, project, lane, q, cls, mode, autonomy, reason`); `fox ask-report` prints the numbers in Ukrainian.
**Rollout and rollback (a).** Off by default: no project has a level, so everything is level 1. The owner switches a project on in `config.local.yaml`: `project_autonomy: {myapp: 2}`. Pilot (design): level 2 on one project for 2 weeks or 10 automatic decisions, whichever is later. Thresholds: corrected share at most 30% at 10 or more decisions; zero hard-class questions that continued (one case: level 1 at once and fix the tripwire; `fox ask-report` flags it); questions per task not more than double the base (14 in 53 tasks). Level 3 only after a good level-2 pilot. Rollback: remove the key (or set 1). The code, the `questions:` fields and the log stay and do no harm. Not built: a toast when a question with a timer is created, and a `fox ask` hint of the level to the worker at level 1.

**Watchdog (decided 2026-12-11).** `foxos/watchdog.py` finds work without progress and shows it on the board (warning block, `⚠` in lists, `!` lines in `fox board`), and `fox web` sends a toast once per new finding. Kinds: `idle` (live session idle or blocked for `stuck_after_minutes`, 30), `long` (lane runs `long_lane_minutes`, 90, board only), `cli` (`cli_failures_stuck`, 3, failed `fox` commands of one lane, from `state/cli-errors.jsonl`), `question` (owner question older than `question_stale_minutes`, 60; the board shows its age). `state/watch.json` keeps since when a lane shows its live state, plus the transcript size and since when it last grew. Kind `quiet` (added 2026-12-17, `quiet_flag_minutes`, 10, 0 = off): a session that shows `working` while its transcript `~/.claude/projects/*/<session>.jsonl` did not grow that long; the board says "довго працює: <lane>, без виводу N хв". Read-only, never kills. Not built: the name of the long child process (pytest, node). Process lists on Windows need PowerShell/WMI calls and cannot be tied to one session with stdlib only, so the flag shows the quiet time only. An idle own session still counts as alive for `reap` (it may wait for a background command), so the watchdog is what surfaces a worker that stopped without `fox done`.

**Silent `fox result` cause (fixed 2026-12-11).** When the system python lacks pydantic, `fox.py` runs itself again in `.venv`. Commit 3290e12 started that child with CREATE_NO_WINDOW and no explicit streams. A background session has no console, so the child got a new hidden console as stdin/stdout/stderr: output was lost, the heredoc was empty, and `fox result` exited 1 with no text. `winproc.stdio_kwargs()` now passes the parent's streams. `fox` also prints `internal error` for unexpected exceptions.

**Owner prerequisites (decided 2026-12-11).** The analysis found secrets and access discovered at release time (for example a backup password, 15 h wait). The manager now lists them in `needs:` when it creates the task. While `needs` is open and the task has not started, the scheduler holds it (`wait: needs`), the board shows it under "Чекає тебе" with a "ready" button, `fox board` prints `WAITING OWNER`, and `fox web` sends a toast. Fox front desk relays the list to the owner and runs `fox ready <id>`. The watchdog reminds after `question_stale_minutes`. A task already running is never held.

**Looser `after` and priority (decided 2026-12-11).** `after: [APP-1]` waited for the whole task (release, deploy, live check, even the owner's look), so dependents stood 23 h behind a stuck task. Now `after: [APP-1:pushed]` waits only until the code is on the target branch (`pushed` is set by `fox pushed`, or the task is closed); `ID:closed` is the old meaning. The default for a bare ID is `after_default` in `config.yaml` (`closed`, so nothing changes until you set `pushed`). Tasks start by `priority` (higher first, devops = 1), then oldest first.

**Why a task waits (log).** Every scheduler tick compares the wait reasons (`paused | plan | needs | after | area | release | project | slots | next`) with the last ones and appends changes to `state/wait-log.jsonl` (`at`, `task`, `why`, `who`; `started` when the wait ends). The previous analysis had to guess these.

Trade-offs:
- Throughput: the lock is held minutes (rebase, tests, push), not the deploy time plus the live check.
- Overlapping deploys: on the host a newer push can replace the running deploy. The newer commit contains the older one (it was rebased on it), so the older release verifies on the newer deploy. Its result names the deploy it checked.
- A failed deploy of the newer push can hide the result of the older one. Each release still checks its own change on the live URL, so a broken change is reported by both.
- Rejected: batching several tasks into one deploy (one failure blocks all, rollback is per batch, results get mixed); parallel rebases on one branch (push races, extra rebases).
- Old release sessions that do not call `fox pushed` keep the lock until `fox done`, as before.

## 8. Roles

Definitions: `plugins/fox/agents/*.md`. Shared rules: `plugins/fox/skills/task-protocol/SKILL.md`.

| Role | Model | Can write | Pushes |
|---|---|---|---|
| fox | sonnet | nothing (only `fox`) | no |
| manager | opus | task files via `fox add` | no |
| developer, qa, designer, seo, devops | sonnet | own worktree | no |
| researcher, writer | sonnet | `.fox/out`, docs | no |
| thinker | fable | `.fox/out`; own worktree when the task names a repo | no |
| reviewer | opus | nothing | no |
| release | sonnet | worktree (rebase, changelog) | yes: target branch, by policy |

Previews for the owner (decided 2026-12-18): an agent publishes options pages, mock-ups, diagrams and HTML reports as private Claude artifacts (`claude-artifacts` MCP), so the owner opens them on a phone. Full rules: `task-protocol` section "Preview pages for the owner"; roles carry one-line pointers. The artifact URL goes first in the result, the local file is the fallback. Never public, no third-party hosting, no deploy.

Never, for every role: force-push, destructive data operations, spending money, the project's `owner_only` actions, secrets, other projects, `/path/to/fox-os`.

## 9. Fox Board (MVP)

A local page served by `fox web` (Python `http.server`, no dependencies). It reads all `.fox/tasks` plus `claude agents` and refreshes every 5 s. It listens on 127.0.0.1 only.

**Design (chosen 2026-12-10, "Focus"):** light, Linear-style sidebar (views, projects, agent meter, pause) with a triage main area.
- "Чекає тебе" shows one item at a time as a large card: the agent's open question as a quote, or the last result; an answer box; keys `J`/`K` next/previous, `E` ok, `R` reply, `Ctrl+Enter` send. When it is empty: "Усе розібрано".
- Other views are lists; a click opens the same card.
- Files: `foxos/board.html` (page), `foxos/static/board-core.js` (helpers, notes parser, demo data), `foxos/static/fonts/` (JetBrains Mono). `?demo` shows sample data.

- **For you:**
  - live results to look at: what changed, link, owner checks;
  - questions from agents.

  Buttons: OK, Correction (text → `fox note` + restart, or a new `fix_of` task), Answer.
- **Running now:** role, step (author/review/release), task, project, minutes, last log line.
- **Queue:** why each task waits (`after`, area busy, release lock, pause).
- **Top bar:** sessions N of max, waiting for you, live today, pause button.
- **Notifications:** a Windows toast when a task reaches `check`. The phone gets the same through Fox (Remote Control or Telegram).

Mock-up and flow: `docs/fox-flow.html`.

## 10. Safety (honest)

Agents run as the owner, so worktrees prevent collisions, not access. Hard limits live in the guard hook (section 6) and the project's `owner_only` and `deny` lists. Continuous deployment is opt-in per repo via `ship:`. Every release writes a rollback line.

## 11. Testing and language (decided 2026-12-10)

- **QA owns acceptance tests.** First test cases, then tests. E2E first, then integration, then unit tests only where E2E cannot reach.
- **Test cases** are written before the author starts and saved in the repo (`e2e/cases/`). Their titles and Expected lines go into the task, so the author knows **what** is checked.
- **The test code stays hidden.** The author cannot see it until verification:
  - it lives on branch `fox/<id>-qa` in its own worktree;
  - the guard hook denies the author any read of `.fox/wt/<id>-qa` and any command that names that branch.
- **Verify:** QA merges its tests onto the author's branch, runs them 2 times (flaky is reported as flaky) and walks the P1 cases with screenshots. On FAIL, the author gets case id, Expected, Actual and the error output, never the test code.
- **Release** ships the code and the QA tests together, so they become regression tests.
- **A repo without E2E setup:** the manager first creates a `qa` task "set up E2E".
- **`fox done` (no AI):** flags any change to existing tests and any new skip markers. The reviewer must explain each one.
- **STE (ASD-STE100 paraphrase)**, skill `ste-writing`: for all agent-to-agent text, with `[verified]`/`[assumed]` marks. The owner gets their own language.

## 11b. Other quality practices (proposed, not yet decided)

1. The author writes `## Plan` and `## Verify` first.
2. The author keeps a `## Log` for restarts.
3. Compound step: lessons go to `.fox/notes.md` after each task.
4. Instructions stay short.
5. Every **must** issue needs evidence.

## 12. Plan

**Done (2026-12-10):**
- `fox` CLI, state machine, scheduler, worktrees, guard hook, Fox Board. 113 tests pass.
- Test project `/path/to/sandbox` (tiny Python CLI, local bare remote `/path/to/sandbox-remote.git`, ship `push-main`), registered as `sandbox` (prefix `DEMO`).

**Next: day-1 spikes on the sandbox** (need the owner once: trust the folder, allow agent launches). Runbook: `docs/START.md`.
1. `claude --bg --session-id ... --agent fox:developer --plugin-dir ...` from fox; the session shows in `claude agents --json`.
2. The plugin agent preloads `fox:task-protocol` and `fox:ste-writing`.
3. The guard hook fires in background sessions (push denied for developer).
4. The Stop hook reminder works.
5. One full task end to end: cases -> author + hidden tests -> verify -> release -> push to the bare remote -> check.
6. Fox chat starts the manager in the background and stays responsive.
7. Remote Control with the Fox session.
8. 8 parallel sessions: quota behavior.

**Then:** register my-app (project.yaml as above, ship `push-main`), run one small real task up to live.

**Week 2.** Use it, collect pain in `ideas.md`, tune the roles.

**Upgrade only on a trigger:** SQLite behind the same CLI (races or 50+ open tasks), Agent SDK workers (background sessions unreliable), Notion sync (decided 2026-12-10: not needed, Fox Board is enough).

## Sources

- https://code.claude.com/docs/en/agent-view
- https://code.claude.com/docs/en/cli-reference
- https://code.claude.com/docs/en/sub-agents
- https://code.claude.com/docs/en/plugins-reference
- https://code.claude.com/docs/en/remote-control
- https://code.claude.com/docs/en/channels

**Stuck-lane recovery (decided 2026-12-12).** An idle or blocked own session still counts as alive, but not forever. `reap` (`sched._recover_stuck`) checks the `watch.json` record: when the session shows `idle`, `blocked` or `waiting` for `stuck_after_minutes` (30) and the lane is still `doing`, Fox runs `claude stop <bg id>` for that one session, marks it `stopped` in the registry, and sets the lane to `todo`. The next tick relaunches it (a `stopped` session is not live for `find_live`, so there is no double launch; a working session is never touched). The new session reads the saved results. Cap: `stuck_recoveries` (2) per lane, counted in `recoveries:` of the task. After that the lane goes to the owner (check=question, note with the session id for `claude logs`). An owner answer resets the count.

**Blocked sessions (decided 2026-12-18).** A `blocked` or idle session of a lane used to count as alive for ever, so an answered question or `fox run --restart` did not relaunch the lane (`find_live`, `launch`). Now: (A) when `launch` starts a lane and the old session of that lane is registered and `blocked`, idle or finished, Fox runs `claude stop <short id>` first (`sched.stop_registered`), then launches. If the stop fails, the task gets one note, the lane stays `todo` (the answer stays in the task), and Fox retries on the next tick, not sooner than 15 s. (B) A `blocked` session of a `doing` lane is stale after `blocked_grace_minutes` (15) when no owner question is open: stop, then the normal stuck-lane recovery. A task that waits on an owner question is not touched. (C) A task with a `resolution` (shipped, accepted, cancelled, auto-closed) loses its remaining registered sessions that do not work, `closed_session_cleanup_minutes` (10) after the close; one note (`sched.cleanup_closed`). Safety: only sessions in `state/sessions.json` whose `task` matches; never a `working` session; never an interactive or foreign session. `claude stop` runs through the injectable `sched.run_stop` (a dry run only logs to `state/stops.jsonl`). Board: a blocked lane shows "сесія чекає (blocked) N хв"; the existing "стоїть без руху" flag (`idle` finding) fires for a blocked session after `quiet_flag_minutes`.

**Idle-status sessions (decided 2026-12-19).** `claude agents --json` can list a session with `state: "working"` and `status: "idle"` for 45+ minutes. `live_state` read `state` first, so Fox saw "working": `find_live` kept the lane held ("skipped, session ... still runs this lane") and no stop or recovery ran. Now `sched.effective_state` returns the status when the listing shows this mismatch (state working, status set and not working) and the lane made no progress for `idle_grace_minutes` (20; 0 = off). `launch`, `_recover_stuck` and the watch record use it, so the same stop (`stop_registered`, registered sessions of that task only) and the same relaunch path as for blocked sessions apply, with the `stuck_recoveries` cap. Progress signal (`sched.quiet_minutes`): the latest of task `updated`, lane launch time, registry start time and the last write of the session transcript (`~/.claude/projects/*/<session>.jsonl` mtime). Chosen because every mark can only make a session look more active (safe side), a transcript write needs no task update (a long reply or tool output still counts), and the transcript is missing only when the session left no trace. Task `updated` alone is too coarse (a worker may work long without `fox` calls). Not touched: a task that waits on an owner question or owner prerequisites; a session whose status is working or absent; sessions outside `state/sessions.json`. Board: the lane shows "сесія стоїть без руху N хв" from `quiet_flag_minutes` (10), before Fox stops it at `idle_grace_minutes`. Not verified against a live stuck session (only the dry runner and fake listings).
