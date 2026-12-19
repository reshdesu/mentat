# Self-hosting benchmark

Goal: mentat (gemma4:12b on odin) can do real work on its own repo, unattended, and we can prove it with
a number. The person's bar: comparable to Claude on the same tasks. A 12B model will not match Claude on
breadth or speed, so the bar is **success rate on scoped tasks** (small UI fixes, label tweaks, small
Python bugs and features, writing a test), with Claude run on the same tasks as the baseline.

Status and next steps are at the bottom. Anyone (Claude, agy, mentat) can pick this up from here.

## Layout

```
bench/selfhost/
  tasks.py        the task list (one dict per task, see "Task format")
  run.py          the runner (mentat or claude, one or many tasks)
  checks/         small check scripts the tasks call (CSS rules, rail.js, mutation check)
  results/        one folder per run (gitignored): summary.json, per-task events.jsonl, diff.patch, check.log
```

## Task format

Each task in `bench/selfhost/tasks.py`:

| key | meaning |
| --- | --- |
| `id` | short name, e.g. `dots-amber` |
| `kind` | `ui`, `label`, `bug`, `feature`, `test` (for reporting) |
| `base` | frozen commit the task starts from (all tasks pin one main SHA, so results compare across runs) |
| `setup` | optional list of exact `(path, old, new)` replacements applied and committed as "bench setup". This is how a bug or a half-finished state is put back without depending on old history |
| `prompt` | what the person would type in the panel, in their words. The runner adds one shared line: don't bump versions, rebuild the .vsix, commit or push |
| `hidden` | test files copied in only after the agent finishes, so they can't be gamed |
| `check` | shell commands run in the clone after the agent finishes; all must exit 0 |
| `scope` | files the change is expected to touch; edits elsewhere are flagged (`overreach`), not failed |

Every task also runs the **regression check**: the full `uv run --group dev pytest -q` (minus
`test_vsix_in_sync`, since agents are told not to rebuild the vsix) and `node --check` on the extension.
Pass = task checks pass AND regression check passes.

Before adding a task, prove the check: it must fail on the setup state and pass on a reference fix
(`run.py --selftest` does this for every task with a `reference` fix).

## Runner

`uv run python bench/selfhost/run.py [--agent mentat|claude] [--model gemma4:12b] [--only id,id] [--out DIR]`

For each task:
1. `git clone --shared` the source repo into a temp folder (no worktrees, per the person's rule), check out
   `base`, apply `setup`, commit it. The person's checkout is never touched.
2. Start the agent headless in that clone:
   - mentat: `python3 -m mentat --json --dir CLONE --model M --auto-edit --incognito --orchestrator`
     (same flags as the VS Code panel's defaults, orchestrator on), using the mentat source of the runner's
     repo (the harness under test), not the frozen commit's.
   - claude: `claude -p PROMPT --output-format stream-json --verbose --permission-mode acceptEdits` with an
     allowlist of local commands.
3. Answer like an absent person: approve edits; approve commands except network, push, sudo, ssh and
   destructive ones (counted as `denied`); answer `ask` with "I'm away, use your best judgment and finish";
   decline reads outside the project; return no diagnostics.
4. Steer probe: 20 s after the first tool call, send a steer message ("quick check: one line on what you're
   doing, then keep going"). Answered = mentat emits `steered` for it before the run ends.
5. Stop at `done`/`error`, or cancel at the time limit (default 15 min), then copy `hidden` tests in and
   run `check` + regression check.

### On a rented GPU (Vast.ai)

`bench/remote/vast.py` runs the same runner on a rented card and always destroys it: `search --tier high|low`
(a single 4090 with 24 GB, or a single 3060 with 8 GB or more; reliability > 0.99, cheapest by price plus
download cost, hosts in China skipped unless `--allow-cn`), `run --tier T --run NAME --cap DOLLARS --hours H
[--only ids] [--interruptible] [-- run.py args]`, `list`, and `kill` (every mentat-bench instance). It rents
an `ubuntu:24.04` box over ssh, installs Ollama (same flash attention, q8_0 KV cache and 32k context as
odin), pulls the model, clones mentat at `--commit` (default origin/main), runs `bench/selfhost/run.py` and
rsyncs `results/<run>` into `~/.cache/mentat-bench/results/<run>-vast-<tier>` every 5 min and at the end,
with `vast.json` (offer, instance, cost). A finally/signal handler, a detached reaper process and the main
loop each destroy the box at the dollar cap or the wall-clock limit. Remote cards need their own baseline:
compare pass/fail with odin, never timings.

Spending needs the person's approval (rule, Dec 18). `plan` (same tier/cap/hours flags plus `--why`, `--what`,
`--boxes`, optional `--ceiling`, default boxes x cap) checks the credit keeps the $1 reserve, prices the cheapest
offer, saves `~/.cache/mentat-bench/plans/<id>.json` and prints the plan for the person. The id is a hash of
what they saw, so editing the file voids it. `run` refuses without `--approve <id>` (or `MENTAT_VAST_PLAN`) and
checks tier, model, bid mode, run-name prefix, cap and hours against the plan, and that the plan has a free box
and room under its ceiling: finished runs count their own cost, running ones their full cap, runs whose
process died without a record their full cap. A run's cost is price x time + download, or the credit drop
when it was the only box (never the account-wide drop with others running: PR 222). `sweep [--dry-run]`
destroys `mentat-bench` boxes older than 10 min that no live `reap` process (any copy of the script) or run
watches. Code: `bench/remote/plan.py`; tests: `tests/test_vast_plan.py`.

Money guards (Dec 18, after caps too tight to finish, 25-minute downloads and boxes lost before saving;
`bench/remote/guards.py`, tests `tests/test_vast_guards.py`):
- `plan --tasks N` reads every past run's `vast.json` + `summary.json` for the tier (setup time at the 75th
  percentile, seconds per finished task) and refuses a cap or hours that can't finish N tasks with a 25%
  margin, saying what would. `--partial-ok` allows it and the plan text says how many fit. With no past runs
  it uses a prior (15 min setup, 10 min per task) and says so.
- Offers are ranked by the whole run's expected cost: price x (run time / card speed + boot + model pull at
  35% of the advertised `inet_down`) + bandwidth, over reliability.
- Setup runs in the background and is watched every 15 s: a model pull under 20 MB/s over 90 s
  (`--min-mbs`), or a box not ready 12 min after ssh came up (`--ready-within`), is destroyed at once.
  `--image` takes a prebuilt image; setup skips apt and the pull when the image already has them.
- Every run ends with the plan's report (spent vs the plan's estimate, tasks finished, dollars that bought no
  result, boxes dropped early, lessons), also appended to `~/.cache/mentat-bench/plan-reports.jsonl`;
  `vast.py report [PLAN_ID]` reprints it. The ledger lines now carry setup time, tasks done, waste and the
  measured pull speed.

First test (Dec 18): `reviewer-desc` on a 3060 12 GB in Poland at $0.055/h, PASS. 26 min rented (20 of them
setup, mostly the model download), $0.056 of credit, about twice the price x time estimate (bandwidth and
storage), so the runner adds the download to its estimate and the cap also watches the credit itself.

## Metrics (per task, summed per run)

- `pass`, `wall_s`, `tool_calls`
- `invalid_tool_calls`: tool results starting `error: [fix-arg]` (bad tool name or arguments)
- `stalls`, `max_gap_s`: gaps of more than 90 s with no event from the agent
- `asks`: times it asked the (absent) person; `denied`: commands refused by the policy above
- `steer_answered`, `steer_latency_s`: whether a mid-run message from the person was picked up
- `end`: `done`, `error`, `timeout`, `crash`
- `overreach`: files changed outside `scope`
- transcript (`events.jsonl`) and `diff.patch` saved for every task

## Failure categories

Labelled automatically first, then corrected by hand when reading the transcript:

| category | meaning |
| --- | --- |
| `timeout` | hit the time limit |
| `stall` | a gap of more than 90 s, or no progress for the last third of the run |
| `crash` | agent process error or Ollama error |
| `no_change` | finished with no diff |
| `wrong_fix` | changed code but the task check fails |
| `regression` | task check passes but the full suite or node check fails |
| `tool_misuse` | 3 or more invalid tool calls |
| `asked_user` | stopped to ask instead of deciding |
| `ignored_steer` | did not pick up the mid-run message |

Harness work targets the biggest category first, then the benchmark is rerun.

## Claude baseline

Same tasks, same prompt, same checks, `--agent claude`. It shows which tasks are fair (Claude passes)
and gives the gap. Claude runs cost the person's usage, so run it once per task-set change, not per
harness change. Its results live next to mentat's in `results/`.

## Release gate (later)

Once the suite is stable: a PR that touches `src/mentat/agent.py`, `orchestrator.py`, `plan.py`,
`checks.py` or the tool prompts reruns the benchmark on odin, and the pass rate must not drop by more
than one task. Target: 80% unattended pass on this suite (12 of 15).

## Status

- Dec 17: design, 15 tasks and runner merged (PRs 115, 117). `run.py --selftest` = 15/15 checks proven.
- Smoke run on main 157cbb6 found the orchestrator hang: the worker's approval/diagnostics replies were
  eaten by the main loop, so every run froze after its first edit. Fixed in PR 116.
- Runner additions (PR after 117): `steer_ends_run` category, `--no-steer`, `--summary DIR DIR` merges
  reruns, stops if the `--harness` folder disappears.

## First baseline (Dec 17, odin, gemma4:12b, orchestrator on, harness = PR 116 / main aa3aa9b)

Results on odin: `~/.cache/mentat-bench/results/` (`mentat-gemma4-hangfix` = first 7 tasks,
`mentat-gemma4-main-rest` = last 8, rerun after the first harness folder was deleted mid-run; `claude`).

| | mentat (gemma4:12b) | Claude (CLI default model) |
| --- | --- | --- |
| passed | **11/15 (73%)** | **15/15 (100%)** |
| median time, passing task | 284 s | 24 s |
| invalid tool calls | 0 | 0 |
| hangs | 0 (after PR 116) | 0 |
| cost | local | $3.78 total |

mentat failures:

| task | category | what happened |
| --- | --- | --- |
| dots-circles, dots-no-shift, plan-checkbox | `steer_ends_run` (3) | The mid-run "quick check, then keep going" message got a one-line answer, and that answer ended the run as `done`, with no edit made. |
| checks-bash | `wrong_fix` + flailing (1) | Used label `bash syntax X` instead of the asked `bash -n X`, broke indentation in `failure_note`, made 99 tool calls, left 5 scratch `test_*.py` files at the repo root, and hit the 900 s cap. |

Other findings:
- About 190 s of each mentat task is the cross-family review step (the qwen3.5:9b load plus the review).
  That's most of the time gap to Claude on small tasks.
- Scratch files: md-fence left `test_fix.py` at the repo root; checks-bash left 5.
- Without the steer probe, mentat probably passes 14/15. The steer failure is real, though: the person
  does send mid-run messages.

Next (in order, each has an issue labeled agy):
1. #121 Steer must not end the run: answer the status question and keep working (fix in the orchestrator/worker
   steer path). Rerun `--only dots-circles,dots-no-shift,plan-checkbox`.
2. #122 Spec adherence and flailing: when the prompt gives exact strings, the plan should quote them. Stop
   after N edits to the same file without passing checks. Delete scratch files before finishing.
3. #123 Review latency: keep the reviewer warm, or run it only on bigger diffs.
4. Rerun the full suite on main. With 80% reached and stable, wire up the release gate.

## Next: after-fixes re-run and the review A/B (#123), for agy to finish

The person approved this on Dec 17. Run everything on odin in the benchmark clones, never in the person's checkout.

1. **After-fixes re-run** (started Dec 17 ~23:05 UTC, review on auto = qwen3.5:9b): results in
   `~/.cache/mentat-bench/results/*-after-fixes/`. If it isn't there or is incomplete, run it again:
   `cd ~/.cache/mentat-bench/main && git fetch origin main && git reset --hard origin/main`, then
   `python3 bench/selfhost/run.py --harness ~/.cache/mentat-bench/main --out ~/.cache/mentat-bench/results/$(date +%Y%m%d-%H%M)-after-fixes`.
2. **Review off**: the same command with `--reviewer off` and an `-review-off` out folder.
3. **Review by gemma4:12b** (no model swap since PR 153): `--reviewer gemma4:12b`, `-review-gemma` folder.
4. Read each run with `python3 bench/selfhost/run.py --summary <dir>`. The table has a `review s (points)`
   column and a line with the median wall time and review totals. For the review runs, check in each task's
   `events.jsonl` whether the review points changed the result (task failed before the repair and passed after).
5. Record pass/15, median wall time, review seconds and points for all three runs in a new section here.
6. **Decide:** if neither review run passes more tasks than review off, make review off by default
   (`--reviewer` default and `mentat.reviewer` setting to `off`; checks still run), in a PR with
   auto-merge, and close #123 with the numbers. If review helps, keep it and use the faster of qwen/gemma.

## Tasks from merged PRs (Dec 18)

`bench/selfhost/from_prs.py` turns merged Claude (`claude/*`) and agy (`agy/*`) PRs into tasks, so the suite grows
with real mentat work and every task has a known solver to compare against.

    python3 bench/selfhost/from_prs.py --limit 100      # scan; writes bench/selfhost/pr_tasks.json
    python3 bench/selfhost/run.py --selftest --prs      # prove each reviewed task
    ~/.cache/mentat/gpu-run.sh bench-prs python3 bench/selfhost/run.py --prs --out ~/.cache/mentat-bench/results/<name>

For each merged PR that changed `tests/test_*.py` and some code (at most 12 code files):

- `base` = the merge commit's parent; `reference_commit` = the merge commit (the author's real fix).
- `hidden` = the PR's test files as merged. `check` = pytest on the **fail-to-pass** tests only: those that
  fail on base (with the new test files copied in) and pass on the merge commit. A PR with none is skipped.
- `prompt` is drafted from the linked issue (the problem, written before the fix), with code blocks, file
  pointers and "how to fix" sentences dropped, else from the PR title. `new_names` lists names the tests call
  that don't exist on base (the interface): the prompt must state them, or the task tests guessing, not skill.
- Drafts have `"reviewed": false` and don't run. A reviewer rewrites the prompt in the person's words (the
  problem and the interface, never the fix) and sets `"reviewed": true`; later scans keep reviewed entries.

`run.py --prs` runs the reviewed PR tasks; they stay out of the 15-task suite so its numbers compare across runs.

## Rules from the gap (Dec 18)

`bench/selfhost/gap_rules.py RESULTS [--claude CLAUDE_RESULTS] [--writer claude|ollama:MODEL] [--apply]` takes
each task mentat failed that Claude or agy solved (the Claude run's passing diff, or the merged PR of a PR task)
and puts the two attempts side by side: category, tool steps, files read more than once, files touched, final
words, the failing check. A writer model proposes one general rule per gap, or NONE with the existing rule that
already covers it. Output: `RESULTS/proposed-rules.md`. `--apply` appends the rules to `.mentat/rules.md` only
while it stays under 3000 characters and lists the rest as over budget. Rules are reviewed in the PR before merge.


### First run on the PR tasks (Dec 18, odin, gemma4:12b, harness 6c9cfec, review on)

**0/6 passed.** Claude or agy solved each one in the merged PR. `~/.cache/mentat-bench/results/20261218-0041-prs-baseline`.

| task | category | s | tools | gap (gap_rules.py, Claude as writer) |
| --- | --- | --- | --- | --- |
| pr150 | wrong_fix | 316 | 25 | an edit indented line 1 of agent.py; never imported it, so every test module failed to load |
| pr146 | no_change | 512 | 36 | read orchestrator.py 23 times, tried a whole-file write, reverted, no diff |
| pr143 | timeout | 900 | 47 | left an IndentationError in agent.py, spent the time on a scratch script |
| pr109 | wrong_fix | 486 | 58 | top-level `import yaml` (not a dependency) broke every test import |
| pr107 | timeout | 900 | 80 | broad new try/except broke 23 tests, then 38 re-reads instead of undoing |
| pr49 | timeout | 900 | 105 | deleted a working function, added `import ssh_mod`, 48 re-reads, tests only at the end |

Four of six left agent.py unimportable. Rules 17 and 18 in `.mentat/rules.md` come from these gaps; the
`POKA_YOKE` switch covers the syntax half in the harness. Feature-sized PR tasks are much harder than the 15-task
suite (73%): use them to see where the harness breaks, not as the release gate.

## Small-context switches and the smoke set (Dec 18)

Two experimental harness switches, both off by default, aimed at the Dec 17 failures (#159 grep flailing,
#160 re-reading masked output):

- `--working-memory` / `MENTAT_WORKING_MEMORY=1` (src/mentat/memory.py): every tool result is distilled into
  a one-line fact when it arrives. When the context passes 75%, the run is rebuilt instead of trimmed: the
  system prompt, history and task stay first (Ollama's prefix cache still hits), then one note with the goal,
  the plan and the facts, then the last steps verbatim.
- `--code-map` / `MENTAT_CODE_MAP=1` (src/mentat/codemap.py): a `find_symbol(symbol)` tool that returns a
  definition's file:line range and its call sites in one call, from an index refreshed by mtime. A grep of a
  code name through run_command gets a one-line pointer to the definition prepended.

Smoke set (`run.py --smoke`): reviewer-family, env-local, checks-bash (the Dec 17 failures) and
always-allow, a replay of the Dec 17 evening dogfood task (base eaee84a; its reference is the real fix,
357b162). always-allow is outside the 15-task suite so the suite stays comparable; use `--only` or `--smoke`.

Old vs new on the same harness, review off so the switches are what's measured:

    python3 bench/selfhost/run.py --harness H --smoke --reviewer off --working-memory --code-map --out .../smoke-new
    python3 bench/selfhost/run.py --harness H --smoke --reviewer off --out .../smoke-old

## Harness switches (Dec 18)

Nine experiments in `src/mentat/switches.py`, each off by default, each one env var (`MENTAT_<NAME>=1`, inherited by
workers) or `run.py --switch NAME[,NAME]` (the others are forced off). None depends on the model.

| switch | what it does | aimed at |
| --- | --- | --- |
| `READ_LEDGER` | a re-read of an unchanged range returns "UNCHANGED since step N" plus a 3-line summary; asking again right away returns the text | re-reading loops (#160) |
| `TEST_FIRST` | code edits are refused until `set_check(command)` names a check that fails now (test files may be written first; `set_check(none=reason)` waives it); the final answer is sent back while the check fails (twice at most) | "done" without proof |
| `STRATEGY_SWAP` | a loop nudge carries one concrete different approach for what is looping (search, read, edit, command), never the same twice, and replaces the stop twice; repeated check failures get one too | flailing (#122, #159) |
| `POKA_YOKE` | an edit that would break a .py/.json/.yml/.js file's syntax is refused unsaved (repairs of already-broken files are allowed); a command failing on a missing path gets the closest real path | broken edits, wrong paths |
| `TRAILS` | failed searches, failed edits, loops and failing checks are noted in `.git/mentat-trails.jsonl` for a day; the next attempt at a similar task (retry, fresh worker) starts with them | retries starting from zero |
| `POSITION_FIX` | every 8 tool calls the harness adds a 2-line note: goal, plan, files edited, last command result, look-ups vs edits | drift |
| `INTENT` | worker briefs become goal (the person's words), done-when and limits, plus "act on the goal when a plan step doesn't fit" | brittle plans |
| `CHECKLISTS` | the first edit is refused once with a 3-item pre-edit checklist; the first final answer is sent back once with a 3-item pre-done checklist | spec misses, scratch files |
| `TRIPWIRES` | every 15 tool calls with no saved edit, the reviewer model (nemotron-3-nano:4b) answers 3 fixed yes/no questions about a code-built fact packet; code trips on "repeating itself": first a plan/edit-now note, then a stop (docs/tripwires.md) | circling with no edit (#296, self-fix #8) |

### Guards (#382, Dec 19)

Code guards in `src/mentat/guards.py`, each `MENTAT_<NAME>=off|shadow|on`. Shadow leaves the run unchanged and only
records a trip in its trace (`<name>_shadow`, docs/trace-schema.md). In the bench, `--switch EMPTY_DONE` (or a
`--sweep` arm) turns one on; unnamed guards run in shadow (AUTO_NOTES off), so every run records where they would
have spoken. Test one guard per arm, and compare pass rates on the tasks where the shadow arm tripped (paired):
trips are rare, so whole-set pass rates hide the effect.

- `EMPTY_DONE` (default shadow): the reply claims a change, but nothing changed in the task (no saved edit, no
  tool or command that may write, whatever its exit code). It is asked once to make it or say nothing was needed.
  Not for questions.
- `TRIMMED_REREAD` (default shadow): a read of lines whose output was removed to save space, file unchanged, gets
  the saved note first; the same read again gets the text. Off while `READ_LEDGER` is on.
- `AUTO_NOTES` (default off): working-memory facts replace removed output, and after a compaction the newest 20
  are added to the task message (trip `auto_notes`). Does nothing while `WORKING_MEMORY` is on.

### Edit checks and factual reports (on by default, Dec 18 review items 1 and 3)

Not switches: they move checks out of the model into the harness, which is what helped so far.

- **Edit check** (`src/mentat/edittx.py`): each saved edit is compiled (Python, `node --check`, JSON), imported when
  it is a package module, and its nearest test file (`tests/test_<stem>.py`) runs before and after. An edit that
  breaks something that worked is undone and the model gets `REVERTED: ...` with the error. A new failing test in a
  test file is allowed (red step). About 3 s per edit of `agent.py`. A/B: `run.py --edit-check off`.
- **Factual reports** (`src/mentat/facts.py`): the worker report the person reads lists files changed (+/- on
  disk), edits undone, checks and their real results, commits and push state from git, the PR link from `gh`'s
  output. The model's text is cut to a short why, and a sentence claiming a push, commit, PR, merge or passing
  tests that nothing backs is removed and named. PR text (`prtext.compose`) lists the diff's files with the model's
  bullets as notes under them.

### How a switch earns "on"

1. **Noise:** run the baseline (all off) 3 times on the screen set; a task that flips between runs is noisy.
2. **Paired runs:** same tasks, same harness commit, only the switch differs. Count fail→pass and pass→fail per task.
3. **Screen, then confirm:** screen each switch once on the tasks that fail today (`--smoke` plus the failing `--prs`
   tasks). Survivors run on the 15-task suite 3 times.
4. **Keep it** only if net flips (fail→pass minus pass→fail) are **+2 or better** across the repeats, the median wall
   time of passing tasks rises **20% at most**, and tool calls don't rise.
5. **Held out:** re-test winners on PR tasks that weren't used to pick them.
6. **Another model:** run the winners once on qwen3.5:9b.
7. **Stacked:** run all winners together; keep the stack only if it beats the best single switch.

Every run goes through `~/.cache/mentat/gpu-run.sh <name> <cmd>`. Results are added below as runs finish.

### Screening, round 1 (Dec 18, rented RTX 4090s, gemma4:12b, mentat b659c1a, review off)

10 tasks: reviewer-family, env-local, checks-bash, always-allow and the 6 PR tasks. P = pass.

| task | base1 | base2 | base3 | READ_LEDGER | TEST_FIRST | STRATEGY_SWAP | INTENT | POSITION_FIX |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| reviewer-family | P | . | P | P | . | P | . | P |
| env-local | P | P | . | . | P | P | P | P |
| checks-bash | P | P | P | P | . | P | P | P |
| always-allow, pr150, pr146, pr143, pr109, pr107 | . | . | . | . | . | . | . | . |
| pr49 | . | (not run) | P | . | . | . | . | . |
| **passed** | **3/10** | 2/9 | 3/10 | 2/10 | 1/10 | 3/10 | 2/10 | 3/10 |
| tool calls (sum) | 822 | 1056 | 791 | 1329 | 1190 | 1700 | 885 | 1117 |

- Noise: the three baselines differ on 3 of the 4 tasks that ever pass, so a one-task difference means nothing.
- No switch reaches net +2. READ_LEDGER and TEST_FIRST look worse (2/10 and 1/10, 45-60% more tool calls);
  STRATEGY_SWAP and POSITION_FIX equal the baseline with more tool calls. None goes on.
- The screen set barely discriminates: 6 tasks never pass in any configuration (feature-sized PR tasks), so
  only 4 tasks can move. A better screen set needs more tasks of the env-local/checks-bash size.
- POKA_YOKE, TRAILS and CHECKLISTS weren't measured: their boxes crashed before setup (a transient empty ssh
  URL in vast.py). Spend for the round: about $5.30 including the failed boxes.

### Screening, round 2 (Dec 18 afternoon, same tasks, commit and settings)

| task | TRAILS | POKA_YOKE | CHECKLISTS |
| --- | --- | --- | --- |
| reviewer-family | P | P | . |
| env-local | P | . | . |
| checks-bash | P | P | P |
| always-allow | . | . | . |
| pr150, pr146 | . | . | (not run) |
| pr143, pr109, pr107, pr49 | . | (not run) | (not run) |
| **passed** | 3/10 | 2/6 | 1/4 |
| tool calls (sum) | 1225 | 793 | 673 |

- TRAILS equals the baseline (3/10) with about 45% more tool calls than base1/base3. Not on.
- POKA_YOKE and CHECKLISTS: both boxes (same host) vanished at 64 min, so they ran 6 and 4 tasks. The missing
  tasks never pass in any configuration, so POKA_YOKE is about baseline; CHECKLISTS missed reviewer-family and
  env-local, which baselines pass 2 of 3 times. Neither reaches net +2. Not on.
- All 8 switches screened: none goes on, and there is nothing to confirm on the 15-task suite. Round 2 spend
  about $1.80.

### Auto-compaction point (Dec 18, rented RTX 5090s, mentat 01b6611, same 10 tasks, review off)

`run.py --compact-at` (MENTAT_COMPACT_AT). 85% is the default.

| task | 60% | 75% | 85% |
| --- | --- | --- | --- |
| reviewer-family | P | P | . |
| env-local | P | . | P |
| checks-bash | P | P | P |
| always-allow, pr150, pr146, pr143, pr109 | . | . | . |
| pr107 | . | (not run) | . |
| pr49 | . | (not run) | P |
| **passed** | 3/10 | 2/8 | 3/10 |
| tool calls (sum) | 727 | 957 | 573 |
| compactions (tasks with one) | 8 | 7 | 2 |

- No difference beyond noise: every setting passes the same 2-3 small tasks, as the baselines do. 85% stays.
- Compacting earlier did happen far more often (8 tasks vs 2) without helping or hurting passes.
- The 75% box was stopped 2 tasks early by a wrong cap reading (Vast's late billing of other boxes; fixed in
  PR 262). Spend about $1.45.


## Hardware tiers and the reviewer (Dec 18, rented, mentat 1c4bfa7, #123)

Same 6 tasks on every box: dots-amber, retry-tooltip, reviewer-star-bullets, env-local, plan-checkbox and
test-env-file. Review is off unless the row says otherwise. Tiers are simulated with `run.py --hardware`, which
sets `MENTAT_HW`, `MENTAT_VRAM_GB` and `MENTAT_NUM_GPU=0` for the CPU tier. Results are in
`~/.cache/mentat-bench/results/<run>-vast-<tier>`.

| run | card | model | passed | median s (passing) | cost |
| --- | --- | --- | --- | --- | --- |
| tier8-a (small, 8 GB) | RTX 3070 | qwen3.5:4b | 3/6 | 46 | $0.05 |
| tier10-a (small, 10 GB) | RTX 3080 | qwen3.5:9b | 5/6 | 50 | $0.05 |
| tier12-a (full) | RTX 3060 12 GB | gemma4:12b | 5/6 | 96 | $0.07 |
| tiercpu-b (cpu) | 3060, `num_gpu 0` | qwen3.5:4b | 0/6 | - (all hang) | $0.11 |
| 3090-12b-a | RTX 3090 | gemma4:12b | 5/6 | 66 | $0.08 |
| 3090-31b-a | RTX 3090 | gemma4:31b | 5/6 | 61 | $0.06 |
| big31-a | RTX 5090 | gemma4:31b | 5/6 | 38 | $0.18 |

- **Pass rate does not move with model size on this set.** gemma4:31b and gemma4:12b both pass 5/6, and
  plan-checkbox fails everywhere (wrong_fix). A bigger card buys speed: the 5090 is about 2.5x and the 3090 about
  1.5x a 3060 12 GB. There is no comparable odin (4060 Ti) run of this exact set and harness.
- **Tier cut-offs hold.** 10 GB with qwen3.5:9b matches the full tier at 5/6. 8 GB with qwen3.5:4b drops to 3/6,
  so it stays usable but weak.
- **CPU tier:** every task failed with `error talking to Ollama: timed out` at 180 s. That was the orchestrator's
  first call, still reading the prompt. On the CPU tier, `hardware.apply_env` now sets `MENTAT_SLOW=6`, which
  stretches the Ollama waits: 180 s to 18 min for the orchestrator, and 15 min to 90 min for the worker stream.
  Not re-measured yet.
- **Reviewer:** revab-qwen3b (RTX 4090, gemma4:12b, `--reviewer qwen3:4b`) ran 15 tasks and passed 14. The
  reviewer answered PASS on all 15 in about 0.3 s, including plan-checkbox, which failed. Its review-off pair
  failed setup, so there is no same-box baseline. Offline (`bench/selfhost/review_eval.py`, 15 good and 22 bad
  diffs), qwen3:4b caught 10/22 and flagged 1/15 good ones. qwen3.5:4b caught 20/22 but flagged 11/15, which is
  too noisy. Default: **review off**
  (`--reviewer` and `mentat.reviewer`). `auto` picks nemotron-3-nano:4b when it is installed (the person's choice on Dec 18: in the repeated verdict eval it caught 13/22 broken diffs and flagged 2/15 good ones), else qwen3:4b, on a full-tier GPU. The reviewer only advises: its points go to the worker for one fix-up run. Whether that helps (stage two, `review_eval.py --fixup`) is not measured yet, so the default stays off. To swap in the sharper but noisier one, name it: `--reviewer qwen3.5:4b` or the `mentat.reviewer` setting.


## Baseline tier: a normal laptop (8 GB RAM, no GPU) (Dec 18 retries, rented, mentat 6969ea4, #271)

mentat's baseline hardware is a normal laptop with 8 GB RAM and no GPU. Two retries aimed at it, same 6 tasks,
review off. Results are in `~/.cache/mentat-bench/results/<run>-vast-low`.

| run | plan | box | model | passed | what happened | cost |
| --- | --- | --- | --- | --- | --- | --- |
| nano-cpu | 5293a1273c | 3060 box, `num_gpu 0`, Xeon E5-2620 v3 | nemotron-3-nano:4b | 0/6 | all hang: no output for 300 s, 0 tool calls | $0.09 |
| nano-8gb | 5293a1273c | 3060, 8 GB VRAM tier (GPU on) | nemotron-3-nano:4b | 0/6 | all no_change in 11-49 s | $0.06 |
| cpuq-a | 9a0d805fb4 | 3060 box | qwen3.5:4b | not run | aborted at install, 12 min with 0 GB of the model | $0.04 |

- **No CPU result yet.** The bench ends a task after 300 silent seconds (`run.py --hang`, default 300). That cut
  every CPU task during the first call, before `MENTAT_SLOW=6` (18 min orchestrator wait) could matter. The CPU
  fix is still not measured. A re-run needs `--hang 1800`.
- **Speed on a laptop:** a 6-core 2014 Xeon could not answer the first prompt in 5 minutes. A normal laptop's CPU
  is in the same range, so expect 5+ minutes per model call at today's prompt size. That is too slow for the
  agent loop until the prompt shrinks.
- **nemotron-3-nano:4b edits nothing** even with a GPU. In reviewer-star-bullets its final answer was a raw
  `<tool_call><function=search>` block that mentat did not run, so its tool-call format is not parsed.
- **RAM was not measured.** The rented boxes are GPU hosts with far more than 8 GB of RAM, and the bench records
  no peak RAM. Ollama reported nemotron-3-nano:4b at 3.2 GB loaded with a 32k context. That plausibly fits in
  8 GB beside VS Code, but it is not proven. RAM sampling is in draft PR 317.
- Spent $0.19 on the three boxes. Next run (needs approval): plan a39b703bd5, CPU tier with `--hang 1800`, one box
  each for nemotron-3-nano:4b and qwen3.5:4b, ~$0.22 likely, $1.50 ceiling.

## Held-out tasks (Dec 19)

The 15 repo tasks are at ceiling: Sonnet and Haiku both pass 15/15 (#366). `pr_tasks.json` entries with `"heldout": true`
are harder tasks from real merged PRs (Dec 18-19 bugs mentat hit on itself): several files, hidden fail-to-pass tests, and a
prompt written from the problem, naming only the interface the tests call and the exact strings they assert.
`run.py --heldout` runs just those.

Rules: never tune a prompt, rule or switch against these tasks (screen on the 15 repo tasks, confirm here). A prompt may be
fixed only when a Claude run shows the spec was missing something the tests need, and the fix goes in the same PR as a note.
Proof: `run.py --selftest --only <ids>` (fails on base, passes on the PR's merge commit). The full-suite regression check also
runs; `tests/test_hang_regressions.py::test_silent_command_times_out_and_kills_children` fails in some sandboxes (cloud
containers), not because of a task.
