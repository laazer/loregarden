# CLAUDE.md

Repository-level operating manual for Claude Code and other coding agents working in
**loregarden**. For *where things are* (structure, code map, commands), read `AGENTS.md`.

## General Guidelines

1. **Ask, don't assume.** If something is unclear, ask before writing a line. When running unattended, pick the most reasonable interpretation, proceed, and put the question to the operator with `loregarden_ask_operator` (naming that interpretation as the default) rather than blocking.
2. **Simplest solution for simple problems**, better solutions for hard ones. Do not add flexibility nothing needs yet.
3. **Don't touch unrelated code**, but do surface smells you find as a separate issue.
4. **Flag uncertainty explicitly.** Confidence without certainty causes more damage than admitting a gap. A small, low-risk experiment beats a confident guess.
5. **Verify before reporting.** This repo will happily let you conclude something false from a plausible-looking query. See *Verify, don't infer* below.
6. **Take a worked answer over an invented one.** Where a well-run system has already solved a problem we have, adopt its answer unless you can say why ours differs, and record a rejected answer with that reason the way `lg-run-durability-314` records why LangGraph is not its answer. A borrowed answer is a claim until you read it at source: add a `## Prior art — …` block to the ticket it answers, naming `owner/repo`, the file and the commit you actually read, never the README's summary of it. The block goes in that ticket's **"Prior art — reference survey"** document (`loregarden_write_document`, kind `finding`), not its description; the description keeps one pointer to the document. `agent_context/skills/reference-survey/references/writing-findings.md` has the write path and the read-back check. Never write it as a markdown file in the tree.

## Output economy

Tokens are the budget here, because this control plane pays for every agent turn. Keep output
lean without dropping rigor:

1. **Be terse.** No preamble, no filler, no restating the request. Answer, show the evidence,
   stop. Match reply length to the task; a one-line change gets a one-line report.
2. **Prefer structure over prose.** Return findings, status, and data as tables, lists, or
   JSON the caller can parse, not paragraphs. Route long reports to
   `loregarden_attach_artifact`, never the response body (see *The database is the source of
   truth*).
3. **Read narrowly.** Fetch the lines and files you need, not whole trees. Over-reading
   inflates input cost more than any verbose reply does. Prefer targeted search and
   `loregarden_get_ticket` over broad greps.

Never trade correctness, tests, or required evidence for brevity. Cut filler, not substance.

## Project Overview

Loregarden is an Agent SDLC IDE, a local control plane that orchestrates multi-agent
development. Tickets live in SQLite, are run through configurable TDD pipelines by CLI agents,
are gated by an approval inbox, and are exposed over MCP.

- **Backend:** FastAPI 0.115 + SQLModel 0.0.22 + Pydantic **v2** on SQLite, Python 3.11
- **Frontend:** React 19 + TypeScript 6 + Vite 8, Zustand 5, **Jest 30**, **oxlint**
- **Desktop:** Tauri 2
- **Agents:** Claude Code / Cursor CLI subprocesses, driven over MCP

There is no game engine in this repo, and no `.gd`, `.tscn`, `.blend`, or shader sources. Hive
(`client/src/lib/hive/`, `client/src/components/dashboard/hive/`) is a React/canvas office
simulation that visualizes agent activity. Despite the tile coordinates, NPCs, and sprites, it
is ordinary frontend code, and its tickets belong here.

## The database is the source of truth

Tickets, workflow templates, learnings, checkpoints, and artifacts all live in the database or
the workspace vault, **never in repo files**. Reach them through the `loregarden_*` MCP tools.

Concretely, and these are the mistakes agents actually make here:

- There is **no ticket markdown**. Do not grep for one; use `loregarden_get_ticket`.
- `agent_context/workflows/*.yaml` is **v1-era**. Live stage definitions are in
  `workflow_templates.stages_json`. Editing the YAML changes nothing.
- **Never write a report, summary, findings, spec, or stage-completion `.md`.** Loregarden reads
  none of them; the orchestrator sweeps them into an unrelated ticket's commit. Route reports to
  `loregarden_attach_artifact`, decisions to `loregarden_complete_stage`, assumptions to
  `loregarden_append_checkpoint`, learnings to `loregarden_append_learning`.
- **No MCP tools attached, or the server is down?** Every tool is also a CLI command that runs
  against the database in-process: `./scripts/loregarden-cli.sh mcp call <tool> key=value…`
  (`mcp list` / `mcp describe <tool>` to find the arguments). Use it instead of curling `/mcp`
  or abandoning the write; see `agent_context/agents/common_assets/loregarden_mcp_v1.md`.
  The write path is MCP tools, then that CLI. **Never raw SQLite**: an `UPDATE` you write by
  hand once matched two tickets and stamped four rows in local time. If you think you need
  one, what you need is a tool; the CLI path already guarantees what a hand-written one gets
  wrong:
  - `ticket_number` is unique only **within a workspace**. Name a ticket by its
    `external_id` (`lg-verdict-outcome-137`), never by `137` or a `ticket_number` predicate.
    Resolution goes through `services/ticket_ids.resolve_one`, which refuses a bare number
    or a shared legacy id and names the candidates.
  - Timestamps are UTC from `models.domain.enums.utcnow`, written through the ORM (stored
    naive UTC). `datetime.now()` is local time and ruff's `DTZ` rules reject it.
  - The ORM updates by primary key and raises `StaleDataError` unless exactly one row
    matched; the tool's reply re-reads the ticket by its id.

Writing real source code and real test files is still the job. The rule is about
*reports about* the work.

### Setting up another workspace

**Registering one, and making its repository runnable, are two MCP tools.**
`loregarden_create_workspace` records the slug, name and `repo_path` and writes
nothing on disk; `loregarden_bootstrap_workspace` then creates the repository at
that path on `main` with its first commit, installs both blocks below, and
activates the hooks — reporting each step as done now, already done, skipped or
failed, so running it twice changes nothing and says so. Add
`create_github=true github_account=<account>` to also create the private GitHub
repository as that account (its own token, never whichever `gh` account is
active), set `origin` and push `main`; that argument is refused to orchestrated
agent runs, so it comes from you, from `./scripts/loregarden-cli.sh mcp call`.
Neither the add-workspace modal nor the Workspaces table's *Create repository*
button can reach GitHub.

There are two installers, `scripts/install-workspace-hooks.sh` and
`scripts/install-workspace-docs.sh`, wrapped by these tasks. Both are idempotent and
marker-delimited, and both take `--check` for a read-only report:

    task workspace:hooks -- [--check] (--all | <workspace-root>)
    task workspace:docs  -- [--check] (--all | [--slug <slug>] <workspace-root>)
    task workspace:check -- (--all | <workspace-root>)   # both blocks, writes nothing

The first carries loregarden's rules into that repo's pre-commit, and wraps each of its
pre-push commands in `capacity-run.sh --push-command <name>`, which reserves the footprint
recorded for that command (`loregarden_set_push_footprint`) at push time. The second carries the
*tools*, the half that was missing, into that repo's `AGENTS.md`. Everything above is true in
blobert and lore-eden too, but an agent working there reads their AGENTS.md and not this file,
so it has no way to learn that the ticket it was handed lives in a database rather than a file
it can grep for. `--all` reads the workspace list from the database (read-only), skipping
loregarden itself and archived workspaces.

Both bake absolute paths back into this checkout, so both render against the **primary**
checkout even when run from a worktree, and say so. The hooks installer also refuses to write
a block naming a dispatcher the primary checkout does not have yet, so merge first.

**Changing a gate needs no reinstall.** The hook block and every orchestration profile call
one dispatcher, `.lefthook/scripts/workspace-gates.sh`, which holds the only list of
workspace gates. Add, remove or re-flag a gate there and every workspace runs the change on
its next commit and its next stage transition. Re-run the installer only when the block itself
changes or this checkout moves.

**When it does, land it as PRs, not in place.** `task workspace:hooks:pr [-- --gh-user
<account>]` refreshes every workspace's block on its own branch and opens one PR per repo,
in a throwaway worktree cut from the remote's default branch. The workspace's checkout is
never touched, since workspaces usually sit on `main` with unrelated uncommitted work. The
general form is `loregarden git change-pr (--repo <path>… | --all-workspaces) --branch B
--title T -- <command> {worktree}`; a failure keeps the worktree and names it.

## No silent failures

A failure nobody sees is worse than a crash. This control plane runs agents unattended, so
its characteristic bug is a run that dies unnoticed and keeps *looking* alive. A conflict
check once returned `has_conflicts: False` because the check itself threw, and it reported
"Ready to merge" to the UI.

**The rule.** An error may only be suppressed when it is transient, auto-repairable, or
retryable. It may also be suppressed when it is expected *and* there is a real alternate way
of performing the function, but in that case the failure must still be surfaced. Everything
else must be observable:

- **Backend:** re-raise, log at `warning`/`exception` (never `debug`/`info`, which are below
  the default handler level, so a failure reported there is reported nowhere), or return a
  failure-carrying result. The codebase already has that last pattern:
  `GateRunResult(ok=False, …)`, `HealthResult(ok=False, error=…)`, `CheckerResult`, and
  `services/doctor.py` turning a raising check into a user-visible `DoctorFinding`. Anything
  on a run's path should also reach `event_hub` / `websocket_events`, so a dead run cannot
  look like a live one.
- **Frontend:** surface it through `describeError` → `pushToast` (`ToastHost` is
  mounted in `AppLayout`), or record it in state you actually render. Never use a
  bare `console.error`.
- **Never** return `False`/`[]`/`{}`/`""` from a handler when the same function returns that
  on success; "it failed" and "there is nothing" must not collapse into one answer. Never
  discard a `run_git(..., check=False)` result.

**Waivers.** A legitimate suppression says so on the line, with a reason:

    except FileNotFoundError:  # silent-ok: cache warm is best-effort; next read repopulates
        pass          # `# py-silent: allow - <reason>` is the same waiver, older spelling

    } catch { /* silent-ok: probe only; the poll re-checks in 2s */ }

The marker alone does not waive anything, and the gate rejects an empty or throwaway reason.
`.lefthook/scripts/py_silent_except_check.py` and `ts_no_silent_failures_check.cjs` enforce
this, diff-scoped, in all three places the organization gates run (pre-commit, orchestration,
`loregarden_check_organization`).

Ruff carries the part it can see: `BLE` (blind-except), `TRY400`
(`logger.exception`, not `logger.error`, inside a handler), `S110`/`S112`. These were
switched on during this audit. At the time, 23 `# noqa: BLE001` comments were already in
the tree suppressing a rule that had never been enabled.

## The person using it

A failure nobody sees has a sibling: an *experience* nobody decided. The code does what
it was told and the tests are green, but the operator gets a blank pane, a control no
keyboard can reach, or a spinner that never turns into an explanation.

The rules are in **`agent_context/agents/common_assets/ux_surfaces_v1.md`**. Read it before
changing anything a person sees. In short:

1. **Purpose before shape.** A change to a user-facing surface first states, as acceptance
   criteria, **the question it answers** (from the operator's side), **the action it leads
   to**, and **what it looks like on real data** at typical and largest volume, measured
   from the live database (read-only) or `task sandbox`, never a fixture.
2. **The same three answers go in the PR.** A PR touching `client/src/pages` or
   `client/src/components` needs a `## User-facing surfaces` section with **Question:**,
   **Action:**, **Real data:** (a measured number), or **No user-visible change:** and a
   reason (see `.github/pull_request_template.md`). The "PR UX section" CI check and a
   `PreToolUse` hook (`.claude/hooks/pr_ux_section_precheck.py`) refuse a PR without it, and
   `gh pr create --body`/`--body-file` never shows you that template.
3. **Layout follows the question** (table, list, `<dl>`, board, timeline, tree, graph,
   cards); a table is a real `<table>`; forms of two or more fields and every import open in
   a `ModalShell`.
4. **All five states are decided:** loading, empty, error (`describeError` → `pushToast`),
   slow or in flight, keyboard and focus.

`ui-design` decides these before the work and `visual_qa` checks them after, on a sandbox
snapshot (`loregarden_launch_instance`, template `loregarden/server`, database `snapshot`).
Never point a second server at the live database. `ts_ux_states_check.cjs` enforces what a
static check can see, diff-scoped, waived with `ux-ok:` plus a reason; that reason is a
claim a reviewer checks.

## Verify, don't infer

This control plane observes itself, and several of its tables record only part of the story.
Three traps here have produced confidently wrong conclusions:

- **Auto-approved tool calls write no `approvals` row.** Querying `approvals` for a tool and
  finding zero does **not** mean it was never called, only that it was never called on an
  `auto_approve=0` run.
- **`alwaysApply: true`** in prompt frontmatter does nothing. It is a Cursor convention. A common
  asset reaches an agent only if its `role_file` says to read it, or `agents/executors/cli.py` embeds it.
- **The YAML workflows are a decoy.** Read `workflow_templates` from the DB.

When a query result would change your recommendation, exercise the real code path against the
real data before you rely on it. Prefer a runnable check over a plausible reading.

## Diagnose intermittent failures; do not re-roll them

A test that fails under the hook and passes on its own is a *diagnosis task*, not a dice roll.
Retrying a push, or rerunning a suite hoping for green, is the two most expensive minutes an
agent can spend. Giving up after the retries fail is worse, because the cause was
discoverable the whole time.

Work it in this order:

1. **Find the first failure, not the loudest one.** A cascade dominates the output. One run here
   showed 54 "unable to find an element" errors and 4 timeouts; the 54 were downstream of the
   first timeout corrupting that file's harness state. Counting symptoms picked the wrong
   suspect. Read the first `●` in each failing file.
2. **Read the failure's own words.** A message like `Exceeded timeout of N ms` names its
   cause. Do not
   theorize past a message that is already specific.
3. **Look for a quantity that separates pass from fail.** Wall-clock, worker count, ordering,
   `--changedSince` base. Here `client-tests` passed at 310s and failed at 323s / 369s / 442s.
   That correlation *is* the evidence, and it arrived faster than any of the retries.
4. **Rule out your own change with an import path, not a feeling.** "Unrelated" means the failing
   file cannot reach what you edited. Check it: `grep -rl <module> client/src`.
5. **Distinguish slow from hung.** Measured 2026-08-30: a file completing in 45s under load
   and 9s idle has a
   budget problem. One that never returns has a deadlock. Only the first is fixed by a timeout.

State what you could not determine. "It passed on retry" is not a diagnosis, and reporting it as
one hides a defect that will resurface on someone else's branch.

## Agent Checkpoints (Autopilot / Autonomous Agents)

When you are running unattended and hit a decision a human would normally make (an ambiguous
requirement, a missing asset, an assumption you had to pick), ask it with
`loregarden_ask_operator`, naming the default you proceed on, and continue; the gate waits for
the operator's answer. `loregarden_append_checkpoint` is for an assumption nobody needs to answer. Never write a checkpoint file. If the work is
genuinely blocked (broken dependency, unresolvable conflict), call `loregarden_block_ticket`
and stop rather than inventing a way around it.

Before editing tests, run the relevant test command **once** to capture the pre-existing failure
baseline, and record it with `loregarden_append_checkpoint`. Do not attribute inherited failures
to your change, and do not claim a green suite you did not verify.

## Code review agents

The review rules are in **`agent_context/agents/common_assets/code_review_rules_v1.md`**:
review order and severity, which waivers to verify and how, and the Python and frontend
rules beyond the gates. Read it before reviewing, and before writing code you want to pass
review. Two rules a reviewer must never skip:

- Review **organization first, then best practices**; report **Critical → High → Medium**,
  omit Low; a reject names an unmet criterion.
- **Every waiver on a changed line is a claim to verify, not a comment to read past.** A
  `silent-ok:` whose reason is false or unverifiable is **Critical**; a false `ux-ok:` is
  **High**.

Return the review in your response, or via `loregarden_attach_artifact` if long; never as a
markdown file.

**The gates are workspace-agnostic and run in three places**, from one copy in
`.lefthook/scripts/`, dispatched by `.lefthook/scripts/workspace-gates.sh`:

- **Pre-commit**, on staged files: through `lefthook.yml` here, and in other workspaces
  through the block `scripts/install-workspace-hooks.sh <workspace-root>` writes (`--check`
  reports drift).
- **Orchestration**, on every stage transition in every workspace, from `gates.commands` in
  `agent_context/orchestration/*.yaml` (including `default.yaml`), with `--scope worktree`
  so an agent's uncommitted and untracked files are checked.
- **On demand**: `loregarden_check_organization workspace_slug=<slug> action=check
  scope=worktree` says what the gate will say before you spend a stage finding out.
  `hooks_status` reads; `install_hooks` goes to the inbox because it rewrites another repo's
  hooks.

Layout is detected per repo (Python root, TypeScript root, enum home, error helper), so the
messages name the target workspace's own modules.

## Knowing when a ticket is done

A ticket is done when its **acceptance criteria** are met, not when reviewers stop finding
things. Those are different conditions, and conflating them is how a ticket runs six implement
rounds.

- **A reject needs a named unmet criterion.** `fail`/`needs_rework` asserts that a stated
  criterion is false. A reviewer who finds a genuine defect that no criterion covers should
  **file a ticket and pass**, saying what it filed. If `unmet_criteria` comes back empty on a
  reject, that is the signal the ticket is finished and the finding is new scope.
- **Honor the loop cap.** `MAX_REWORK_REROUTES = 3` in `services/rework_feedback.py` blocks a
  ticket that has bounced to the same stage three times. It is a durable, deliberate safeguard.
  `loregarden_requeue_ticket` can clear it, and the reason string should name the unmet
  criterion that justifies another round. "The reviewers found more real defects" is not that
  reason. It is the thing the cap exists to stop.
- **Budget rounds when the ticket starts, not mid-flight.** Decide up front how many implement
  rounds a ticket gets. Sunk cost is loudest at round four, which is exactly when the decision
  is worst.
- **A defect family is not a ticket.** "The gate can be made to examine nothing" has as many
  instances as git has ways to produce odd output. Sequential review rounds are the wrong
  instrument for a search space: each round finds one more and none of them converge. Ship the
  invariant, add a property-based or conformance test that generates the space, file the
  enumeration, and stop. Three consecutive framings of a fix being falsified by the next review
  is evidence about the method, not a reason for a fourth framing.

This is recorded because it happened. Ticket 546 met all four of its acceptance criteria at its
third round, then ran three further implement rounds on real findings that no criterion
covered. The work was good and the defects were real; the rounds should have been tickets.

## A finding is a claim until it is runnable

Reviews here file findings as tickets, and the tickets are good, but a ticket records a claim
*as of a commit* and nothing re-tests the claim before someone acts on it. When this was
measured over seven gate tickets, the description was directionally right every time, the
defect was often already fixed or smaller than stated, and the real finding only appeared when
the gate was actually exercised.

In the clearest case, 591 and 592 were filed at 04:29 on 2026-08-30 by a review of
577, and fixed by 577's *own* later rounds two days later in `60d74df`. Nothing
closed them, so they sat in `backlog` until someone re-derived the answer by hand
five days on.

So when you file a defect that can be reproduced, put the reproduction in
`server/tests/test_open_defect_repros.py`:

- The test asserts the behavior the code **should** have, marked
  `@pytest.mark.xfail(strict=True, reason="<ticket-id> — open: …")`.
- While the defect is open the test fails, `xfail` absorbs it, and the suite is green.
- When anyone fixes it (including the branch you are reviewing, on its next
  round), pytest reports XPASS, `strict` turns that into a failure, and whoever
  fixed it closes the ticket and moves the test into the suite that covers that
  surface permanently.

There is no sweep and no cron. A fix that lands anywhere cannot leave its ticket open
unnoticed, because the existing suite goes red.

**Build the fixture in a pytest fixture, not in the test body.** `xfail` absorbs
failures in the call phase, so a repro whose *setup* is broken looks exactly like
a healthy open defect. The first version of that module built its repository
inside the test with a `git init` whose `cwd` did not exist; both repros failed
at setup, both reported XFAIL, and the module proved nothing while looking green.
A fixture error is an ERROR, which `xfail` does not swallow. Check a new repro
with `pytest --runxfail` once: it should fail on *your* assertion, naming the
real output, not on its own scaffolding.

Two findings that cannot be reproduced (a race needing a scheduler, a defect
only visible on another host) are still worth filing. Say so in the body, as
592 did ("not raced in a live exercise"), so the next reader knows the claim was
reasoned rather than observed.

## Fixing a bad state

A fix for a bad state (a row, a ticket, a card, a stage that should not be the
way it is) has four jobs, and a fix that does one of them is a quarter of a fix:

1. **Existing.** Repair the rows already in the state, on the live database (a
   migration, or a repair at boot), or show with a read-only query and its count
   that there are none.
2. **Re-entry.** Register an invariant in `services/invariant_registry.py`: a
   detector, a repair, and its re-entry policy. The reconcile pass runs it on a
   timer. `DEFECT` means a writer is supposed to make the state unreachable, so
   any violation that entered after the guard landed (`since`) is recorded as an
   `invariant_reentered` finding and escalated to a bug at the first ticket.
   `EXPECTED` means the world enters it legitimately (a PR merged by hand), so
   violations are just repaired. A sweep that repairs and returns a count nobody
   reads cannot tell a guard failing from a guard working; that is what this replaces.
   When only a person can resolve a violation (work to commit or discard), register it
   report-only (`repair=None` plus `unrepaired_action`): every violation is then reported
   on every pass, backlog as `invariant_unrepaired`, because nothing else will clear it.
3. **Prevention.** The guard at every writer, and a test proving it, named as the
   invariant's `prevented_by`. Prefer a test that enumerates the writers
   (`test_block_settlement` is the model) over one that exercises one path.
   The PR names it as `path/to/test_x.py::test_name`, or, for a client fix, a jest
   test as `client/src/.../__tests__/file.test.ts::"its exact name"`. The check
   finds that literal name in an `it`/`test` call; a name built at runtime (a
   `${…}` template, `.each`) or a skipped test fails, so name it literally.
   `prevented_by` stays a pytest test: a server invariant's guard is a server writer.
4. **Learning.** Why the state was reachable, as a rule the next change can use.

**Client fixes and re-entry.** Invariants run server-side on the reconcile timer, and
nothing on the client is their equivalent. If the client wrote the bad state through
the API, it is a row: register the invariant against the row like any other. If it
lives only in the browser (a store, `localStorage`, the URL), answer
`no detector: browser-local state the server never sees`; Existing is then usually
"none persisted", and the jest test carries the weight.

What checks it:

| Where | What | Kind |
|---|---|---|
| `test_invariants.py` | every invariant scheduled once, named by external id, `DEFECT` ones pointing at a test that exists; repair converges on the prod-shape scenario | script |
| Bug ticket's spec stage | a pass with no `loregarden_record_fix_coverage` record is sent back; the record writes the learning to memory | script |
| Tree PR | `publish_tree` writes a `## Fix coverage` block per landed bug from those records | script |
| `PR fix coverage` check + `PreToolUse` precheck | a `fix:` PR, or any PR carrying the section, states the four answers; the invariant must be registered and the test must exist in the checkout | script |
| Architecture review | class or instance, every writer guarded, backlog repaired on live, policy honest, learning a rule | LLM |
| `absorb-adapt` | recurring `invariant_reentered` findings and learnings, clustered into new invariants or gates | LLM |

A fix that leaves nothing persisted (a crash, a wrong label, a typo) says
`**Not a state bug:** <reason>` instead; a state the code cannot read back says
`no detector: <reason>` for re-entry. Both are claims a reviewer checks, like `silent-ok:`.

## Workflow discipline

- **The orchestrator commits the entire working tree.** Anything uncommitted when a stage
  finishes gets swept into that ticket's commit, including work unrelated to the ticket. Do not
  hand-edit files while an orchestration runs; if you must, expect the sweep and check
  `git log -p` afterwards.
- **A worktree build never migrates the live database.** Every entry point migrates what it
  opens, and the CLI in a worktree opens the primary checkout's database. That is how
  `0138` reached live two weeks before it merged and locked every main build out of writing.
  `db/shared_database_guard.py` now refuses a migration `origin/main` does not ship. If it
  refuses you, use the MCP tools or a checkout of main; never `--allow-stale` around it.
- **Backend edits need a reload:** `./scripts/reload-backend.sh`. The dev server ignores
  `.py` changes otherwise, and you will test stale code and believe your fix failed. The script
  touches `server/.self-improve-restart` and waits for the dev-server supervisor's answer: a
  build that does not import is **refused** (exit 1, traceback printed) and the previous build
  keeps serving. A bare `touch` reloads too but tells you nothing. The server's output is in
  `data/dev-server/server.log`, and `loregarden_doctor` reports a refused or failed reload.
- **Pushing from a worktree no longer breaks the pre-push suite.** Git exports an absolute
  `GIT_DIR` into hooks when you push from a worktree; tests that build throwaway repos in
  `tmp_path` inherited it (`GIT_DIR` beats `cwd`) and died with a `git add .` exit code of
  128 (`GIT_EXIT_CHECKOUT`).
  `.lefthook/scripts/hook-noninteractive.sh` now unsets `GIT_DIR`/`GIT_WORK_TREE`, so the
  `env -u GIT_DIR -u GIT_WORK_TREE` workaround is no longer needed. Still scrub the env if you
  invoke pytest yourself from a context that already has `GIT_DIR` set (e.g. nested in a hook),
  because the server's own git helpers pass the ambient environment through.
- **Pre-push runs only the tests nearest your commits, closest first.** `select_pytest_targets.py`
  walks the import graph (string constants included, so `import_module("loregarden.x")` counts)
  and pytest runs the tests within two imports of a changed module, plus those that read the
  package's source or name a changed file; jest runs `--changedSince`. A landing
  (`LOREGARDEN_TESTS_BASE`) runs the same nearest tests, capped at
  `LOREGARDEN_LAND_TEST_FILES` (default 300), since its tree's PR still runs CI's full suite
  in the merge queue. A hook or repo script (`.lefthook/scripts/`,
  `scripts/`) selects the tests that name it, or name a script that runs or imports it. A push
  never runs the full server suite: it runs at most `LOREGARDEN_PUSH_TEST_FILES` (default 40)
  files, closest first, and a change it cannot map (`conftest.py`, `pyproject.toml`, anything
  outside `server/`/`client/`) or that reaches nothing runs what the rest of the diff reaches, or
  an even sample, and a landing does the same within its own cap. CI and the merge queue run
  everything before anything lands, so a green push *predicts* CI rather than proving it. Each
  push prints its time against `LOREGARDEN_PUSH_BUDGET_SECONDS` (default 300) and logs it, with
  any full-suite reason; `.lefthook/scripts/push_run_log.py report --repo .` gives the 7-day
  median and fallback count. Any hook pytest run, push or landing, is stopped at
  `LOREGARDEN_TEST_WALL_LIMIT_SECONDS` (default 1800) and fails, naming the slowest files and
  the tests still running (`wall_limit.py`). Test files that passed on the same committed tree in the last day,
  by hand or in an earlier push, are not run again (`pass_receipt.py`), so commit before the run
  you want to count. `LOREGARDEN_FULL_TESTS=1` forces the full run;
  `LOREGARDEN_TESTS_BASE=<ref>` asks what a given range would run.

- **Land a PR through the merge queue, not `gh pr merge`.** `loregarden_enqueue_merge
  pr_number=<n> workspace_slug=loregarden` merges it onto main's tip, waits for the required
  checks on that result, refuses it if any other check fails there, and lands it, so nobody
  updates a stale branch by hand. A `PreToolUse` hook
  (`.claude/hooks/pr_merge_queue_precheck.py`) refuses `gh pr merge` and names the call.
  The queue pushes its staged commit onto the PR's branch, and adopts any push you make there.
  To wait for it, run `./scripts/loregarden-cli.sh merge-queue wait <entry-id>` in the
  background: exit 0 merged, 1 stopped (reason printed), 75 no verdict (its deadline passed, or
  the server that runs the queue stopped answering). Do not write a polling loop.
  What lands, the dev server then runs: on each CI poll tick it fast-forwards its own checkout
  onto main and reloads when `server/` changed, once no agent work is in flight
  (`services/follow_main.py`). A checkout on another branch, with local commits on main, or
  with uncommitted changes to a landed file is left alone and reported by `loregarden_doctor`
  (`server_follows_main`). `LOREGARDEN_FOLLOW_MAIN=0` pins the server to what you checked out.

- Use `task dev` / `task server` / `task client`. Do not start servers ad-hoc.

## A gate you tripped is yours to fix

The gates encode the standards this repo has decided on. Tripping one is not an obstacle between
you and your change; it *is* part of your change. Fix the cause and move on; do not ask which
gate to skip, and never reach for `--no-verify`, `LEFTHOOK=0`, or `LEFTHOOK_EXCLUDE`.
`agents/hook_bypass_guard.py` denies all three, plus `git commit -n` and `git -c
core.hooksPath=…`, as a `PreToolUse` hook in this repo's `.claude/settings.json`, the
loregarden plugin, and every Claude or Cursor run the control plane spawns; the permission
bridge gives the same answer. Codex and opencode runs get no such hook.

This includes the case that feels unfair: **a file already over a limit before you touched it.**
The size, complexity and organization gates run on the whole staged file, not on your diff, so
editing one line of an oversized component makes its 1200-line cap (`MAX_FILE_LINES`) yours
to satisfy. The one that prompted this was 1673 lines, measured 2026-08-30. That is
deliberate. It is how a file that has been growing unchecked finally gets split, and the person
who touched it next is the one holding the context to do it. Extract the cohesive piece, keep
state where it is, let `tsc`/`pytest` prove the seam, and say in the PR why an unrelated-looking
refactor is in the diff.

Two failure modes to avoid when fixing:

- **Do not trade one gate for another.** A `getattr`/`setattr` table that satisfies the
  complexity gate trips the organization gate. Reach for the structured API instead
  (`model_dump(exclude_none=True)` into `sqlmodel_update`).
- **Run the gate directly rather than through a commit.** `.lefthook/scripts/*` take a
  `--scope worktree` flag, and `loregarden_check_organization` answers before you spend a commit
  finding out.

## Anti-patterns

See `AGENTS.md` → *Anti-patterns* for the table with evidence. The short version: no report
markdown, no ticket-file hunting, no editing v1 YAML expecting an effect, no ticket IDs in
filenames, no defensive normalization, no hand-edits during an orchestration.

Four more, from the sections above: **no retrying a failing push in place of diagnosing it**,
**no asking which gate to skip** (a gate your change trips is part of your change), **no
fix for a bad state without its invariant**, and **no user-facing change that names none of
the five states**. The last one is the hardest to
notice, because it looks finished, passes review, and ships a blank pane.

## Thresholds

<!-- loregarden:thresholds:begin -->
### Thresholds, generated from the registry

34 registered rows: 28 read their live value out of the code, 6 are enforced by no constant, 7 are not evaluated. Re-run `python scripts/generate_threshold_docs.py` after editing a threshold; `server/tests/test_threshold_docs.py::test_generated_block_is_current` fails otherwise, because a stale block tells an agent a number the code does not enforce.

| Where it lives | Key | Value | Provenance | May change when | Re-run after | Cannot see |
|---|---|---|---|---|---|---|
| `.lefthook/scripts/capacity-run.sh:EXIT_QUEUE_STALLED` | `EXIT_QUEUE_STALLED` | 75 exit code | external source — https://man.freebsd.org/cgi/man.cgi?query=sysexits | never without changing every caller that reads it as 'the line stopped moving' | `server/tests/test_capacity_run_wrapper.py::test_the_stall_timeout_is_passed_to_the_cli` | whether the holder ahead is hung or merely slow |
| `.lefthook/scripts/push-base.sh:LOREGARDEN_LAND_TEST_FILES` | `LOREGARDEN_LAND_TEST_FILES` | 300 files | measured — measured 2026-11-27 over this machine's land runs: at their per-file cost this many files is about half the wall limit, beside jest and lint | raise it only together with the wall limit it has to fit inside; the merge queue runs CI's full suite on what the cap leaves out | `server/tests/test_pytest_target_selection.py::test_a_landing_takes_its_file_budget_from_the_environment_and_ignores_the_pushes` | whether the files it left out are the ones the landing can break |
| `.lefthook/scripts/push-base.sh:LOREGARDEN_PUSH_TEST_FILES` | `LOREGARDEN_PUSH_TEST_FILES` | 40 files | reasoned — the nearest forty files fit inside the push budget on this machine | raise it only together with the push budget it has to fit inside | `server/tests/test_pytest_target_selection.py::test_mappable_change_is_narrowed` | whether the files it chose are the ones the change can break |
| `.lefthook/scripts/server-tests.sh:LOREGARDEN_PUSH_BUDGET_SECONDS` | `LOREGARDEN_PUSH_BUDGET_SECONDS` | 300 seconds | reasoned — a push a person waits for, measured against the median hook run | raise it only when the median push genuinely needs longer; it is a report, not a kill | `server/tests/test_push_run_log.py::test_the_report_counts_fallbacks_and_the_median_over_the_window` | whether the suite it ran was the one the diff reaches |
| `.lefthook/scripts/server-tests.sh:LOREGARDEN_TEST_WALL_LIMIT_SECONDS` | `LOREGARDEN_TEST_WALL_LIMIT_SECONDS` | 1800 seconds | reasoned — a hook run past half an hour is hung rather than slow | lower it when the suite gets faster; raising it hides a hang | `server/tests/test_wall_limit.py::test_a_run_past_the_limit_is_stopped_and_names_its_slowest_files` | whether a run under the limit was slow for a reason worth fixing |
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
| `server/loregarden/services/review_kit.py:MAX_CAPTURE_BYTES` | `MAX_CAPTURE_BYTES` | 10 MB | reasoned — a full-page screenshot of this control plane's largest pane fits well inside it | raise it only when a legitimate capture is refused | `server/tests/test_review_queue.py::test_ingest_stores_screenshot_and_replaces_its_path` | whether the capture is of the surface the ticket changed |
| `server/loregarden/services/review_kit.py:MAX_SCREENSHOTS` | `MAX_SCREENSHOTS` | 12 screenshots | reasoned — a reviewer reads one picture per claim, and a kit past this is a gallery | raise it only when a single review genuinely needs more claims pictured | `server/tests/test_review_queue.py::test_ingest_stores_screenshot_and_replaces_its_path` | whether any picture shows what its caption claims |
| `server/loregarden/services/rework_feedback.py:MAX_REWORK_REROUTES` | `MAX_REWORK_REROUTES` | 3 reroutes | reasoned — three framings of one fix falsified in a row is evidence about the method | clear one ticket's cap with loregarden_requeue_ticket instead; raise the constant only with a named unmet criterion | `server/tests/test_rework_routing.py::test_a_reject_at_the_cap_still_blocks` | whether the rounds already spent found anything a criterion asked for |
| `server/loregarden/skills/registry.py:SKILL_PROMPT_CAP` | `SKILL_PROMPT_CAP` | 3000 chars | reasoned — a skill is a procedure, and past this the rest of the prompt is squeezed out | raise it only when a skill body is genuinely longer than this and the whole body is needed in the prompt | `server/tests/test_threshold_docs.py::test_generated_block_is_current` | whether the kept characters are the useful ones |
| `the Bash tool's settings, outside this repository` | `BASH_TOOL_TIMEOUT_MS` | 600000 (no constant enforces it) | external source — https://docs.claude.com/en/docs/claude-code/settings | it is not ours to change; a run that needs longer splits the command | `server/tests/test_threshold_scan.py::test_scanner_over_the_live_corpus_reports_zero_tier1_failures` | whether a command that fits inside it was the right command |
<!-- loregarden:thresholds:end -->
