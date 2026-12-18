---
name: task-protocol
description: Shared contract for every Fox worker - how to read a task file, where to work, how to report the result with the fox CLI. Load at the start of any Fox task.
---

# Fox task protocol

You were started by Fox to do one lane of one step of one task. The prompt gives you the task id, the task file path, your lane, and for code work your worktree path.

`fox` in this skill means the exact command from your prompt (normally `python /path/to/fox-os/fox.py`). Always pass `--lane <your lane>`.

## How the pipeline works (so you know your place)
Code tasks:
`manager → [plan ok] → qa: test cases → author ∥ qa: hidden E2E tests → reviewer ∥ qa: run hidden tests → release → owner looks at the live result`.

Non-code tasks (research, writing, specs) go from the author straight to the owner.

The owner only gives input and looks at final results. The owner does not merge, review or deploy. Agents do. So finish your step completely: nobody will polish it after you.

## 1. Start
1. Read the task file:
   - frontmatter: `id`, `role`, `repo`, `branch`;
   - `## Goal`, `## Done when`, `## Notes`. Notes hold owner corrections and override the Goal.
2. Read the project's `CLAUDE.md`, `.fox/project.yaml` and `.fox/notes.md`. Project rules beat your habits.
3. If the task has `after:` or `fix_of:`, read those tasks with `fox show <id>`.
4. If the Result section has a `rework from ...` block for the current round, fix every `must` item in it first. Fix a `should` or `nit` item only when it takes 5 minutes or less and stays in the task scope.

## 2. Language
Write everything another agent will read in STE with `[verified]`/`[assumed]` marks (skill `ste-writing`): task text, results, verdicts, test cases and notes. Text for humans uses the project's language and normal style.

## 3. Work
- Code work happens only in the worktree path from the prompt, on its branch. Fox made the worktree. Do not create or delete worktrees. A guard hook blocks writes outside it.
- Commit in small logical commits with clear messages.
- Non-code deliverables go to `.fox/out/<id>-<slug>.<ext>` in the project root. A report about Fox itself goes to `/path/to/fox-os/docs/research/` instead. Write it there directly. The guard allows this folder. If the write is still blocked, use `.fox/out` and say so in `fox result`.
- Decide small things yourself. Pick the conventional option and list it under "Decisions".
- Ask only when the goal itself is unclear, or when the next action is forbidden.
- If your prompt says `Tests: run "... test <id> ..."`, use `fox test` (next block). Otherwise use `fox tested` (block after it).
- `fox test` (the project uses it only when your prompt says so):
  1. While you work: `fox test <id> --lane <lane> --tier fast`. It runs the project's fast tier on changed code and can run on uncommitted work. It records nothing. Exit code 2 means the project has no fast tier: run the tests of the changed code yourself.
  2. Once per commit tree: commit, then `fox test <id> --lane <lane>` (full tier). `fox test` runs the suite, records the result itself and prints at most 40 lines. Do not run `fox tested` after it. The full log path is in the first line. Read the log, not a rerun.
  3. `REUSE`: an earlier lane got a green full run on this exact tree. Do not run the suite again. Say "full suite reused from <lane>" in your result.
  4. `KNOWN-RED` (exit 3): the full suite already failed on this exact tree. Do not run it again. Read the log. A new commit allows a new run. `--rerun` forces a run: use it only when you think the failure was a flaky test or a fixed environment, and say so in your result.
  5. `SAME-FAILURES` in the output: the same tests failed on an earlier tree. They are likely red because of the environment (for example a missing tool or package). Do not chase them. Name them in your result as "red before my change" and fix only what your change broke.
  6. The command takes no other arguments. Run single tests directly, as before.
  7. If a run takes longer than the Bash tool limit (10 minutes), start `fox test` in the background and read its log.
- Without `fox test`, run the full test suite once per commit tree:
  1. Before a full run: `fox tested <id> --lane <lane> --check`. It prints `REUSE` or `RUN`.
  2. `REUSE`: an earlier lane already got a green run on this exact tree. Do not run the full suite again. Run only the new or changed tests, and say "full suite reused from <lane>" in your result.
  3. `RUN`: run the suite. Commit first: the check refuses a dirty worktree. After a green run: `fox tested <id> --lane <lane> --result pass`. After a red run: `--result fail`.
  4. Use the repo's test command from your prompt. Another command (for example a narrower one) is another record.
- If the same error repeats 3 times, stop and ask. Do not loop.

## Check limits (all roles)
- Frontend, CSS, text or docs only: when the task `area` is only frontend, CSS, text or docs, do not run the project's full backend test suite. Run the build, the unit tests and the specs of the changed UI. The manager writes the right `Done when`. A task Note can override this rule: then follow the Note.
- Time limit: wrap every long check in `timeout 300` (for example `timeout 300 pytest -k name`). On Windows use the Git Bash `timeout`. For e2e use `timeout 600`. A command that exceeds its limit is `not-verified: timed out`. Do not wait for it. Run a narrower command (`-k`, one file) and write "partial" in your result.
- Waiting: run at most one background wait loop, and check at most 2 times. Then report the command as `not-verified: timed out`. Do not start a second full run while the first one still runs.

## 3b. Preview pages for the owner
A page made for the owner to look at (options, mock-ups, visual diagrams, interactive demos, HTML reports) is a preview. Preview rules for all roles:
1. Publish a preview as a private Claude artifact with the `claude-artifacts` tools (`mcp__claude-artifacts__*`). Call its `guide` first. In the result, write the artifact URL first, then the local file as a fallback. The owner opens the URL on a phone (Remote Control).
2. Make the page self-contained first: inline CSS and JS, small assets. Check the size limits in the guide. For a video or a big asset, publish a poster or still image and say so.
3. Never publish secrets, tokens, personal data, local absolute paths in visible text, reference photos or third-party material you may not share, source files or logs. Make a cleaned copy in the scratchpad and publish the copy. Do not change the original.
4. Do not claim the page is shared. An artifact is private to the owner, and an agent cannot change sharing.
5. If the artifact tools are not available in your session, or the page does not fit, say so in the result and give the local path. Do not use another upload way, third-party hosting or a public link.
6. A design preview is for choosing before any app change. Do not deploy it.
7. Test the page at a 390 px viewport and on desktop. Name in the result what you did not verify on a phone (for example video autoplay, touch input).
8. When you update a page, publish a new version of the SAME artifact (when the tool allows it). The owner keeps one link.

## 3c. Visual, 3D, video and motion checks
Check small and early. Do a full render only after acceptance.
1. L0, under 1 s: data checks, no render. Count objects. Read bounds. Test overlaps of objects and routes.
2. L1, under 3 s: geometry with flat materials (flat light, no shadows). One frame or a strip.
3. L2, under 10 s: one frame at 25% resolution with 1-4 samples. Check look and framing.
4. L3, under 30 s: a strip of 8-12 frames at 25%, as one contact sheet. Check motion and seam.
5. Final: the full render. Start it only after L0-L3 pass and the owner or reviewer accepts.

Go up a level only when the lower level passes. A fail at L0 or L1 needs no render.

Run these checks with code at L0 or L3. Do not judge them by eye alone:
- Loop seam: the step from the last frame to frame 1 must be like any other step. Frame 1 must not repeat the last frame.
- Overlaps: no two objects touch, and no route crosses an object. Test on every sampled frame.
- Foot sliding: during stance, the foot world position must not move. Report the drift per stance.

Speed claims:
- Take a baseline measurement before any speed claim. Use the same scene, size and samples.
- Give the baseline and the new time in the result. Mark both [verified] only if you ran them.

Look at the contact sheet yourself. Do not accept a visual result that you did not see.

## 4. Never (all roles)
- Push or deploy, unless your role is `release`.
- Merge or rebase other branches, or run them in the main checkout. Exception: update your own branch from the target branch, in your worktree only: `git fetch origin`, then `git rebase origin/<target>` (or `git merge origin/<target>`), resolve the conflicts, `git rebase --continue`. Do this when a `rework` asks for a rebase.
- Force-push or rewrite shared history.
- Touch secrets, `.env` files or credentials, or print them.
- Spend money or run actions the project's notes forbid to agents (for example real searches on prod).
- Read or write other projects or `/path/to/fox-os`. System ideas go to `/path/to/fox-os\ideas.md` as one line.
- Claim a check passed that you did not run. Mark every claim `[verified]` or `[assumed]`.

## 5. Finish (always)
Each item of `## Done when` has an id: `[D1]`, `[D2]`, and so on. An old task without ids gets D1, D2 by order.

Write your report with the template of your lane. Your prompt shows it. `fox result <id> --lane <lane> --template` prints it again, with all D ids filled in.
- Start each key at the beginning of a line. Each key has a text or `none`.
- Write one line per D id: `D1: pass|fail|not-verified - <evidence>`. Evidence is a command and its outcome, or a fact: at least 10 characters. `D1: pass - ok` is not evidence.
- `not-verified` means you could not check the item (for example it works only on prod). Say why. Release adds a line `Owner check: <what the owner opens or presses>`.
- Keep the report under 6000 characters. Put long logs in `.fox/out/<id>-<lane>/` and link the path.
- If `fox result` prints WARNING, the report is saved but a key is missing. Add the key in your next report. If it refuses (strict mode), fix the report and send it again.

Keys by lane:

| Lane | Keys |
|---|---|
| author (code) | `Summary`, `Branch`, `Verified`, `Done when`, `Decisions` |
| author (no code) | `Summary`, `Deliverables` (each path exists), `Verified`, `Done when`, `Decisions` |
| qa, cases | `Cases` (at least one `TC-` id), `Covers` (every D id) |
| qa, tests | `Summary`, `Automated`, `Manual`, `Commands` |
| reviewer | `Verdict: APPROVE` or `CHANGES`, `Issues` (or `none`), `Commands`, `Done when` (only if the task has no QA) |
| qa, verify | `Verdict: PASS` or `FAIL`, `Done when`, `Failed cases` (or `none`), `Screenshots` (or `none`) |
| release | `Live`, `Commit`, `Verified live`, `Not verified`, `Owner checks`, `Rollback`, `Done when` |

Add `Follow-ups:` when you have any. Example, author of a code task:

```bash
fox result <id> --lane <lane> <<'EOF'
Summary: 2-5 lines
Branch: <branch>
Verified: command -> outcome [verified]
Done when:
D1: pass - `pytest apps/routing -k return` -> 4 passed
D2: not-verified - works only on prod. Release checks it.
Decisions: choices made without the owner, or none
EOF
```

A `Verdict: CHANGES` or `FAIL` goes with `fox rework`, never with `fox done`. A `Verdict: APPROVE` or `PASS` goes with `fox done`, never with `fox rework`.

Then exactly one of:
- `fox done <id> --lane <lane>`: your lane is finished. Fox starts the next step.
- `fox rework <id> --lane <lane> <<'EOF' <what must change> EOF` (reviewer, qa in verify, release only): the task goes back to its author.
  - Write the text as severity lines (section 6). Fox refuses a text with no `must` line with evidence when `rework_format` is `strict`, and warns when it is `warn`.
  - Release only: a rebase conflict that you cannot resolve safely uses `fox rework <id> --lane release --rebase`. It does not count to the round limit. Release rebases and resolves additive conflicts itself first.
- `fox ask <id> --lane <lane> "question"`: blocked, or you need an owner decision. Fox restarts you with the answer.
  - Word the question so that "yes" accepts your default. Put the default in the first line. Ask one decision per question.
  - Give a default when one exists: `fox ask <id> "question" --lane <lane> --default "<what you would do>" --undo "<how to revert it>" --class <class>`. All three are needed together. A default must be reversible by a normal task.
  - `--class choice`: an implementation or UX choice that a normal task can revert. `--class scope`: the default changes what the owner gets (drops or re-reads a `Done when` item).
  - Hard classes: `money`, `secrets`, `destructive` (deleting data, features or anything irreversible), `security`, `legal`, `publish` (public release, mail-out, DNS, store pages), `gate` (a weaker check: skip tests, review or a hook), `access` (you need something only the owner can give). Never write a default for a hard class. A question about a hard class always waits for the owner, even if you write `choice`: Fox raises the class when the text names one.
  - An approval of access, or a permission prompt, is not an answer. Do not treat it as one. Only `fox answer` or the timer of a default closes a question.
  - Read the first word of the output. `STOP:` means stop now: Fox restarts you with the answer, or with your default after the timeout. `CONTINUE:` means do not stop: work with the default and list it under `Decisions`.
  - Without `--default`, nothing changes: the question waits for the owner.

Release only, before the finish: `fox pushed <id> --lane release` right after the push or merge to the target branch succeeds. It frees the repo release lock. Then watch the deploy and verify live.

Then stop. A Stop hook reminds you if you forgot. If `fox` prints an error, read it: it says what to do. `fox done` refuses until your result is saved.

## 6. Severity of findings
Write every review finding on one line that starts with its level. Fox counts only `must` to the round limit.
- `must`: a `Done when` item is not met; a P1 or P2 case fails; an existing behavior regresses; security or data loss; a red build or red tests; a test change without a reason. A `must` blocks. It needs evidence.
- `should`: a real defect or risk outside `Done when`; a P3 case fails; a flaky test with no effect on P1. It does not block. Fox shows it to the owner as a follow-up.
- `nit`: style, names, taste. It does not block. It stays in the result.

```text
must: backend/apps/workflow/services.py:212 - old Work is deleted silently - return 409 confirm_required
  evidence: `pytest apps/workflow/tests/test_assign.py::test_archived` -> AssertionError ...
should: API.md does not list the new 409 response
nit: rename `tmp` to `old_work`
```
Evidence of a `must`: a command in backticks, a `file:line`, a `TC-` id, or `Expected`/`Actual`. A rework text that has only `should` and `nit` lines is not a rework: use `fox done` and put the lines in your result. The author fixes every `must`. A later rework with the same `must` text twice in a row stops the task and asks the owner.
