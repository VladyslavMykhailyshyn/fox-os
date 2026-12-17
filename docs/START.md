# Fox: start here

Status on 2026-12-10: the code is written and the tests pass. No real agent session has run yet. Two steps need you once, because Claude did not get permission to do them alone:
- trust the test folder;
- start agent sessions.

## 1. One-time setup (2 minutes)

```bash
# 1. Trust the test project: start claude there once, accept the trust prompt, then exit.
cd /path/to/sandbox && claude
# (then type /exit)

# 2. Fox dependencies in its own venv (done on 2026-12-10; repeat on a new machine):
python -m venv /path/to/fox-os/.venv
/path/to/fox-os/.venv/Scripts/python -m pip install -r /path/to/fox-os/requirements.txt

# 3. The short command `fox`: /path/to/fox-os\bin is on the user PATH (done on 2026-12-10).
```

`fox` (bin/fox.cmd, bin/fox) uses `.venv`. `python /path/to/fox-os/fox.py` with any other python switches to `.venv` by itself.

Each command below works as `python /path/to/fox-os/fox.py ...` or, with PATH set, as `fox ...`.

## 2. First real run: one small task on the test project

```bash
fox web            # terminal 1: Fox Board http://127.0.0.1:4777 + scheduler. Keep it open.

# terminal 2:
fox add sandbox <<'EOF'
- title: Show average leg time
  role: developer
  area: cli
  goal: The CLI prints the average leg time next to the total, so users see how long a typical leg is.
  done_when:
    - "`python -m routecalc 60 90` prints `Average: 75 min` on its own line"
    - "Existing tests pass"
EOF
fox tick
```

What should happen (watch the board and `claude agents`):
1. `DEMO-1 qa` writes test cases. Then `DEMO-1 developer` and `DEMO-1 qa` (hidden E2E) run in parallel.
2. `DEMO-1 reviewer` and `DEMO-1 qa` (verify) run in parallel.
3. `DEMO-1 release` rebases, tests, writes `CHANGES.md`, and pushes to `/path/to/sandbox-remote.git`.
4. The board shows DEMO-1 under "Чекає тебе". Check `git -C /path/to/sandbox-remote.git log --oneline`.

If something stops: `fox board`, `fox show DEMO-1`, `claude agents`, `claude logs <id>`, `claude attach <id>`.

## 3. Spike checklist (what this first run proves)

| # | Check | How to see it |
|---|---|---|
| 1 | `claude --bg` with `--session-id`, `--agent fox:<role>` and `--plugin-dir` starts | the session shows in `claude agents` with the name `DEMO-1 qa` |
| 2 | skills `fox:task-protocol` and `fox:ste-writing` are preloaded | the result uses `[verified]` marks and the result format |
| 3 | the guard hook works in background sessions | ask a worker to run `git push`: it is denied with "Fox guard" |
| 4 | the Stop hook reminds an unfinished worker | the transcript shows "lane ... is not finished" if it tried to stop early |
| 5 | the full pipeline reaches `check` | board |
| 6 | Fox chat: `fox chat` starts Fox; a request goes to the manager in the background | Fox answers at once; tasks appear on the board |
| 7 | Remote Control: `fox chat --rc` | open the session on the phone |
| 8 | 8 parallel sessions | add 8 independent tasks with different `area` |

If check 1 fails, `fox board` shows the launch error in Notes. Send it to Claude.

## 4. Daily use

```bash
fox web          # keep running (board + scheduler)
fox chat         # talk to Fox; --rc for the phone
```

Restart `fox web` (after a Fox code update, or if the board hangs): press Ctrl+C in its terminal, then run `fox web` again. This is safe at any time:
- Worker sessions are `claude --bg` sessions. They do not belong to `fox web` and keep running.
- All state is on disk: task files in each project's `.fox/`, and `state/sessions.json`, `state/watch.json`, `state/cli-errors.jsonl`, the pause flag. Nothing important lives in the process.
- The first tick after the start matches running lanes with live sessions, so a live session is not launched twice. Only the "toast once per finding" memory resets, so a toast may repeat.
- Use `fox pause` before the restart if you want no launches in between, and `fox resume` after.

You only talk to Fox and look at "Чекає тебе". Plans need your "ok". Results close by themselves after 7 days.

## 5. Add a real project (after the sandbox run works)

```bash
fox init /path/to/my-app --key myapp --prefix PROJ --about "Multimodal travel routing startup"
```

Then edit `/path/to/my-app/.fox/project.yaml` (repos, test, ship, verify, owner_only, deny). See `docs/DESIGN.md`, section 4.

## 6. Newer commands (2026-12-11)

```bash
fox ready <id>                                 # the owner did the task's `needs:`; the task starts
fox tested <id> --lane L --check               # REUSE or RUN: last green full test run on this tree
fox tested <id> --lane L --result pass|fail    # record a full test run
fox rework <id> --lane release --rebase "..."  # release only: rebase conflict, not counted to the round limit
fox test <id> --lane L [--tier fast|full]  # run tests: short output, log file, REUSE / KNOWN-RED (only for projects in test_wrapper)
fox test-report [project]                    # numbers for the pilot and the longest commands (Ukrainian)
```

`fox test` (швидкі тести): увімкнення для проєкту за вашим рішенням. У `config.local.yaml` додайте `test_wrapper: [myapp]` (або `all`); у `.fox/project.yaml` репозиторію додайте `test_fast: "<команда, до 60 с>"` (за бажанням `test_timeout_minutes`, `test_shell`). Без цього поведінка не змінюється: агенти користуються `fox tested`. Вимкнути: приберіть проєкт зі списку. Цифри пілоту: `fox test-report`.

Критерії `Готово, коли` (D1..Dn) і шаблон `fox result`: нові задачі мають пункти `[D1]`, `[D2]`. Агент у звіті ставить кожному пункту pass, fail або not-verified з доказом. Дошка показує рахунок `4/5` (заявлено автором, перевірено QA чи рев'юером, перевірено на проді). `fox result <id> --lane L --template` друкує шаблон. Режим у `config.local.yaml`: `result_format: warn` (типово: звіт приймається, відсутні ключі видно в `WARNING` і в `state/result-lint.jsonl`), `strict` (відхиляє звіт без ключів; старі задачі без D-номерів лише попереджають), `off` (вимкнено; відкат). Перемикайте на `strict` за вашим рішенням після двох тижнів `warn`, коли в журналі не менше 90% звітів без попереджень.

Серйозність зауважень: рев'юер, QA і release пишуть рядки `must:`, `should:`, `nit:`; лише `must` (з доказом: команда в зворотних лапках, `файл:рядок`, id кейса `TC-` або Expected) відкриває раунд повернення, `should` і `nit` не блокують. Дошка показує `Не блокувало: N` і кнопку `Зробити задачею` (одна задача `fix_of` з пунктів should). Режим у `config.local.yaml`: `rework_format: warn` (типово: приймає і попереджає, пише в `state/result-lint.jsonl`), `strict` (відхиляє повернення без `must` з доказом; `--rebase` і старі задачі без D-номерів не зачіпає), `off` (відкат). Лічильник для рішення про арбітра: `fox round-report` показує, скільки задач дійшло до зарахованого раунду 3 за 14 днів (арбітра будувати, лише якщо їх 2 або більше) і частку повернень із доведеним `must` (на `strict` перемикати від 90%).

Питання агента з відповіддю за замовчуванням (рівень автономії проєкту). Типово вимкнено: рівень 1, кожне питання чекає на вас, як раніше. Агент може додати до питання відповідь за замовчуванням, рядок «як відкотити» і клас. Рівень 2: якщо ви не відповіли за 20 хв, Fox сам бере цю відповідь і агент іде далі; рівень 3 додатково дає агенту йти далі одразу, без зупинки (вмикайте його лише після пілота рівня 2). Увімкнення для проєкту у `config.local.yaml`: `project_autonomy: {myapp: 2}`. Завжди чекають на вас, на будь-якому рівні: гроші, секрети, незворотні дії (видалення), безпека, юридичне, публікація, послаблення перевірки (пропустити тести чи рев'ю) і доступи. Схвалення доступу не вважається відповіддю. Те, що Fox вирішив сам, видно на дошці у вкладці «Без тебе» (клавіша 5) з позначкою «прийнято за замовчуванням» і кнопкою «Виправити»; те саме в терміналі: `fox correct <id> <N> "що має бути"`. Цифри пілоту: `fox ask-report`. Пілот: 2 тижні або 10 рішень; виправлених не більше 30%, жодного жорсткого питання, що пройшло само. Відкат: приберіть `project_autonomy` для проєкту (або поставте 1).

`fox board` prints `!` lines for stuck work and `WAITING OWNER` for open `needs:`. Why a task waits: `state/wait-log.jsonl`. Failed worker commands: `state/cli-errors.jsonl`. Сесія зі станом working, чий транскрипт не росте `quiet_flag_minutes` (10, 0 = вимкнено) хв, показується на картці як "довго працює" (лише попередження, без зупинки). Відкат: `quiet_flag_minutes: 0` у `config.local.yaml`.
