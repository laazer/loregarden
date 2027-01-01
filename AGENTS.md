# PROJECT KNOWLEDGE BASE

Navigational reference for agents working in **loregarden**. For operating rules (how to
behave, what to ask, what not to do), read `CLAUDE.md`.

## EDITING THIS FILE

- Keep it at or under 26,000 bytes (`AGENTS_MD_BUDGET_BYTES`), and any nested one
  at or under 5,000 bytes (`NESTED_RULES_BUDGET_BYTES`), because Codex stops reading project
  instructions once root and nested files together reach its limit.
  `agent_rules_budget_check.py` refuses more.
- Add a rule only when the same mistake repeats or a review catches it. One session's lesson goes
  to `loregarden_append_learning`, `loregarden_append_checkpoint` or the commit message.
- Write one rule per bullet or row, imperative, with at most one because-clause naming the failure
  it prevents.
- Point at a check instead of restating what it asserts. The list is `CLAUDE.md` → *Rules a check
  enforces*.
- Put depth in the topic's owner, listed in `CLAUDE.md` → *Where the detail lives*, and name the
  destination in the PR when you move a rule.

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
| Approvals / permissions | `agents/executors/permission_bridge.py` (run loop), `agents/executors/bridge_fast_approve.py` (policy chain), `agents/executors/bridge_cards.py` (inbox cards), `agents/executors/tool_auto_approve.py`, `mcp/tool_ids.py` | `AUTO_APPROVED_MCP_TOOLS`, auto_approve |
| Implementer path scope | `services/agent_scope.py`, `services/runs/run_scope_settlement.py`, `services/stages/branch_owner.py` | `AGENT_PATH_SCOPES` says who owns what; `branch_owner` sends a branch in both trees to the full-stack implementer, which has no scope; `scope_crossing_held` hands a passed stage to the owner of the files its run changed |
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

The fact that most often misleads agents: tickets, workflow templates, artifacts and run logs are
database rows (`tickets`, `workflow_templates.stages_json`, `artifacts`, `agent_runs`), and
learnings, checkpoints and blog posts are in the workspace's vault. Reach all of it through the
`loregarden_*` MCP tools; `CLAUDE.md` has the rules and
`agent_context/agents/common_assets/loregarden_mcp_v1.md` the contract.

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

A check already refuses these, and says what to do instead: report markdown and swallowed failures
(`CLAUDE.md` → *Rules a check enforces*), ticket IDs in filenames (`ticket-ids-in-filenames` in
`lefthook.yml`, at commit: rename the file), and a renamed migration id
(`test_no_merged_id_has_been_renamed_or_removed`: change `after`, never the id).

| Pattern | Why forbidden | Evidence |
|---|---|---|
| Searching for a ticket markdown file | Tickets are DB rows | `agents/stage_context.py` |
| Editing `agent_context/workflows/*.yaml` to change a workflow | v1-era; live templates are in `workflow_templates.stages_json` | `services/studio_service.py` |
| Hand-editing files while an orchestration runs | It commits the whole working tree into whatever ticket is open | commit `49096a5` re-added 13 deleted files |
| Assuming `alwaysApply: true` in prompt frontmatter does anything | A common asset reaches an agent only if its `role_file` says to read it, or the executor embeds it. `test_every_common_asset_has_a_reader` reports one nobody reads | `agents/executors/cli.py` |
| Backgrounding a CPU-load generator without `trap … EXIT` and `timeout` around the whole thing | If the shell dies first, the loops reparent to `launchd` and pin every core until someone finds them | one ran 3 days, ~90 processes, until killed by hand (2026-09-01) |

## NOTES

- **A synthetic CPU-load harness must clean up on its own.** The `trap` fires on an exit, a signal
  or a torn-down shell; `timeout` is the backstop:

  ```sh
  timeout 300 bash -c 'trap "kill $(jobs -p) 2>/dev/null" EXIT; for i in $(seq 1 12); do
  (while :; do :; done) & done; <the actual command under load>'
  ```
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
  `api/tickets.py` (1421), `artifact_service.py` (1261),
  `parallel_queue.py` (1240), `queue_lanes.py` (1133), `cli_adapters.py` (1101),
  `builtin_orchestrator.py` (1076), `agents/executors/cli.py` (1063), `docker_leases.py` (1036).
  These are refactoring candidates.
- **Known weaknesses** are catalogued in `docs/AUDIT.md`. Read it before proposing a rewrite.
- **Claude usage meters need a `user:profile` credential, and `claude setup-token` is not one.**
  That token is inference-scoped; `api.anthropic.com/api/oauth/usage` answers
  `403 OAuth token does not meet scope requirement user:profile`. The Keychain item can also be
  readable yet hold empty `accessToken`/`refreshToken` strings. That is a logged-out session,
  fixed only by signing in (the Usage modal offers it, or `claude /login`) and not by regenerating a
  token. When neither works, the fallback
  is the claude.ai session cookie: copy the `sessionKey` cookie value from a logged-in browser into
  `data/.claude-session-key` (bare value, no `sessionKey=` prefix; the file is gitignored), or
  export `CLAUDE_SESSION_KEY`. Set `CLAUDE_ORG_UUID` to pin the organization when the account
  has more than one. See `services/claude_session_usage.py`.

## Thresholds

<!-- loregarden:thresholds:begin -->
Thresholds this document quotes, from the registry (`python scripts/generate_threshold_docs.py` rewrites this; `server/tests/test_threshold_docs.py::test_generated_block_is_current` fails while it is stale):

| Key | Quoted | Where it lives | Provenance |
|---|---|---|---|
| `AGENTS_MD_BUDGET_BYTES` | 26000 bytes | `.lefthook/scripts/agent_rules_budget_check.py:AGENTS_MD_BUDGET_BYTES` | reasoned — Codex stops adding project instructions at its project_doc_max_bytes, root and nested files together, so the root file leaves room for one nested file and a short global one |
| `NESTED_RULES_BUDGET_BYTES` | 5000 bytes | `.lefthook/scripts/agent_rules_budget_check.py:NESTED_RULES_BUDGET_BYTES` | reasoned — what the root file's budget leaves of the same Codex limit |
<!-- loregarden:thresholds:end -->
