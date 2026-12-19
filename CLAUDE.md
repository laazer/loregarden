# CLAUDE.md

Repository-level operating manual for Claude Code and other coding agents working in
**loregarden**. For *where things are* (structure, code map, commands), read `AGENTS.md`.

## General Guidelines

1. **Ask, don't assume.** If something is unclear, ask before writing a line. When running unattended, pick the most reasonable interpretation, proceed, and put the question to the operator with `loregarden_ask_operator` (naming that interpretation as the default) rather than blocking.
2. **Simplest solution for simple problems**, better solutions for hard ones. Do not add flexibility nothing needs yet.
3. **Don't touch unrelated code**, but do surface smells you find as a separate issue.
4. **Flag uncertainty explicitly.** A small, low-risk experiment beats a confident guess.
5. **Verify before reporting.** See *Verify, don't infer* below.
6. **Take a worked answer over an invented one.** Where a well-run system has already solved a problem we have, adopt its answer unless you can say why ours differs, and record a rejected answer with that reason. A borrowed answer is a claim until you read it at source: name the `owner/repo`, file and commit you read in a `## Prior art — …` block in the ticket's **"Prior art — reference survey"** document (`loregarden_write_document`, kind `finding`), never in the description and never as a markdown file in the tree. `agent_context/skills/reference-survey/references/writing-findings.md` has the write path.

## Output economy

Tokens are the budget: this control plane pays for every agent turn.

1. **Be terse.** No preamble, no filler, no restating the request. Match reply length to the task.
2. **Prefer structure over prose.** Tables, lists, or JSON; long reports go to `loregarden_attach_artifact`, never the response body.
3. **Read narrowly.** Fetch the lines and files you need. Prefer targeted search and `loregarden_get_ticket` over broad greps.

Never trade correctness, tests, or required evidence for brevity.

## Project Overview

Loregarden is an Agent SDLC IDE, a local control plane that orchestrates multi-agent
development. Tickets live in SQLite, are run through configurable TDD pipelines by CLI agents,
are gated by an approval inbox, and are exposed over MCP.

- **Backend:** FastAPI 0.115 + SQLModel 0.0.22 + Pydantic **v2** on SQLite, Python 3.11
- **Frontend:** React 19 + TypeScript 6 + Vite 8, Zustand 5, **Jest 30**, **oxlint**
- **Desktop:** Tauri 2
- **Agents:** Claude Code / Cursor CLI subprocesses, driven over MCP

There is no game engine here. Hive (`client/src/lib/hive/`, `client/src/components/dashboard/hive/`)
is an ordinary React/canvas visualization of agent activity, and its tickets belong here.

## The database is the source of truth

Tickets, workflow templates, learnings, checkpoints, and artifacts live in the database or the
workspace vault, **never in repo files**. Reach them through the `loregarden_*` MCP tools;
`agent_context/agents/common_assets/loregarden_mcp_v1.md` is the full guide.

- There is **no ticket markdown**. Use `loregarden_get_ticket`.
- `agent_context/workflows/*.yaml` is **v1-era**. Live stages are `workflow_templates.stages_json`.
- **Never write a report, summary, findings, spec, or stage-completion `.md`.** Loregarden reads
  none of them and the orchestrator sweeps them into an unrelated commit. Reports →
  `loregarden_attach_artifact`, decisions → `loregarden_complete_stage`, assumptions →
  `loregarden_append_checkpoint`, learnings → `loregarden_append_learning`.
- **No MCP tools attached, or the server is down?** Every tool is a CLI command:
  `./scripts/loregarden-cli.sh mcp call <tool> key=value…` (`mcp list` / `mcp describe <tool>`).
  Reads work from any checkout; a write from the primary checkout is refused, naming three commands. A read from a worktree whose branch adds a migration main has not landed fails on the schema the live database lacks, and says so, naming the migrations and the remedy.
- **Never raw SQLite writes.** If you think you need one, you need a tool. Name a ticket by its
  `external_id` (`lg-verdict-outcome-137`), never a bare number: `ticket_number` is unique only
  within a workspace. Timestamps are UTC from `models.domain.enums.utcnow`, written through the ORM.

Writing real source code and real test files is still the job; the rule is about *reports about* the work.

Registering and bootstrapping another workspace, and installing its hooks and docs, is in
`docs/workspaces.md`. Changing a gate needs no reinstall: every workspace calls
`.lefthook/scripts/workspace-gates.sh`, which holds the only list of gates.

## No silent failures

A failure nobody sees is worse than a crash: an unattended run that dies unnoticed keeps
*looking* alive.

**The rule.** An error may only be suppressed when it is transient, auto-repairable, or
retryable, or when it is expected *and* a real alternate path performs the function, in which
case the failure must still be surfaced. Everything else must be observable:

- **Backend:** re-raise, log at `warning`/`exception` (never `debug`/`info`, which are below the
  default handler level), or return a failure-carrying result (`GateRunResult(ok=False, …)`,
  `HealthResult(ok=False, error=…)`, `CheckerResult`, a `DoctorFinding`). Anything on a run's
  path should also reach `event_hub` / `websocket_events`.
- **Frontend:** `describeError` → `pushToast`, or state you actually render. Never a bare `console.error`.
- **Never** return `False`/`[]`/`{}`/`""` on failure from a function that returns that on
  success. Never discard a `run_git(..., check=False)` result.

**Waivers** say so on the line, with a real reason; the marker alone waives nothing:

    except FileNotFoundError:  # silent-ok: cache warm is best-effort; next read repopulates
    } catch { /* silent-ok: probe only; the poll re-checks in 2s */ }

`# py-silent: allow - <reason>` is the same waiver, older spelling.

`py_silent_except_check.py` and `ts_no_silent_failures_check.cjs` enforce this, diff-scoped, in
all three gate locations; ruff adds `BLE`, `TRY400`, `S110`/`S112`.

## The person using it

The sibling failure is an *experience* nobody decided: green tests, and the operator gets a
blank pane or a spinner that never explains itself. The rules are in
**`agent_context/agents/common_assets/ux_surfaces_v1.md`**; read it before changing anything a
person sees. In short:

1. **Purpose before shape:** the question it answers, the action it leads to, and what it looks
   like on real data (live database read-only, or `task sandbox`, never a fixture).
2. **The same three answers go in the PR:** a PR touching `client/src/pages` or
   `client/src/components` needs a `## User-facing surfaces` section (**Question:**, **Action:**,
   **Real data:**, or **No user-visible change:** with a reason; see
   `.github/pull_request_template.md`). A CI check and a `PreToolUse` hook refuse a PR without
   it, and `gh pr create --body`/`--body-file` never shows you that template.
3. **Layout follows the question;** a table is a real `<table>`; forms of two or more fields and
   every import open in a `ModalShell`.
4. **All five states are decided:** loading, empty, error, slow or in flight, keyboard and focus.

`ts_ux_states_check.cjs` enforces what it can see, waived with `ux-ok:` plus a reason a reviewer checks.

## Verify, don't infer

Several tables record only part of the story:

- **Auto-approved tool calls write no `approvals` row.** Zero rows means never called on an
  `auto_approve=0` run, not never called.
- **`alwaysApply: true`** in prompt frontmatter does nothing. A common asset reaches an agent only
  if its role says to read it, or `agents/executors/cli.py` embeds it.
- **The YAML workflows are a decoy.** Read `workflow_templates` from the DB.

When a query result would change your recommendation, exercise the real code path against the
real data first.

## Diagnose intermittent failures; do not re-roll them

A test that fails under the hook and passes alone is a diagnosis task. Retrying hoping for green
is the most expensive thing an agent can do here.

1. **Find the first failure, not the loudest.** Cascades dominate output; read the first `●` in each failing file.
2. **Read the failure's own words.** `Exceeded timeout of N ms` names its cause.
3. **Find the quantity that separates pass from fail:** wall-clock, worker count, ordering, `--changedSince` base.
4. **Rule out your change with an import path, not a feeling:** `grep -rl <module> client/src`.
5. **Distinguish slow from hung.** Only slow is fixed by a timeout.

State what you could not determine. "It passed on retry" is not a diagnosis.

## Agent Checkpoints (Autopilot / Autonomous Agents)

Unattended, at a decision a human would make: ask with `loregarden_ask_operator`, naming the
default you proceed on, and continue. `loregarden_append_checkpoint` is for an assumption nobody
needs to answer. Genuinely blocked: `loregarden_block_ticket` and stop.

Before editing tests, run the relevant tests **once** for the pre-existing failure baseline and
record it with `loregarden_append_checkpoint`. Never claim a green suite you did not verify.

## Code review agents

The rules are in **`agent_context/agents/common_assets/code_review_rules_v1.md`**; read it before
reviewing, and before writing code you want to pass review. Never skip:

- Review **organization first, then best practices**; report **Critical → High → Medium**, omit
  Low; a reject names an unmet criterion.
- **Every waiver on a changed line is a claim to verify.** A false `silent-ok:` is **Critical**;
  a false `ux-ok:` is **High**.

Return the review in your response, or via `loregarden_attach_artifact`; never as a markdown file.

**The gates run in three places** from one copy in `.lefthook/scripts/`, dispatched by
`workspace-gates.sh`: **pre-commit** on staged files; **orchestration** on every stage transition,
from `gates.commands` in `agent_context/orchestration/*.yaml`, with `--scope worktree`; and
**on demand** via `loregarden_check_organization workspace_slug=<slug>
action=check scope=worktree`, which tells you what the gate will say before you spend a stage.

## Knowing when a ticket is done

Done means the **acceptance criteria** are met, not that reviewers stopped finding things.

- **A reject needs a named unmet criterion.** A real defect no criterion covers is a new ticket:
  file it and pass. An empty `unmet_criteria` on a reject means the ticket is finished.
- **Honor the loop cap.** `MAX_REWORK_REROUTES = 3` (`services/rework_feedback.py`) blocks a third
  bounce to one stage. A `loregarden_requeue_ticket` reason names the unmet criterion; "reviewers
  found more defects" is what the cap exists to stop.
- **Budget rounds when the ticket starts,** not at round four.
- **A defect family is not a ticket.** Ship the invariant, add a property-based or conformance
  test that generates the space, file the enumeration, and stop. Three falsified framings are
  evidence about the method.
- **A criterion is one behaviour a test can pin,** at most 600 characters (`MAX_CRITERION_CHARS`).
  A class of defects gets one criterion and one test that covers every instance; decisions,
  cases and censuses go in an artifact the criterion names. Lengthening criteria at the
  12-criterion cap is the same growth where no count sees it.

## A finding is a claim until it is runnable

A filed defect records a claim as of a commit, and nothing re-tests it. So put a reproducible
defect's repro in `server/tests/test_open_defect_repros.py`, asserting the behavior the code
**should** have, marked `@pytest.mark.xfail(strict=True, reason="<ticket-id> — open: …")`. When
anyone fixes it, XPASS turns the suite red, and the fixer closes the ticket and moves the test
into its permanent suite.

**Build the fixture in a pytest fixture, not the test body:** `xfail` swallows call-phase
failures, so broken setup looks like a healthy open defect. Check a new repro once with
`pytest --runxfail`: it must fail on *your* assertion. A finding you could not reproduce is still
worth filing; say it was reasoned, not observed.

## Fixing a bad state

A fix for a bad state (a row, ticket, card or stage that should not be the way it is) has four
jobs; doing one is a quarter of a fix. `docs/fixing-a-bad-state.md` has the details and what checks each.

1. **Existing.** Repair the rows already in the state on the live database (a migration, or a
   repair at boot), or show by read-only query and count that there are none.
2. **Re-entry.** Register an invariant in `services/invariant_registry.py`: detector, repair,
   re-entry policy (`DEFECT` or `EXPECTED`, or report-only when only a person can resolve it).
3. **Prevention.** The guard at every writer and a test proving it, named as `prevented_by` and
   in the PR as `path/to/test_x.py::test_name` (a client fix: a literal jest test name).
4. **Learning.** Why the state was reachable, as a rule the next change can use.

A fix that leaves nothing persisted says `**Not a state bug:** <reason>`; a state the code cannot
read back says `no detector: <reason>`. Both are claims a reviewer checks.

## Workflow discipline

- **The orchestrator commits the entire working tree** when a stage finishes, unrelated work
  included. Do not hand-edit files while an orchestration runs; if you must, expect the sweep
  and check `git log -p` afterwards.
- **A worktree build never migrates the live database.** `db/shared_database_guard.py` refuses a
  migration `origin/main` does not ship; use the MCP tools or a checkout of main, never `--allow-stale`.
- **Backend edits need a reload:** `./scripts/reload-backend.sh`, which refuses a build that does
  not import and keeps the previous one serving. Output: `data/dev-server/server.log`.
- **Pushing from a worktree** is safe: the hook unsets `GIT_DIR`/`GIT_WORK_TREE`. Scrub them
  yourself only when invoking pytest from a context that already sets them.
- **Pre-push runs the tests nearest your commits,** not the full suite; CI and the merge queue run
  everything, so a green push predicts CI rather than proves it. Commit before the run you want
  counted. `LOREGARDEN_FULL_TESTS=1` forces the full run.
- **Land a PR through the merge queue, not `gh pr merge`:** `loregarden_enqueue_merge
  pr_number=<n> workspace_slug=loregarden`, then wait with `./scripts/loregarden-cli.sh merge-queue
  wait <entry-id>` in the background, never a polling loop.
- Use `task dev` / `task server` / `task client`. Do not start servers ad-hoc, and never
  point a second server at the live database: use a sandbox (`loregarden_launch_instance`,
  database `snapshot`, or `task sandbox`).

Test selection, budgets and limits, the queue's behavior, and how the dev server follows main
are in `docs/pushing-and-landing.md`.

## A gate you tripped is yours to fix

The gates encode decided standards; tripping one is part of your change. Fix the cause. Never
ask which gate to skip, and never `--no-verify`, `LEFTHOOK=0`, `LEFTHOOK_EXCLUDE`, `git commit -n`
or `git -c core.hooksPath=…` (a `PreToolUse` hook denies them in Claude and Cursor runs;
Codex and opencode runs get no such hook, so there the rule is yours alone).

That includes **a file already over a limit before you touched it**: the size, complexity and
organization gates run on the whole staged file, so editing one line makes its cap yours.
Extract the cohesive piece, let `tsc`/`pytest` prove the seam, and say in the PR why.

- **Do not trade one gate for another** (a `getattr`/`setattr` table that passes complexity trips
  organization; use `model_dump(exclude_none=True)` into `sqlmodel_update`).
- **Run the gate directly:** `.lefthook/scripts/*` take `--scope worktree`.

## Anti-patterns

See `AGENTS.md` → *Anti-patterns*. In short: no report markdown, no ticket-file hunting, no
editing v1 YAML expecting an effect, no ticket IDs in filenames, no defensive normalization, no
hand-edits during an orchestration, no retrying a failing push in place of diagnosing it, no
asking which gate to skip, no fix for a bad state without its invariant, and no user-facing
change that names none of the five states.

## Thresholds

<!-- loregarden:thresholds:begin -->
### Thresholds, generated from the registry

46 registered rows: 40 read their live value out of the code, 6 are enforced by no constant, 7 are not evaluated. Re-run `python scripts/generate_threshold_docs.py` after editing a threshold; `server/tests/test_threshold_docs.py::test_generated_block_is_current` fails otherwise, because a stale block tells an agent a number the code does not enforce.

| Where it lives | Key | Value | Provenance | May change when | Re-run after | Cannot see |
|---|---|---|---|---|---|---|
| `.lefthook/scripts/capacity-run.sh:EXIT_QUEUE_STALLED` | `EXIT_QUEUE_STALLED` | 75 exit code | external source — https://man.freebsd.org/cgi/man.cgi?query=sysexits | never without changing every caller that reads it as 'the line stopped moving' | `server/tests/test_capacity_run_wrapper.py::test_the_stall_timeout_is_passed_to_the_cli` | whether the holder ahead is hung or merely slow |
| `.lefthook/scripts/push-base.sh:LOREGARDEN_LAND_TEST_FILES` | `LOREGARDEN_LAND_TEST_FILES` | 300 files | measured — measured 2026-11-27 over this machine's land runs: at their per-file cost this many files is about half the wall limit, beside jest and lint | raise it only together with the wall limit it has to fit inside; the merge queue runs CI's full suite on what the cap leaves out | `server/tests/test_pytest_target_selection.py::test_a_landing_takes_its_file_budget_from_the_environment_and_ignores_the_pushes` | whether the files it left out are the ones the landing can break |
| `.lefthook/scripts/push-base.sh:LOREGARDEN_PUSH_TEST_FILES` | `LOREGARDEN_PUSH_TEST_FILES` | 40 files | reasoned — the nearest forty files fit inside the push budget on this machine | raise it only together with the push budget it has to fit inside | `server/tests/test_pytest_target_selection.py::test_mappable_change_is_narrowed` | whether the files it chose are the ones the change can break |
| `.lefthook/scripts/server-tests.sh:LOREGARDEN_PUSH_BUDGET_SECONDS` | `LOREGARDEN_PUSH_BUDGET_SECONDS` | 300 seconds | reasoned — a push a person waits for, measured against the median hook run | raise it only when the median push genuinely needs longer; it is a report, not a kill | `server/tests/test_push_run_log.py::test_the_report_counts_fallbacks_and_the_median_over_the_window` | whether the suite it ran was the one the diff reaches |
| `.lefthook/scripts/server-tests.sh:LOREGARDEN_TEST_WALL_LIMIT_SECONDS` | `LOREGARDEN_TEST_WALL_LIMIT_SECONDS` | 1800 seconds | reasoned — a hook run past half an hour is hung rather than slow | lower it when the suite gets faster; raising it hides a hang | `server/tests/test_wall_limit.py::test_a_run_past_the_limit_is_stopped_and_names_its_slowest_files` | whether a run under the limit was slow for a reason worth fixing |
| `.lefthook/scripts/stage_test_budget.py:STAGE_TEST_BUDGET_SECONDS` | `STAGE_TEST_BUDGET_SECONDS` | 2 seconds | measured — measured 2026-12-19 at load average 72-160 on 10 CPUs: 30 tests from CI's 0.4-5s call band took a median 0.79x their CI time here (p90 2.9x, worst 4.7x); none CI timed under 0.65s went over it, and at the median it is about half the CI ceiling | only with a new measurement of this machine's time against CI's for the same tests; it has no load factor, so it must leave the CI ceiling's headroom on a loaded machine | `server/tests/test_stage_test_budget.py::test_a_slow_changed_test_refuses_the_stage_naming_it_its_time_and_the_rule` | whether a test under it will meet first-touch work on a CI runner, or a test the stage did not change has grown slow |
| `.lefthook/scripts/ts_motion_check.cjs:UI_DURATION_CEILING_MS` | `UI_DURATION_CEILING_MS` | 400 ms | external source — https://github.com/laazer/lore-eden/blob/main/packages/ui/tokens/specs.ts | change the token set in @lore-eden/ui first; this mirrors it | `server/tests/test_motion_gate.py::test_a_hardcoded_ui_duration_names_its_token` | whether the motion under the ceiling reads as deliberate |
| `.lefthook/scripts/ts_organization_check.cjs:MAX_FILE_LINES` | `MAX_FILE_LINES` | 1200 lines | reasoned — a module past this has stopped being one thing, measured against this tree | split the file instead; the gate exists to make that the cheaper move | `server/tests/test_organization_file_length_gate.py::test_production_cap_is_unchanged` | whether the lines under the cap are cohesive |
| `.lefthook/scripts/workspace-gates.sh:EX_UNAVAILABLE` | `EX_UNAVAILABLE` | 69 exit code | external source — https://man.freebsd.org/cgi/man.cgi?query=sysexits | never: sysexits defines it, and gate_runner reads it as GateOutcome.UNAVAILABLE | `server/tests/test_workspace_gates_dispatcher.py::test_unavailable_alone_exits_unavailable` | why the gate could not run, only that it could not |
| `@lore-eden/ui tokens/specs.ts, outside this checkout` | `ENTRANCE_DURATION_MS` | 600–800ms (no constant enforces it) | not evaluated | change the token set in @lore-eden/ui; nothing here enforces the range | `server/tests/test_threshold_scan.py::test_scanner_over_the_live_corpus_reports_zero_tier1_failures` | not evaluated |
| `client/src/index.css --t-fast, mirrored from @lore-eden/ui tokens/specs.ts` | `T_FAST` | 120 ms | external source — https://github.com/laazer/lore-eden/blob/main/packages/ui/tokens/specs.ts | change the token set in @lore-eden/ui first; index.css mirrors it | `server/tests/test_threshold_docs.py::test_generated_block_is_current` | whether the motion at this duration reads as deliberate |
| `client/src/index.css --t-med, mirrored from @lore-eden/ui tokens/specs.ts` | `T_MED` | 200 ms | external source — https://github.com/laazer/lore-eden/blob/main/packages/ui/tokens/specs.ts | change the token set in @lore-eden/ui first; index.css mirrors it | `server/tests/test_threshold_docs.py::test_generated_block_is_current` | whether the motion at this duration reads as deliberate |
| `client/src/index.css --t-slow, mirrored from @lore-eden/ui tokens/specs.ts` | `T_SLOW` | 300 ms | external source — https://github.com/laazer/lore-eden/blob/main/packages/ui/tokens/specs.ts | change the token set in @lore-eden/ui first; index.css mirrors it | `server/tests/test_threshold_docs.py::test_generated_block_is_current` | whether a panel needs the slowest step at all |
| `client/src/index.css --t-stagger, mirrored from @lore-eden/ui tokens/specs.ts` | `T_STAGGER` | 40 ms | external source — https://github.com/laazer/lore-eden/blob/main/packages/ui/tokens/specs.ts | change the token set in @lore-eden/ui first; index.css mirrors it | `server/tests/test_threshold_docs.py::test_generated_block_is_current` | how long the whole sequence takes, which depends on the item count |
| `client/src/index.css:--fs-body` | `FS_BODY` | 13 px | not evaluated | change the scale in index.css, never a call site | `server/tests/test_type_gate.py::test_the_token_definitions_themselves_pass` | not evaluated |
| `client/src/index.css:--fs-display` | `FS_DISPLAY` | 24 px | not evaluated | change the scale in index.css, never a call site | `server/tests/test_type_gate.py::test_the_token_definitions_themselves_pass` | not evaluated |
| `client/src/index.css:--fs-lead` | `FS_LEAD` | 15 px | not evaluated | change the scale in index.css, never a call site | `server/tests/test_type_gate.py::test_the_token_definitions_themselves_pass` | not evaluated |
| `client/src/index.css:--fs-micro` | `FS_MICRO` | 11 px | measured — measured 2026-11-26 on this tree: tertiary text below this failed to read at all | nothing goes below micro; change the scale in index.css, never a call site | `server/tests/test_type_gate.py::test_the_token_definitions_themselves_pass` | whether the text at this size is text anyone needs to read |
| `client/src/index.css:--fs-small` | `FS_SMALL` | 12 px | not evaluated | change the scale in index.css, never a call site | `server/tests/test_type_gate.py::test_the_token_definitions_themselves_pass` | not evaluated |
| `client/src/index.css:--fs-title` | `FS_TITLE` | 19 px | not evaluated | change the scale in index.css, never a call site | `server/tests/test_type_gate.py::test_the_token_definitions_themselves_pass` | not evaluated |
| `client/src/lib/usabilityCheck.ts:LONG_LIST` | `LONG_LIST` | 50 items | reasoned — a list this long with no way to narrow it cannot be used, measured on the prod-shape scenario | change it with the filter rule in CLAUDE.md, which quotes the same number | `client/src/lib/__tests__/usabilityCheck.test.ts::"flags a run of cards past the long-list threshold with no way to narrow it"` | whether the filter a surface offers narrows by anything an operator asks for |
| `client/src/lib/usabilityCheck.ts:REPEATED` | `REPEATED` | 12 rows | reasoned — the same sentence this many times is a wall, whatever varies inside it | change it with the grouping rule in CLAUDE.md, which quotes the same number | `client/src/lib/__tests__/usabilityCheckRepeatedText.test.ts::"stays silent at the threshold, identical or not"` | whether the rows under it are worth reading |
| `client/src/lib/usabilityCheck.ts:TABULAR_FIELDS` | `TABULAR_FIELDS` | 5 fields | reasoned — a name and three short tags is still a list; a name and four attributes is a row | change it with the list-versus-table rule in CLAUDE.md, which quotes the same number | `client/src/lib/__tests__/usabilityCheck.test.ts::"flags list items that all repeat a name and four attributes"` | whether the fields it counted are the ones a reader compares across |
| `client/src/lib/usabilityCheck.ts:TABULAR_ITEMS` | `TABULAR_ITEMS` | 8 items | reasoned — this many items sharing one shape are records, and records are rows | change it with the list-versus-table rule in CLAUDE.md, which quotes the same number | `client/src/lib/__tests__/usabilityCheck.test.ts::"flags list items that all repeat a name and four attributes"` | whether a table would answer the operator's question better than the list |
| `git itself, outside this repository` | `GIT_EXIT_CHECKOUT` | 128 (no constant enforces it) | external source — https://git-scm.com/docs/git#_exit_status | never: git sets it | `server/tests/test_threshold_scan.py::test_scanner_over_the_live_corpus_reports_zero_tier1_failures` | which of git's failures produced it |
| `nowhere in code: CLAUDE.md states it as a judgement` | `SKELETON_WAIT_MS` | 200 (no constant enforces it) | not evaluated | measure the wait on real data first; the number is a reading aid, not a gate | `server/tests/test_threshold_scan.py::test_scanner_over_the_live_corpus_reports_zero_tier1_failures` | not evaluated |
| `nowhere in code: CLAUDE.md states it as a layout rule` | `CARDS_AT_MOST` | 12 (no constant enforces it) | reasoned — past a dozen summaries of equal weight the operator is reading a table | change it with the layout table in CLAUDE.md, which is where it is read | `server/tests/test_threshold_scan.py::test_scanner_over_the_live_corpus_reports_zero_tier1_failures` | whether the cards are summaries or records |
| `nowhere in code: the motion guidance states it as a judgement` | `STAGGER_SEQUENCE_MS` | 500 (no constant enforces it) | reasoned — past this a list is animating rather than appearing | change it with the stagger token, since the two decide each other | `server/tests/test_threshold_scan.py::test_scanner_over_the_live_corpus_reports_zero_tier1_failures` | how many items the list actually has |
| `server/loregarden/agents/mcp_context.py:CONTROL_PLANE_MODULE_CAP` | `CONTROL_PLANE_MODULE_CAP` | 12000 chars | reasoned — the control-plane module is the longest asset an agent must read in full | raise it only together with the module it caps, after rendering the module against it | `server/tests/test_common_asset_caps.py::test_capped_common_asset_fits_its_cap` | whether the section the cut removed was the one that mattered |
| `server/loregarden/agents/mcp_context.py:MEMORY_PROTOCOL_MODULE_CAP` | `MEMORY_PROTOCOL_MODULE_CAP` | 8000 chars | reasoned — the memory protocol fits inside this with its tables intact | raise it only together with the module it caps, after rendering the module against it | `server/tests/test_common_asset_caps.py::test_capped_common_asset_fits_its_cap` | whether the section the cut removed was the one that mattered |
| `server/loregarden/config.py:FOLLOW_MAIN_BEHIND_WARN_SECONDS` | `FOLLOW_MAIN_BEHIND_WARN_SECONDS` | 1800 seconds | reasoned — three times the hold's start delay: by then the machine is not falling idle on its own, and a fix that landed is not running | keep it under FOLLOW_MAIN_DRAIN_AFTER_SECONDS so the operator hears before the drain cuts work short | `server/tests/test_follow_main.py::test_a_server_behind_main_past_the_threshold_warns_naming_the_holder` | whether what holds the reload is worth waiting for |
| `server/loregarden/config.py:FOLLOW_MAIN_DRAIN_AFTER_SECONDS` | `FOLLOW_MAIN_DRAIN_AFTER_SECONDS` | 7200 seconds | reasoned — the reload hold's start delay and length get a full try first; on 2026-12-15 chat turns ended every hold for most of a day, so past two hours waiting cannot be what ends the wait | lower it when landed fixes must reach the server sooner; raising it leaves the server further behind main on a busy machine | `server/tests/test_follow_main.py::test_follow_main_reloads_within_the_bound_while_work_is_continuously_in_flight` | whether the work the reload cuts short was nearly done |
| `server/loregarden/config.py:FOLLOW_MAIN_DRAIN_SECONDS` | `FOLLOW_MAIN_DRAIN_SECONDS` | 2700 seconds | reasoned — the same length as the reload hold, which the agent runs in flight at a landing nearly always ended inside, measured over the landings to 2026-11-24 | change it with follow_main_hold_seconds, which states the same judgement about how long a stage takes to finish | `server/tests/test_reload_hold.py::test_the_drain_reloads_when_its_window_closes_and_holds_through_the_reload` | how much work the reload interrupts, which the next boot's reap settles |
| `server/loregarden/config.py:NIGHTLY_CANARY_MAX_SKIP_DAYS` | `NIGHTLY_CANARY_MAX_SKIP_DAYS` | 7 days | reasoned — a week bounds how long a break the fingerprint cannot see (a provider, the workspace's own repository) goes unfound, at one run in seven for an unchanged workspace | lower it when a canary finds a break no fingerprinted input moved for; raising it trades that finding for tokens | `server/tests/test_nightly_canary_cost.py::test_an_unchanged_workspace_still_runs_at_the_staleness_bound` | what changed outside the fingerprint since the pass a skip rests on |
| `server/loregarden/config.py:WORKTREE_SWEEP_IDLE_HOURS` | `WORKTREE_SWEEP_IDLE_HOURS` | 72 hours | reasoned — three days outlasts a weekend away from a tree; the window only spares a tree a person may come back to, since the in-use check protects one a session is working in and a clean tree whose branch keeps its commits loses nothing when it goes | lower it when untracked trees fill the disk faster than the sweep reclaims them; raise it if a person finds a tree they meant to come back to gone | `server/tests/test_worktree_sweep.py::test_a_tree_touched_inside_the_window_is_not_asked_about` | whether a person means to return to a clean tree they have left |
| `server/loregarden/services/acceptance_criteria.py:MAX_CRITERION_CHARS` | `MAX_CRITERION_CHARS` | 600 characters | measured — measured 2026-12-17: just under the ninetieth percentile of the criteria written before the count cap landed; after it the average length doubled | raise it only with a measured class of single-behaviour criteria that cannot be said shorter; the detail belongs in an artifact | `server/tests/test_criterion_length_cap.py::test_a_new_criterion_past_the_cap_is_refused_and_nothing_is_written` | whether a short criterion is one behaviour or two |
| `server/loregarden/services/initiative_drive.py:DRIVE_LANDING_STALL_SECONDS` | `DRIVE_LANDING_STALL_SECONDS` | 3600 seconds | reasoned — a landing normally reaches main through the merge queue well inside an hour; past that it is sitting, not moving | raise it if merge-queue runs routinely take longer than it | `server/tests/test_initiative_drive.py::test_a_landing_off_main_wakes_only_past_the_threshold` | whether the work is queued and about to land |
| `server/loregarden/services/initiative_drive.py:DRIVE_NO_PROGRESS_WAKES` | `DRIVE_NO_PROGRESS_WAKES` | 3 count | reasoned — three turns in a row that moved nothing is evidence the stall needs a person, the same bound as MAX_REWORK_REROUTES | change it with MAX_REWORK_REROUTES, which states the same judgement | `server/tests/test_initiative_drive.py::test_wakes_that_move_nothing_stop_drive_with_a_reason` | whether a wake's work is still in flight and will land later |
| `server/loregarden/services/initiative_drive.py:DRIVE_WAKE_MIN_INTERVAL_SECONDS` | `DRIVE_WAKE_MIN_INTERVAL_SECONDS` | 600 seconds | reasoned — a woken turn that starts work waits on it for minutes; ten minutes lets one turn's moves show on the ledger before the next wake judges them | lower it only with a measured turn length shorter than it; raising it delays the answer to a breaker trip | `server/tests/test_initiative_drive.py::test_a_wake_inside_the_minimum_interval_is_held_and_fires_later` | whether the stall it holds back was urgent |
| `server/loregarden/services/review_kit.py:MAX_CAPTURE_BYTES` | `MAX_CAPTURE_BYTES` | 10 MB | reasoned — a full-page screenshot of this control plane's largest pane fits well inside it | raise it only when a legitimate capture is refused | `server/tests/test_review_queue.py::test_ingest_stores_screenshot_and_replaces_its_path` | whether the capture is of the surface the ticket changed |
| `server/loregarden/services/review_kit.py:MAX_SCREENSHOTS` | `MAX_SCREENSHOTS` | 12 screenshots | reasoned — a reviewer reads one picture per claim, and a kit past this is a gallery | raise it only when a single review genuinely needs more claims pictured | `server/tests/test_review_queue.py::test_ingest_stores_screenshot_and_replaces_its_path` | whether any picture shows what its caption claims |
| `server/loregarden/services/rework_feedback.py:MAX_REWORK_REROUTES` | `MAX_REWORK_REROUTES` | 3 reroutes | reasoned — three framings of one fix falsified in a row is evidence about the method | clear one ticket's cap with loregarden_requeue_ticket instead; raise the constant only with a named unmet criterion | `server/tests/test_rework_routing.py::test_a_reject_at_the_cap_still_blocks` | whether the rounds already spent found anything a criterion asked for |
| `server/loregarden/skills/registry.py:SKILL_PROMPT_CAP` | `SKILL_PROMPT_CAP` | 3000 chars | reasoned — a skill is a procedure, and past this the rest of the prompt is squeezed out | raise it only when a skill body is genuinely longer than this and the whole body is needed in the prompt | `server/tests/test_threshold_docs.py::test_generated_block_is_current` | whether the kept characters are the useful ones |
| `server/pyproject.toml:tool.pytest.ini_options.timeout` | `PYTEST_PER_TEST_TIMEOUT_SECONDS` | 300 seconds | measured — measured 2026-11-23 in CI: all four xdist workers stalled at once and the four tests they held failed together at 182-187s, so the ceiling is set against the longest stall rather than the slowest test (9.55s) | raise it only against a longer measured stall, and lower it only when no stall this long is reachable; CI reads this key and must not pass --timeout of its own | `server/tests/test_hang_ceiling_configured.py::test_every_site_in_this_tree_names_the_live_ceiling` | whether a timeout was a stalled runner or the test's own slowness — a stall that held exactly one test is indistinguishable from inside a run, which is what server/tests/stall_report.py's verdict says in the run's own output |
| `server/tests/slow_test_ceiling.py:CEILING_SECONDS` | `SLOW_TEST_CEILING_SECONDS` | 5 seconds | measured — measured 2026-11-26 over three CI server-suite profiles (15,484 test ids): p90 0.45s, p99 2.27s, p99.9 7.57s, so a typical test has tenfold headroom and the tests above it are the tail it stops growing | lower it with a new CI profile showing the tail moved; CI scales it by the runner's load factor, so never raise it to absorb a loaded runner | `server/tests/test_slow_test_ceiling.py::test_an_unmarked_test_over_the_ceiling_fails_with_its_time_and_the_ceiling` | whether a test under it is slow for a reason worth fixing, or a breach was the test's own cost or first-touch work it happened to meet |
| `the Bash tool's settings, outside this repository` | `BASH_TOOL_TIMEOUT_MS` | 600000 (no constant enforces it) | external source — https://docs.claude.com/en/docs/claude-code/settings | it is not ours to change; a run that needs longer splits the command | `server/tests/test_threshold_scan.py::test_scanner_over_the_live_corpus_reports_zero_tier1_failures` | whether a command that fits inside it was the right command |
<!-- loregarden:thresholds:end -->
