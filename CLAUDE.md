# CLAUDE.md

Repository-level operating manual for Claude Code and other coding agents working in
**loregarden**. For *where things are* (structure, code map, commands), read `AGENTS.md`.

## Editing this file

- Keep it at or under 16,000 bytes (`CLAUDE_MD_BUDGET_BYTES`), because every Claude run pays for it
  before its task.
- Add a rule only when the same mistake repeats or a review catches it. One session's lesson goes
  to `loregarden_append_learning`, `loregarden_append_checkpoint` or the commit message.
- Write one rule per bullet, imperative, with at most one because-clause naming the failure it
  prevents.
- Point at a check instead of restating what it asserts: add a row to *Rules a check enforces*.
- Put depth in the topic's owner (*Where the detail lives*), and name the destination in the PR
  when you move a rule.

## Rules a check enforces

The check prints the fix. Do what it says; read its script for the detail.

| Rule | Check | Fires | On failure it says |
|---|---|---|---|
| No report, summary, findings, spec or stage-completion `.md` | `md_report_check.py` | commit, stage | the tool that takes that content |
| No swallowed failure: no silent catch, success-shaped return or discarded process result | `py_silent_except_check.py`, `ts_no_silent_failures_check.cjs` | commit, stage | the line, the visible form, the `silent-ok: <reason>` waiver |
| Empty and error states, reachable controls, forms and imports in a `ModalShell`, no log or raw failure text on the page | `ts_ux_states_check.cjs` | commit, stage | the missing piece, the `ux-ok: <reason>` waiver |
| Size, complexity and organization, on the whole file you touch | `py_organization_check.py`, `py-complexity.sh`, `ts_organization_check.cjs` | commit; organization at stages too | the limit and what to split |
| `## User-facing surfaces` in a client PR, `## Fix coverage` in a `fix:` PR | `pr_ux_section_precheck.py`, `pr_fix_coverage_check.py` | opening the PR, CI | the answers missing |
| Land a PR through the merge queue | `pr_merge_queue_precheck.py` | a direct merge command | the enqueue call and how to wait |
| Never skip hooks (`--no-verify`, `LEFTHOOK=0`, `core.hooksPath`) | `hook_bypass_guard.py` | the command, in Claude and Cursor; elsewhere the rule is yours alone | fix what the gate reports |
| A worktree build never migrates the live database | `db/shared_database_guard.py` | opening the database | the migrations main does not ship |
| A criterion fits `MAX_CRITERION_CHARS` | `services/acceptance_criteria.py` | the ticket write | the length, and to move detail to an artifact |
| `MAX_REWORK_REROUTES` bounds the bounces to one stage | `services/rework_feedback.py` | the reject | the ticket is blocked for a person |
| No stale threshold in a document | `test_threshold_docs.py` | tests | the document, the generator to run |
| The byte budget above | `agent_rules_budget_check.py` | commit, stage | the file, its size and its budget |

## Where the detail lives

| Topic | Owner |
|---|---|
| Structure, code map, commands, conventions | `AGENTS.md` |
| Every threshold: value, reason, when it may change | `docs/thresholds.md` |
| Pushing, test selection, the merge queue, how the server follows main | `docs/pushing-and-landing.md` |
| A bad state's four jobs, and what checks each | `docs/fixing-a-bad-state.md` |
| Registering, bootstrapping and gating another workspace | `docs/workspaces.md` |
| MCP tools and the ticket lifecycle | `agent_context/agents/common_assets/loregarden_mcp_v1.md` |
| Review rules, waivers, severity | `agent_context/agents/common_assets/code_review_rules_v1.md` |
| Anything a person sees | `agent_context/agents/common_assets/ux_surfaces_v1.md` |
| Prior-art findings | `agent_context/skills/reference-survey/references/writing-findings.md` |

## General Guidelines

1. **Ask, don't assume.** If something is unclear, ask before writing a line. When running unattended, pick the most reasonable interpretation, proceed, and put the question to the operator with `loregarden_ask_operator` (naming that interpretation as the default) rather than blocking.
2. **Simplest solution for simple problems**, better solutions for hard ones. Do not add flexibility nothing needs yet.
3. **Don't touch unrelated code**, but do surface smells you find as a separate issue.
4. **Flag uncertainty explicitly.** A small, low-risk experiment beats a confident guess.
5. **Verify before reporting.** See *Verify, don't infer* below.
6. **Take a worked answer over an invented one.** Where a well-run system has already solved a problem we have, adopt its answer unless you can say why ours differs, and record a rejected answer with that reason. A borrowed answer is a claim until you read it at source: name the `owner/repo`, file and commit you read in a `## Prior art — …` block in the ticket's **"Prior art — reference survey"** document (`loregarden_write_document`, kind `finding`), never in the description and never as a markdown file in the tree.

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

There is no game engine here; Hive is an ordinary React/canvas view, and its tickets belong here.

## The database is the source of truth

Tickets, workflow templates, learnings, checkpoints, and artifacts live in the database or the
workspace vault, **never in repo files**. Reach them through the `loregarden_*` MCP tools.

- There is **no ticket markdown**. Use `loregarden_get_ticket`.
- `agent_context/workflows/*.yaml` is **v1-era**. Live stages are `workflow_templates.stages_json`.
- Reports → `loregarden_attach_artifact`, decisions → `loregarden_complete_stage`, assumptions →
  `loregarden_append_checkpoint`, learnings → `loregarden_append_learning`.
- **No MCP tools attached, or the server is down?** Every tool is a CLI command:
  `./scripts/loregarden-cli.sh mcp call <tool> key=value…` (`mcp list` / `mcp describe <tool>`).
  Reads work from any checkout; a write from the primary checkout is refused, naming three commands. A read from a worktree whose branch adds a migration main has not landed fails on the schema the live database lacks, and says so, naming the migrations and the remedy.
- **Never raw SQLite writes.** If you think you need one, you need a tool. Name a ticket by its
  `external_id` (`lg-verdict-outcome-137`), never a bare number: `ticket_number` is unique only
  within a workspace. Timestamps are UTC from `models.domain.enums.utcnow`, written through the ORM.

## No silent failures

A failure nobody sees is worse than a crash: an unattended run that dies unnoticed keeps
*looking* alive.

- Suppress an error only when it is transient, auto-repairable or retryable, or when it is expected
  *and* a real alternate path performs the function; then still surface it.
- Log at `warning`/`exception`, because `debug`/`info` are below the default handler level; or
  re-raise; or return a failure-carrying result (`GateRunResult(ok=False, …)`, a `DoctorFinding`).
- Send anything on a run's path to `event_hub` / `websocket_events` too.
- On the client, `describeError` → `pushToast`, or state you actually render.
- Write a waiver's reason as a claim a reviewer can check; the marker alone waives nothing.

## The person using it

The sibling failure is an *experience* nobody decided: green tests, and the operator gets a
blank pane or a spinner that never explains itself. Read `ux_surfaces_v1.md` before changing
anything a person sees.

1. **Purpose before shape:** the question it answers, the action it leads to, and what it looks
   like on real data (live database read-only, or `task sandbox`, never a fixture). The PR states
   the same three.
2. **Layout follows the question;** a table is a real `<table>`.
3. **All five states are decided:** loading, empty, error, slow or in flight, keyboard and focus.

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

Read `code_review_rules_v1.md` before reviewing, and before writing code you want to pass review.
Review **organization first, then best practices**; grade by its §*Order and severity* table;
a reject names an unmet criterion. Every waiver on a changed line is a claim to verify. Return the
review in your response or via `loregarden_attach_artifact`.

The gates run from one copy in `.lefthook/scripts/`: at pre-commit on staged files, at every stage
transition, and on demand via `loregarden_check_organization workspace_slug=<slug> action=check
scope=worktree`, which tells you what the gate will say before you spend a stage.

## Knowing when a ticket is done

Done means the **acceptance criteria** are met, not that reviewers stopped finding things.

- **A reject needs a named unmet criterion.** A real defect no criterion covers is a new ticket:
  file it and pass. An empty `unmet_criteria` on a reject means the ticket is finished.
- **Name the unmet criterion when you requeue.** "Reviewers found more defects" is what the
  rework cap exists to stop.
- **Budget rounds when the ticket starts,** not at round four.
- **A defect family is not a ticket.** Ship the invariant, add a property-based or conformance
  test that generates the space, file the enumeration, and stop. Three falsified framings are
  evidence about the method.
- **A criterion is one behaviour a test can pin.** A class of defects gets one criterion and one
  test that covers every instance; decisions, cases and censuses go in an artifact it names.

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
jobs; doing one is a quarter of a fix: repair the rows **existing** on the live database, register
an invariant against **re-entry**, guard every writer for **prevention**, and record the
**learning** as a rule. `docs/fixing-a-bad-state.md` says how, and what to write when a job does
not apply. A stated exemption is a claim a reviewer checks.

## Workflow discipline

- **The orchestrator commits the entire working tree** when a stage finishes, unrelated work
  included. Do not hand-edit files while an orchestration runs; if you must, expect the sweep
  and check `git log -p` afterwards.
- **For a migration main does not ship, use the MCP tools or a checkout of main,** never
  `--allow-stale`.
- **Reload after a backend edit:** `./scripts/reload-backend.sh`, which refuses a build that does
  not import and keeps the previous one serving. Output: `data/dev-server/server.log`.
- **Commit before the test run you want counted.** A green push predicts CI rather than proving
  it, because pre-push runs only the nearest tests. The full suite is CI's and the merge queue's.
- **Scrub `GIT_DIR`/`GIT_WORK_TREE` yourself** only when invoking pytest from a context that
  already sets them; the push hook unsets them.
- **Wait for a landing in the background** with `./scripts/loregarden-cli.sh merge-queue wait
  <entry-id>`, never a polling loop.
- Use `task dev` / `task server` / `task client`. Do not start servers ad-hoc, and never
  point a second server at the live database: use a sandbox (`loregarden_launch_instance`,
  database `snapshot`, or `task sandbox`).

## A gate you tripped is yours to fix

The gates encode decided standards; tripping one is part of your change. Fix the cause, and never
ask which gate to skip.

- **A file already over a limit becomes yours when you edit it.** Extract the cohesive piece, let
  `tsc`/`pytest` prove the seam, and say in the PR why.
- **Do not trade one gate for another** (a `getattr`/`setattr` table that passes complexity trips
  organization; use `model_dump(exclude_none=True)` into `sqlmodel_update`).
- **Run the gate directly:** `.lefthook/scripts/*` take `--scope worktree`.

## Thresholds

<!-- loregarden:thresholds:begin -->
Thresholds this document quotes, from the registry (`python scripts/generate_threshold_docs.py` rewrites this; `server/tests/test_threshold_docs.py::test_generated_block_is_current` fails while it is stale):

| Key | Quoted | Where it lives | Provenance |
|---|---|---|---|
| `CLAUDE_MD_BUDGET_BYTES` | 16000 bytes | `.lefthook/scripts/agent_rules_budget_check.py:CLAUDE_MD_BUDGET_BYTES` | reasoned — what the file measured after its generated table and gate restatements left it, with room for a rule or two: every Claude run pays for it, so a new section displaces one |
<!-- loregarden:thresholds:end -->
