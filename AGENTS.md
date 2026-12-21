# PROJECT KNOWLEDGE BASE

Navigational reference for agents working in **loregarden**. For operating rules (how to
behave, what to ask, what not to do), read `CLAUDE.md`.

## OVERVIEW

**loregarden** is an Agent SDLC IDE: a local control plane that orchestrates multi-agent
software development. Work is tracked as tickets in SQLite, run through configurable TDD
pipelines by CLI agents (Claude Code / Cursor), gated by an approval inbox, and exposed over
MCP so external agents participate in the same workflow.

It is a FastAPI + SQLModel/SQLite backend and a React 19 + TypeScript + Vite frontend,
packaged with Tauri 2. There is no game engine here: no `.gd`, `.tscn`, `.blend`, or shader
sources. Hive (`client/src/lib/hive/`, `client/src/components/dashboard/hive/`) is a React/canvas
office simulation that visualizes agent activity; it is ordinary frontend code, not an engine
project, and its tickets belong here.

The control plane runs itself. Loregarden's own tickets are executed by loregarden's agents, so
expect to find the machinery you are editing running while you edit it.

## STRUCTURE

```
loregarden/
├── server/loregarden/
│   ├── api/          # FastAPI routes (tickets.py is the big one)
│   ├── services/     # Control-plane logic — the heart of the system
│   ├── agents/       # Agent registry, prompt assembly, CLI executors
│   │   └── executors/  # cli.py (prompt build + run), permission_bridge.py (approvals)
│   ├── mcp/          # MCP server + tool definitions (tools.py)
│   ├── models/domain # SQLModel tables + schemas
│   ├── db/           # migrations.py — ordered, version-tracked
│   ├── core/         # state_machine.py — stage/transition parsing
│   └── cli/, skills/
├── client/           # React 19 + TS 6 + Vite 8; Jest 30; oxlint; Zustand
├── src-tauri/        # Tauri 2 desktop shell
├── agent_context/    # Agent role prompts + common_assets (this repo's copy)
├── data/loregarden.db  # THE database — tickets, workflows, runs, artifacts
├── docs/             # Real documentation. docs/AUDIT.md records known weaknesses
├── scripts/          # dev-server.sh, dev-client.sh, mcp-server.sh, init-db.sh
└── .lefthook/scripts/  # Pre-commit gates
```

## WHERE TO LOOK

| Task | Location | Notes |
|------|----------|-------|
| Stage routing / classify | `services/studio_routing.py` | `resolve_stage_execution`, `resolve_classify_route`, `_route_match_score` |
| Ticket/stage/state sync | `services/workflow_state.py` | `reconcile_workflow_state` is called from many places; mind its side effects |
| Stage transitions | `services/workflow_routing.py` | `apply_stage_route`: reconcile-then-resolve ordering is deliberate |
| Running a pipeline | `services/orchestration.py`, `services/builtin_orchestrator.py` | Sweeps and commits the working tree |
| Lanes / repair holds | `services/queue_lanes.py`, `services/queue_repair.py` | A block with a live repair route keeps its lane instead of releasing it. `resolve_repair_route` decides, `_drive_repairing_entries` spends it |
| Prompt assembly | `agents/executors/cli.py` | Builds the full agent prompt; embeds MCP + memory modules |
| Injected run context | `agents/stage_context.py`, `agents/mcp_context.py` | Text every agent sees, before its role file |
| Approvals / permissions | `agents/executors/permission_bridge.py` (run loop), `agents/executors/bridge_fast_approve.py` (policy chain), `agents/executors/bridge_scope_reroute.py` (scope check), `agents/executors/bridge_cards.py` (inbox cards), `agents/executors/tool_auto_approve.py`, `mcp/tool_ids.py` | `AUTO_APPROVED_MCP_TOOLS`, agent scope check, auto_approve |
| Finding code / read budget | `services/retrieval_budget.py`, `agents/executors/tree_scan.py` | `DOCUMENT_BUDGET` whole files per run, spent through the find-code tool; `extract_tree_scans` records a search of half the tree or more |
| MCP tools | `mcp/tools.py`, `mcp/tool_ids.py` | `McpTool` names every tool; `TOOL_DEFINITIONS` holds the schemas, some appended from a tool's own `mcp/*_tool.py` module |
| Agent → role file map | `agents/registry.py` | `role_file` is resolved against the workspace's `agent_context/` |
| Thresholds an agent-facing document quotes | `services/thresholds/` | `THRESHOLDS` holds locators, never values; `resolve_locator` reads the live value textually, `scan_corpus` classifies every numeral in the corpus, `SOURCE_DOCS` says which document reaches which consumer, and `run_audit` counts it. Re-run `python scripts/generate_threshold_docs.py` after editing a row; `server/tests/test_threshold_docs.py::test_generated_block_is_current` fails otherwise, because a stale block tells an agent a number the code does not enforce |
| Creating a workspace + bootstrapping its repository | `services/workspace_bootstrap.py`, `services/workspace_github.py`, `services/operations/workspace_operations.py` | `bootstrap_workspace` runs the rungs `LADDER` names, each observing whether it is already satisfied, so a re-run reports every rung as was-already-true and changes nothing; `BootstrapReport` is what an MCP/CLI caller reads. `GithubTarget` is the opt-in's named account, refused to orchestrated runs. The two routes the client calls stay in `api/workspaces.py` and reach neither the ladder nor GitHub |
| Believed without proof (the debt class) | `services/asserted_not_proven/schemas.py`, `services/asserted_not_proven/record.py`, `services/asserted_not_proven/listing.py`, `mcp/asserted_not_proven_tools.py` | `parse_claim` refuses an owed artifact that is not a resolvable pointer; `register_claim` / `amend_claim` / `close_claim` are idempotent on (ticket, claim) and `amend_claim` RAISES on an unanswered dependent document; `open_claims` is the only operator-readable surface, merging recorded claims with `ceiling:` markers scanned out of the tree. A ceiling is not a waiver — `.lefthook/scripts/py_ceiling_marker_check.py` validates the markers |
| Migrations | `db/versions/` | One module per migration: `@migration("YYYYMMDD_name", after="<newest id on main>")`. There is no shared list. `FROZEN_MIGRATIONS` and `SHIPPED_MIGRATION_IDS` are closed at migration 0151. If another branch merged with the same `after`, the suite reports a fork: repoint yours, never rename an id |
| Schema/stage defs | `models/domain/schemas.py`, `core/state_machine.py` | `WorkflowStageDef`, `ClassifyRoute` |
| Docker + host capacity | `services/capacity/docker_leases.py`, `services/capacity/docker_ledger.py`, `services/capacity/host_capacity.py`, `services/capacity/capacity_run.py`, `services/capacity/capacity_children.py`, `services/runs/run_capacity.py`, `services/gates/gate_capacity.py` | `reserve` → bind → `release_lease`, shaped after queue admission. `drain_waiters` is the only granter: book capacity, then compare-and-set the row. Head-of-line; `capacity_passing.py` lets an agent's small standing claim pass a blocked head when that cannot delay it. Two nested pools: a docker claim is charged to the docker and host pools in one transaction, a host claim to the host pool only (`CHARGED_POOLS`). `capacity run` holds a host lease around a command; pre-push wraps its suites in it via `.lefthook/scripts/capacity-run.sh`. A child lease (`reserve_child`) draws on its parent's grant and never waits: excess is booked now or refused, so nesting cannot deadlock. Every agent run holds a slotless host lease sized by runtime (`RUNTIME_WEIGHTS`), nested under its stage's docker lease when it has one. A transition's gate commands hold a top-level host lease sized by `gates.capacity_footprint` |
| Docker reaping / probes | `services/capacity/docker_reaper.py`, `services/capacity/docker_probe.py` | `reap_docker_leases` never frees what `probe_lease_liveness` could not verify, because docker ps prints nothing both when nothing matched and when it could not ask |
| Docker waits / throttling | `services/capacity/docker_wait_estimate.py`, `services/capacity/hold_history.py`, `services/capacity/docker_poll_guard.py` | `estimate_waits` separates a forecast from a TTL bound and gives a range; holds are predicted from like-labelled work (`HoldStats`); `note_poll` refuses a fast poll without stamping the clock |
| Is the ledger being used? | `services/capacity/docker_unaccounted.py` | `unaccounted_containers` is the only signal distinguishing an adopted ledger from an ignored one. Both otherwise read as capacity-free with nothing reaped |
| Human gates / review | `services/gates/gate_approvals.py`, `services/gates/gate_checklist.py`, `services/approval_views.py`, `services/review_queue.py`, `services/review_config.py`, `services/review_launcher.py`, `services/review_kit.py`; client `hooks/useApprovalResolution.ts`, `hooks/useScreenTicket.ts`, `components/ApprovalCard.tsx`, `pages/ReviewPage.tsx`, `lib/homeNeedsYou.ts` | `create_workflow_gate_approval` raises a stage's workflow-gate approval; approving it marks the stage done. `expand_gate_checklist_for_ticket` fills the checklist (scenes from the landing merge). `approval_to_view` is what the inbox and Review page render; `useApprovalResolution` resolves one. `build_review_queue` groups pending gates by `Ticket.landed_branch`, set when a tree member lands on its root's integration branch (services/land_ticket.py). `.loregarden/review.yaml` names what a workspace can run and the paths each target shows; `services/review_config.py` offers a ticket the targets its changed files match, and `ReviewLauncher` runs one. `useScreenTicket` is the ticket the chat and terminal bars bind to, on a ticket page or the Review page; the attach-evidence MCP tool stores the review kit |
| Local instances (branch servers/clients) | `services/local_instances.py`, `api/local_instances.py` | Templates only; launching, the registry (`~/.lore-eden/instances`) and the router are `lore_eden.instances`. A branch server boots with `LOREGARDEN_SANDBOX=1` on a DB snapshot (see `Settings.sandbox`). `python -m lore_eden.instances --project loregarden url main` finds main |

## THE DATABASE IS THE SOURCE OF TRUTH

This is the single most important fact about this repo, and the one that most often misleads
agents:

- **Tickets** live in `tickets` (SQLite). There is no ticket markdown. Do not grep for one.
- **Workflow templates** live in `workflow_templates.stages_json`. The YAML under
  `agent_context/workflows/` is v1-era and is not what the current workflows use. Editing it
  changes nothing.
- **Learnings, memory, checkpoints, blog posts** live in the workspace's Obsidian vault + memory
  SQLite, written only via MCP.
- **Artifacts and run logs** live in `artifacts` / `agent_runs`.

Reach all of it through the `loregarden_*` MCP tools. `agent_context/agents/common_assets/loregarden_mcp_v1.md`
is the contract and is embedded into every run's prompt.

## COMMANDS

```bash
# Dev (never run servers ad-hoc; use these)
task setup                     # install server + client deps (after a lockfile change)
task dev                       # server + client
LOREGARDEN_DEV_LAN_ACK=1 task dev:lan   # same, on 0.0.0.0 for a phone/laptop; prints the URL. No auth: trusted networks only
task server                    # backend only
task client                    # frontend only

# Backend edits are NOT picked up automatically:
./scripts/reload-backend.sh            # reload the backend; exit 1 + traceback if refused

# Tests
server/.venv/bin/python -m pytest server/tests/ -q          # backend
cd client && npm test                                       # frontend (Jest)

# Lint / gates (also run on pre-commit via lefthook)
task hooks:py-review           # Ruff
task hooks:py-pylint           # Pylint (diff-scoped)
task hooks:py-organization     # organization guardrails
task hooks:ts-silent-failures  # swallowed rejections (add --all to audit the tree)
cd client && npm run lint      # oxlint

# Organization guardrails against any workspace (what the orchestration gate runs).
# Through server_python.sh, not a bare `python3`: the gate scripts need 3.11 and
# refuse (exit 69, EX_UNAVAILABLE) on anything older rather than grading (657).
# workspace-gates.sh is the one list of these gates; it runs each and exits 1 on a
# failure, 69 when one could not run. --list prints them.
bash .lefthook/scripts/workspace-gates.sh --repo <workspace-root> --scope worktree
scripts/install-workspace-hooks.sh [--check] (--all | <workspace-root>)   # same gates, their pre-commit
scripts/install-workspace-docs.sh [--check] (--all | [--slug <slug>] <workspace-root>)  # control-plane section in their AGENTS.md
task workspace:hooks|docs|check -- (--all | <workspace-root>)             # the same two, plus a both-blocks report
./scripts/loregarden-cli.sh mcp call loregarden_check_organization workspace_slug=<slug> action=check
task workspace:hooks:pr [-- --gh-user <account>]                 # refresh every workspace's block, one PR each
./scripts/loregarden-cli.sh git change-pr --repo <path> --branch B --title T -- <command> {worktree}
./scripts/loregarden-cli.sh capacity run --footprint heavy --label L -- <command>  # wait for host capacity, run, release

# DB (read-only: writes go through `mcp call` below, never raw SQL; see CLAUDE.md)
sqlite3 -readonly data/loregarden.db

# The `loregarden` CLI — works against the DB with no server running
# Reads work from any checkout; a write from the primary checkout is refused, naming three commands. A read from a worktree whose branch adds a migration main has not landed fails on the schema the live database lacks, and says so, naming the migrations and the remedy.
task cli -- mcp list                                        # every MCP tool + description
task cli -- mcp describe loregarden_get_ticket              # its JSON Schema
task cli -- mcp call loregarden_get_ticket ticket_id=lg-verdict-outcome-137  # external id: a bare 137 is per-workspace and refused
./scripts/loregarden-cli.sh mcp call loregarden_append_learning content=@notes.md ...  # @file / @- for long values
./scripts/loregarden-cli.sh mcp serve                       # stdio MCP proxy
./scripts/loregarden-cli.sh db init                         # fresh database (DELETES the current one)
```

> **External callers** (another service, a cron job, an MCP client that only launches
> commands) get one console script: `loregarden`, with `mcp`, `db`, `git`, `capacity` and a
> few more subcommand groups (`loregarden --help` lists them). Do not depend on
> `python -m loregarden.cli.*`, because the module layout is internal. The CLI finds the
> database through the installed package's location, so it works from any cwd; set
> `LOREGARDEN_REPO_ROOT` (or `LOREGARDEN_DATABASE_URL`) to point it at a different checkout.
> Exit codes: `0` ok, `1` the operation failed, `2` bad invocation. `capacity run` instead
> passes through its command's exit code, or `75` when the queue stalls.

> **Pushing from a git worktree** used to explode the pre-push suite with `git add .` exit-128
> errors. Git exports an absolute `GIT_DIR` into hooks, and it overrides the `cwd` of the
> throwaway repos the tests build. `.lefthook/scripts/hook-noninteractive.sh` now unsets
> `GIT_DIR`/`GIT_WORK_TREE`; the `env -u GIT_DIR -u GIT_WORK_TREE …` workaround is obsolete.

## CONVENTIONS

- **Python**: module-level imports; Pydantic v2 / SQLModel for payloads. Ruff + Pylint enforced on staged files.
- **Test isolation**: prefer `unittest.mock` (`patch`, `MagicMock`) over pytest's `monkeypatch`, unless mocking handles the case poorly (e.g. `os.environ` swaps).
- **Naming**: stable filenames describing behavior. No ticket IDs in filenames. Use `test_classify_routing.py`, not `test_82_findings.py`.
- **Git**: Conventional Commits. `git mv` for renames.
- **Migrations**: add a module to `db/versions/` (see its `__init__`); order is the `after` chain; each migration guards its own changes; never rename a merged id.
  - **Fixing a fork.** Another branch merged a migration with the same `after` as yours. Git merges cleanly, but after you bring in main, `test_the_real_chain_does_not_fork` fails (and on main, the boot log and the `migration_chain` doctor check name it). To fix:
    1. Merge `origin/main` into your branch.
    2. In your module, set `after=` to the id that merged first (the other side of the fork).
    3. Run `uv run pytest tests/test_migration_registry.py`; it should pass with no fork.
  - Change only `after`, never either id. The live database records ids, so a renamed id runs again, and `test_no_merged_id_has_been_renamed_or_removed` rejects it. If the fork reached main, repoint whichever of the two merged later.

## ADDING ONE OF THESE? IT IS REGISTERED SOMEWHERE ELSE TOO

Several rules here have the shape "a new X must also appear in Y", and Y is
not next to X. Each is held by a test that walks the tree (a *registry check*),
which runs on pre-commit (`registry-checks` in `lefthook.yml`) whenever a
staged file is under `server/loregarden`, `server/tests` or `client/src`.

| You add | Also | Held by |
|---|---|---|
| A REST route in `api/*.py` | Run it through `run_rest_operation` with an `Operation` (`services/operations/`, id in `spec.py`, tuple in `call.py`). A request body is an `OperationBody` cut from the args model. A refusal of a new kind gets its status in `api/operation_routes.py` `_STATUSES`. The route ledger only shrinks | `test_operations.py`, `test_operation_route_bodies.py` |
| An MCP tool | `McpTool` in `mcp/tool_ids.py`, backed by an operation (the tool ledger only shrinks) | `test_operations.py` |
| A UI action (`useAgentAction`) | An entry in `services/ui_action_catalog.py` | `test_ui_actions.py` |
| An app page | The `AppPage` union, `PAGE_PATHS` and `pageFromPath` in `lib/appNavigation.ts`; the route in `App.tsx`; `lib/visualQaRoutes.json`; `UiPage` in `services/ui_action_catalog.py`; a `SIDEBAR_PAGES` entry if it belongs in the rail | `tsc -b` for `PAGE_PATHS` (a `Record<AppPage, …>`); `lib/__tests__/pageRegistry.test.ts` for `pageFromPath`, the route and `visualQaRoutes.json`; `test_ui_actions.py` for `UiPage`; sidebar tests read `SIDEBAR_PAGES` |
| A CSS rule with `overflow: auto/scroll` and a bound height | An entry in `test/scrollRegionsBaseline.ts` with its measured reason. If nothing in it can take focus: `tabIndex={0}`, `scroll-focus-ring`, a role and a name on the element, and a keyboard test and an empty-state test in that component's own test file | `scrollRegions*.test.ts` |
| A `className` | A rule that defines it | `classNamesResolve.test.ts` |
| A `useQuery` with `refetchInterval` | `usePolledReadFailure` (+ `StaleReadNotice`) instead of branching on `isError` | `polledReadFailurePosture.test.ts` |
| A dialog | `ModalShell`, or `useDialogFocusTrap` + `useDialogDismiss` | `dialogsTrapFocus.test.ts` |

**Writing a new whole-tree test?** Opt it in where it is written, so the
pre-commit step finds it without a list to keep: `pytestmark =
pytest.mark.registry` in a pytest module, or a `// @registry-check` line in a
jest file. Opt in only fast tests (seconds, no network, no full-volume DB).

## ANTI-PATTERNS (THIS PROJECT)

| Pattern | Why forbidden | Evidence |
|---|---|---|
| Writing a report/summary/findings `.md` | Loregarden reads none of them; the orchestrator sweeps them into unrelated commits. Use `loregarden_attach_artifact` | 40 stray files deleted; see `loregarden_mcp_v1.md` → *No markdown deliverables* |
| Searching for a ticket markdown file | Tickets are DB rows. The prompts that implied otherwise are fixed | `agents/stage_context.py` |
| Editing `agent_context/workflows/*.yaml` to change a workflow | v1-era; live templates are in `workflow_templates.stages_json` | `services/studio_service.py` |
| Hand-editing files while an orchestration runs | It commits the whole working tree into whatever ticket is open | commit `49096a5` re-added 13 deleted files |
| Renaming a migration id (renumbering, or to fix a fork) | The live database records the id; a new name runs the body again. Fix a fork by changing `after`, not the id | `migration_ledger.py` (`prune_renumbered`); migration 0138 left out of order in `FROZEN_MIGRATIONS` |
| Ticket IDs in test/doc filenames | Produces the `TICKET_<id>_*` sprawl that was just deleted | `docs/AUDIT.md` → *Stray test-doc files* |
| `str(...).strip().lower()` defensively | Redundant normalization; normalize at the source | `.lefthook/scripts/detect-defensive-normalization.sh` |
| `run.status == "failed"`, `kind: str`, inline literal sets | Stringly-typed vocabularies. ~430 enum members already exist in `models/domain/enums.py` and `mcp/tool_ids.py`; use them, or add one | `.lefthook/scripts/py_string_vocab.py` |
| `isinstance(payload, dict)` | A schema check by hand. Model it with Pydantic at the boundary; `isinstance` on a class wants polymorphism | 220 of 238 target builtins; `py_organization_check.py` → `isinstance_errors` |
| `err instanceof Error ? err.message : "…"` | Copy-pasted 46× and drops the `ApiError` status; use `describeError(error, fallback)` | `.lefthook/scripts/ts_organization_check.cjs` |
| Swallowing an exception (`except: pass`, `catch {}`, `.catch(() => {})`, a handler that only logs at `debug`) | A failure nobody sees. Log at warning+, return a failure-carrying result, rethrow, or waive with `# silent-ok: <reason>` / `// silent-ok: <reason>` | `.lefthook/scripts/py_silent_except_check.py` |
| Returning `False`/`[]`/`{}`/`""` from a handler when the same function returns that on success | "It failed" and "there is nothing" become the same answer. This is how a crashed conflict check reported a clean merge | `services/conflict_detector.py` → `checked` |
| A discarded `run_git(..., check=False)` / `subprocess.run` result | A non-zero exit passes unnoticed; a failed `fetch origin` makes every later merge-base stale with no error | `.lefthook/scripts/py_silent_except_check.py` |
| Assuming `alwaysApply: true` in prompt frontmatter does anything | It is a Cursor convention loregarden does not honor. A common asset reaches an agent only if its `role_file` says to read it, or the executor embeds it | `agents/executors/cli.py` |
| Backgrounding a synthetic CPU-load generator (`for i in 1..N; do (while :; do :; done) & done`) without `trap ... EXIT` + `timeout` guarding the whole thing | If the guarded command hangs or the session/terminal is torn down before the manual `kill $LOADPIDS` line runs, the loops reparent to `launchd` and pin every core indefinitely, since nothing else is watching them | orphaned load-test in worktree `chat-triage-prompts-accessibility-0d5aea` ran 3 days, ~90 processes, load avg ~200, until found and killed manually (2026-09-01) |

## NOTES

- **A synthetic CPU-load harness must clean up on its own, not at the end of the script.** Wrap it
  as:

  ```sh
  timeout 300 bash -c 'trap "kill $(jobs -p) 2>/dev/null" EXIT; for i in $(seq 1 12); do
  (while :; do :; done) & done; <the actual command under load>'
  ```

  `trap ... EXIT` fires on a normal
  exit and also on a hang, a signal, or the shell being torn down, and `timeout` is the backstop
  if even that doesn't fire. See the anti-pattern above for what skipping this costs.
- **`agent_context/` is per-workspace.** `resolve_agent_context_dir` reads it from the ticket's
  workspace `repo_path`, so a run against another workspace loads that workspace's prompts, not
  these. Do not "fix" a loregarden prompt to satisfy another workspace's ticket.
- **The prompt embed is truncated**: the MCP module is cut at 12000 chars and the memory module
  at 8000 (`agents/executors/cli.py`). Content added near the end of those files can drop out
  of the prompt. The run logs the cut and attaches an error artifact to the ticket, but the agent
  still never sees the dropped sections, so check the size after editing them.
- **Complexity hotspots** (>1000 lines, measured 2026-10-12, migrations and model definitions
  left out): `permission_bridge.py` (1499), `mcp/tools.py` (1489), `memory_store.py` (1474),
  `studio_service.py` (1460), `orchestration.py` (1460), `usage_service.py` (1428),
  `api/tickets.py` (1421), `ticket_studio_service.py` (1419), `artifact_service.py` (1261),
  `parallel_queue.py` (1240), `queue_lanes.py` (1133), `cli_adapters.py` (1101),
  `builtin_orchestrator.py` (1076), `agents/executors/cli.py` (1063), `docker_leases.py` (1036).
  These are refactoring candidates.
- **Known weaknesses** are catalogued in `docs/AUDIT.md`. Read it before proposing a rewrite.
- **Claude usage meters need a `user:profile` credential, and `claude setup-token` is not one.**
  That token is inference-scoped; `api.anthropic.com/api/oauth/usage` answers
  `403 OAuth token does not meet scope requirement user:profile`. The Keychain item can also be
  readable yet hold empty `accessToken`/`refreshToken` strings. That is a logged-out session,
  fixed only by `claude /login` and not by regenerating a token. When neither works, the fallback
  is the claude.ai session cookie: copy the `sessionKey` cookie value from a logged-in browser into
  `data/.claude-session-key` (bare value, no `sessionKey=` prefix; the file is gitignored), or
  export `CLAUDE_SESSION_KEY`. Set `CLAUDE_ORG_UUID` to pin the organization when the account
  has more than one. See `services/claude_session_usage.py`.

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
