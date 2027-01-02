"""Every advertised MCP tool must be callable over JSON-RPC.

The tool list is the agent-facing API surface: prompts now route reports, checkpoints,
learnings, and memory through these names, so a tool that is advertised but errors on a
well-formed call is a silent dead end for every agent. This pins the whole surface at once —
tools/list matching the dispatcher, and each tool returning a non-error result.

Not a semantic test. It answers "is this wired", not "is the payload right"; per-tool
behaviour lives in the focused suites.
"""

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from loregarden.mcp.operation_tools import OPERATION_TOOLS
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tool_registry import EXTENDED_TOOLS
from loregarden.mcp.tools import _RUN_AWARE_HANDLERS, TOOL_DEFINITIONS, normalize_tool_arguments
from loregarden.models.domain import (
    AgentRun,
    DockerLease,
    DockerLeaseStatus,
    ProviderUnavailability,
    ProviderUnavailableCause,
    RunStatus,
    Ticket,
    TicketState,
)
from loregarden.services.workflow_service import resolve_ticket_stages
from sqlmodel import Session

#: A docker lease the smoke test seeds already released.
SETTLED_LEASE_ID = "smoke-settled-lease"
#: A docker lease the smoke test seeds still in line, for the one tool that
#: refuses anything else (prioritizing changes only the line).
WAITING_LEASE_ID = "smoke-waiting-lease"

MCP_DIR = Path(__file__).resolve().parents[1] / "loregarden" / "mcp"
#: Every module that owns dispatch for some slice of the tool surface. tools.py
#: holds the spine; ticket_edit_tools.py owns the ticket-editing handlers it
#: delegates to, and a name routed there is dispatched just as really.
MCP_DISPATCH_SRCS = (
    MCP_DIR / "tools.py",
    MCP_DIR / "ticket_edit_tools.py",
    MCP_DIR / "ticket_ops_tools.py",
    # Every new dispatch module has to be listed here or its tools read as
    # advertised-but-undispatched. This detector caught exactly that when the
    # memory handlers moved out of tools.py (lg-workflow-integrity-568), which
    # is the point of it.
    MCP_DIR / "memory_tools.py",
)

# Tools that do real work beyond bookkeeping and need care in a smoke test:
#   loregarden_start_orchestration -> BuiltinOrchestrator.execute() spawns CLI agents, so it is
#   exercised only through the external_mcp driver, which records a run and returns.
SPAWNS_AGENTS_WITH_BUILTIN_DRIVER = "loregarden_start_orchestration"
#   loregarden_move_ticket_workspace -> needs a second workspace to move to, and
#   refuses a move to the workspace the ticket is already in. The seed has one
#   workspace, so there is no well-formed call to make here; test_mcp_ticket_ops
#   builds the destination and covers it.
NEEDS_A_SECOND_WORKSPACE = "loregarden_move_ticket_workspace"
#   loregarden_create_workspace / loregarden_bootstrap_workspace -> the first
#   registers a workspace for a path and the second `git init`s, installs two
#   managed blocks into and commits in whatever is at that path. Neither is
#   bookkeeping, and a smoke call would either write a repository onto this
#   machine or (worse, with a slug whose repo_path is empty) reach loregarden's
#   own checkout. test_workspace_bootstrap and test_workspace_github drive both
#   through this same `execute_tool`, against directories in `tmp_path`.
WRITES_A_REPOSITORY_ON_DISK = (
    "loregarden_create_workspace",
    "loregarden_bootstrap_workspace",
)
#   loregarden_decide_finding -> decides a finding a run filed, so it needs a run-filed,
#   still-undecided ticket, which this seed never produces. test_scope_round drives it
#   end to end through execute_tool, as the spec run and as an operator.
NEEDS_AN_UNDECIDED_FINDING = "loregarden_decide_finding"
#   loregarden_settle_criterion -> its met path reads the ticket's checkout HEAD and its
#   delegated path needs a second ticket; test_criterion_tools drives both, as the
#   owning stage's run and as an operator.
NEEDS_A_TICKET_CHECKOUT = "loregarden_settle_criterion"
#   loregarden_begin_external_stage / _finish_external_stage -> only meaningful on an
#   orchestration run opened with external_harness set, and they check a real stage out
#   to a caller outside this process. test_external_harness.py drives both over MCP.
#   loregarden_read_artifact -> needs the id of a row written earlier in the same run,
#   which the argument table is built before; test_mcp_documents writes one and reads it.
#   loregarden_reanchor_document -> needs a written document AND a git checkout whose
#   tracked files its body cites, since the anchor set is derived from those citations
#   and hashed against that tree; the seed has no such pairing. test_document_anchors_
#   reanchor.py drives every arm of it against a real checkout.
NEEDS_A_WRITTEN_ARTIFACT = frozenset({"loregarden_read_artifact", "loregarden_reanchor_document"})
#   loregarden_merge_pull_request -> merges only a PR GitHub says can merge now, so a
#   well-formed call needs a git repository and a GitHub answering for it; the seed
#   has neither, and its honest answer here is a refusal. test_pull_request_merge.py
#   drives it over MCP against a fake GitHub.
NEEDS_A_MERGEABLE_PULL_REQUEST = "loregarden_merge_pull_request"
#   loregarden_enqueue_merge / _dequeue_merge -> enqueue needs a tree branch and an
#   open PR GitHub answers for, and dequeue an entry enqueue made; the seed has
#   neither. test_merge_queue_tools.py drives both over MCP.
NEEDS_A_QUEUED_PULL_REQUEST = frozenset({"loregarden_enqueue_merge", "loregarden_dequeue_merge"})
NEEDS_AN_EXTERNAL_HARNESS_RUN = frozenset(
    {"loregarden_begin_external_stage", "loregarden_finish_external_stage"}
)
#   loregarden_survey_{pass,record,write} -> act on a survey pass, which exists only
#   after a person admits a source from the inbox and the feeder dispatches it. The
#   seed has neither; test_reference_survey_tools.py drives all three over MCP
#   against a dispatched pass.
NEEDS_A_DISPATCHED_SURVEY_PASS = frozenset(
    {"loregarden_survey_pass", "loregarden_survey_record", "loregarden_survey_write"}
)
#   loregarden_defer_ticket -> defers only a blocked ticket; the seed ticket is not
#   blocked, and its honest answer here is a refusal. test_ticket_deferral.py drives
#   it over MCP against a blocked ticket.
NEEDS_A_BLOCKED_TICKET = "loregarden_defer_ticket"
#   loregarden_set_ticket_conceptual -> both directions need a piece in the opposite
#   state with its work model already whole: clearing needs a CONCEPTUAL piece with
#   criteria, an estimate range and a validation reference naming a done ticket or an
#   artifact on it; re-setting needs a RESOLVED one carrying both estimate bounds and
#   all three risk parts. The seed ticket has none of that, so its honest answer here
#   is a refusal. test_conceptual_transitions.py drives both directions over REST and
#   through the service.
NEEDS_A_CONCEPTUAL_PIECE = "loregarden_set_ticket_conceptual"
#: Charged to a supervised run, which a bare MCP call is not
#: (`test_retrieval_budget.py` drives it as one, and refuses it as none).
NEEDS_A_SUPERVISED_RUN = "loregarden_find_code"
#   loregarden_set_initiative_archetype -> re-chooses an INITIATIVE's archetype and
#   refuses anything else by name: the seed ticket is not an initiative, and an
#   initiative with no pieces in its subtree has no structure to re-shape, so its
#   honest answer here is a refusal. test_archetype_operation.py drives it over MCP,
#   the CLI and REST against a planted initiative.
NEEDS_AN_INITIATIVE_WITH_PIECES = "loregarden_set_initiative_archetype"
#   loregarden_ask_earlier_stage -> resumes an earlier stage's claude session in a
#   subprocess, so a well-formed call needs a stage run, an earlier one with a session
#   and a checkout, and a claude CLI. test_stage_ask.py drives it through execute_tool
#   with the subprocess mocked.
NEEDS_A_CLAUDE_SESSION = "loregarden_ask_earlier_stage"
#   loregarden_relay_operator_answer -> answers a pending inbox item, so it needs the id
#   of one raised earlier in the same run, and every call here is built before any tool
#   runs. test_operator_relay.py drives it through execute_tool, as a chat caller and as
#   a refused pipeline stage.
NEEDS_A_PENDING_INBOX_ITEM = "loregarden_relay_operator_answer"
#   loregarden_record_delivery -> records the base commit that delivered a done ticket
#   whose work shipped under another ticket, so it needs a done ticket, a git repository
#   with a remote, and a commit the base holds; the seed has none of that, and its honest
#   answer here is a refusal. test_delivery_record.py drives it through execute_tool
#   against a real repository, recording one delivery and refusing an open ticket.
NEEDS_A_DELIVERED_COMMIT = "loregarden_record_delivery"


def _rpc(client: TestClient, method: str, params: dict | None = None, rpc_id: int = 1) -> dict:
    res = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params or {}},
    )
    assert res.status_code == 200, f"{method} -> HTTP {res.status_code}: {res.text[:300]}"
    return res.json()


def _call(client: TestClient, tool: str, args: dict) -> dict:
    return _rpc(client, "tools/call", {"name": tool, "arguments": args}, rpc_id=99)


def _advertised(client: TestClient) -> set[str]:
    return {t["name"] for t in _rpc(client, "tools/list")["result"]["tools"]}


def _dispatched() -> set[str]:
    """Tool names the dispatcher actually routes — by branch or by handler table.

    Five spellings count: the `name == "loregarden_x"` literal, the
    `name == McpTool.X` form the organization gate requires of new branches, the
    run-aware handler table in tools.py, the EXTENDED_TOOLS table a tool registers in instead of growing
    `execute_tool`'s chain, and OPERATION_TOOLS, where a tool runs an operation. Reading the table through its import rather than by
    regex is deliberate: its keys are enum members, so pattern-matching the
    source would miss them and report a routed tool as undispatched — the
    detector would be enforcing the anti-pattern.
    """
    names: set[str] = set(EXTENDED_TOOLS) | set(_RUN_AWARE_HANDLERS) | set(OPERATION_TOOLS)
    for src in MCP_DISPATCH_SRCS:
        text = src.read_text()
        names |= set(re.findall(r'name == "(loregarden_[a-z_]+)"', text))
        names |= set(re.findall(r'"(loregarden_[a-z_]+)": ', text))
        names |= {
            McpTool[member].value
            for member in re.findall(r"name == McpTool\.([A-Z_]+)", text)
            if member in McpTool.__members__
        }
    return names


def test_advertised_tools_all_have_a_dispatch_branch(client: TestClient):
    """A tool in tools/list with no handler is a trap: agents call it and get an error."""
    missing = _advertised(client) - _dispatched()
    assert not missing, f"advertised but never dispatched: {sorted(missing)}"


def _dummy_argument(schema: dict) -> object:
    """A type-appropriate stand-in value for one declared property."""
    if schema.get("enum"):
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "integer":
        return 1
    if kind == "boolean":
        return True
    if kind == "object":
        return {}
    if kind == "array":
        items = schema.get("items", {})
        if items.get("type") == "object":
            return [{k: _dummy_argument(v) for k, v in items.get("properties", {}).items()}]
        return ["dummy"]
    return "dummy"


@pytest.mark.parametrize("tool", sorted(t["name"] for t in TOOL_DEFINITIONS))
def test_normalizer_preserves_every_declared_argument(tool: str):
    """A declared argument the normalizer forgets is dropped before the handler runs.

    normalize_tool_arguments rebuilds each payload from a hand-written whitelist, so a
    field added to a tool's schema but not to its branch vanishes behind a successful
    call. That is half of how acceptance_criteria went missing: widening the schema
    changed nothing until the whitelist learned the field too. Nothing tied the two
    together, so this pins them.
    """
    declared = next(t["inputSchema"]["properties"] for t in TOOL_DEFINITIONS if t["name"] == tool)
    arguments = {name: _dummy_argument(schema) for name, schema in declared.items()}

    normalized = normalize_tool_arguments(tool, arguments)

    dropped = set(declared) - set(normalized)
    assert not dropped, (
        f"{tool} declares {sorted(dropped)} but normalize_tool_arguments drops "
        f"{'it' if len(dropped) == 1 else 'them'} — agents can send the field and "
        "get a success that changed nothing."
    )


def _seed_ticket(client: TestClient) -> tuple[str, str]:
    tickets = client.get("/api/tickets").json()
    assert tickets, "seed produced no tickets"
    return tickets[0]["id"], tickets[0]["external_id"]


def _other_tickets(client: TestClient, ticket_id: str) -> tuple[str, str]:
    """The two seeded tickets the tool table needs beside the shared one.

    A distinct ticket to depend on, because a self-link is rejected; and one in
    `done`, because `loregarden_record_wrong_result` records a defect in work the
    pipeline COMPLETED and the write refuses every other state. The shared smoke
    ticket is mid-orchestration by the time the tool list runs, which is exactly
    the filing that guard exists to refuse.
    """
    tickets = client.get("/api/tickets").json()
    prereq_id = next((t["id"] for t in tickets if t["id"] != ticket_id), ticket_id)
    completed_id = next((t["id"] for t in tickets if t["state"] == TicketState.DONE.value), "")
    assert completed_id, "seed produced no done ticket for the wrong-result tool to file on"
    return prereq_id, completed_id


def _args_for(
    tool: str,
    ticket_id: str,
    external_id: str,
    run_id: str,
    memory_id: str,
    other_memory_id: str,
    stage_key: str,
    prereq_id: str,
    optional_stage_key: str,
    gate_stage_key: str,
    initiative_id: str,
    chat_session_id: str = "",
    completed_ticket_id: str = "",
    image_path: str = "",
) -> dict | None:
    """Minimal well-formed arguments per tool, mirroring each schema's `required`."""
    ws = "loregarden"
    table: dict[str, dict] = {
        "loregarden_get_ticket": {"ticket_id": ticket_id},
        # A loopback literal, so this stays a zero-network test. The SSRF guard
        # rejects it on the literal tier — no DNS lookup, no socket — and the
        # tool answers with a structured error payload rather than raising, so
        # the response is a normal result and not an isError.
        "loregarden_fetch_reference": {"url": "http://127.0.0.1:1/blocked-by-ssrf-guard"},
        # No docset, so this needs the catalog — which the autouse
        # `reference_network_refused` fixture refuses. That is the point: a
        # structured `catalog_unavailable` payload, zero network, no isError.
        "loregarden_search_reference": {"query": "smoke"},
        "loregarden_survey_queue": {"action": "list", "workspace_slug": ws},
        # An empty pattern is refused before any clone: a `refused` payload, zero network.
        "loregarden_research_repo": {
            "action": "grep",
            "url": "https://github.com/acme/rigger",
            "pattern": "",
        },
        "loregarden_research_record": {
            "action": "refute",
            "url": "https://github.com/acme/rigger",
            "capability": "builds skeletons",
            "note": "smoke",
        },
        "loregarden_set_ticket_workflow": {"ticket_id": ticket_id, "stage_key": stage_key},
        "loregarden_requeue_ticket": {"ticket_id": ticket_id, "reason": "smoke"},
        "loregarden_land_ticket": {"ticket_id": ticket_id},
        "loregarden_repair_integration_branch": {"ticket_id": ticket_id},
        "loregarden_record_ux_answers": {
            "ticket_id": ticket_id,
            "no_change_reason": "smoke: the ticket changes nothing a person can see",
        },
        "loregarden_record_visual_qa_result": {
            "ticket_id": ticket_id,
            "workspace_slug": "smoke",
            "instance_template": "",
            "outcome": "not_captured",
            # The honest smoke shape: this workspace declares no instance
            # template and no runner, so the lane captured nothing and says so.
            "not_captured": {
                "workspace_slug": "smoke",
                "missing": [".loregarden/instances.yaml", ".loregarden/review.yaml"],
            },
            "console_errors": [],
        },
        "loregarden_record_fix_coverage": {
            "ticket_id": ticket_id,
            "not_a_state_bug": "smoke: the fix leaves nothing persisted behind",
        },
        "loregarden_record_friction": {
            "ticket_id": ticket_id,
            "loop": "smoke: the friction tool is called over JSON-RPC by this suite",
            "role": "retry",
            "what_was_manual": "smoke: nothing — this filing exists to prove the tool is reachable",
            "should_the_system_have_handled_it": True,
            # The cheapest exit allowed for `retry`, so no `why_not_earlier` is
            # owed: the call under test is the transport, not the ladder.
            "proposed_exit": "mechanical_check",
            "proposed_owner_workspace": ws,
            "outside_judge": "this test, which fails when the tool stops answering",
            "improvement_metric": "advertised tools this suite leaves uncalled",
        },
        # A DONE ticket, not the shared one: the record is "a correctness defect
        # in work the pipeline COMPLETED", so the write refuses every other
        # state. The shared smoke ticket is mid-orchestration by the time this
        # runs, which is exactly the filing that guard exists to refuse.
        "loregarden_record_wrong_result": {
            "ticket_id": completed_ticket_id,
            "what_was_wrong": "smoke: nothing was wrong — this filing proves the tool is reachable",
            "completed_by": "control_plane",
            # BLANK on purpose, and the whole point of the field: the smoke
            # ticket carries no acceptance criteria, and naming one it does not
            # have is refused. A blank criterion is accepted and counted as
            # uncovered, which is the case the instrument exists for.
            "criterion": "",
            "discovered_by": "later_test",
            "how_discovered": "this suite called the tool over JSON-RPC and read the answer back",
            "could_a_check_have_caught_it": True,
        },
        "loregarden_record_asserted_not_proven": {
            "ticket_id": ticket_id,
            "operation": "record",
            "claim": "the smoke suite reaches every advertised tool over JSON-RPC",
            "member_kind": "behaviour",
            "qualifies_because": "smoke: recorded here to prove the write tool is wired",
            "owed_artifact": "server/tests/test_mcp_all_tools_smoke.py::test_every_advertised_tool_is_callable",
            "fallback": "list the tools by hand in review — named, not built",
            "upstream_id": "lg-code-knowledge-1055",
            "citation": "spec 6d686e57 §R10.9",
        },
        "loregarden_open_claims": {"workspace_slug": ws},
        "loregarden_pin_stage_agent": {
            "ticket_id": ticket_id,
            "agent_id": "backend_implementer",
            "stage_key": "implement",
            "reason": "smoke",
        },
        "loregarden_supersede_ticket": {
            "ticket_id": prereq_id,
            "title": "smoke replacement",
            "acceptance_criteria": ["It works."],
            "reason": "smoke",
        },
        "loregarden_link_dependency": {"ticket_id": ticket_id, "depends_on": prereq_id},
        "loregarden_unlink_dependency": {"ticket_id": ticket_id, "depends_on": prereq_id},
        "loregarden_link_relation": {"ticket_id": ticket_id, "related_to": prereq_id},
        "loregarden_unlink_relation": {"ticket_id": ticket_id, "related_to": prereq_id},
        "loregarden_get_ticket_by_external": {"workspace_slug": ws, "external_id": external_id},
        "loregarden_list_tickets": {"workspace_slug": ws},
        "loregarden_merge_queue_status": {"workspace_slug": ws},
        "loregarden_memory_status": {"workspace_slug": ws},
        "loregarden_search_memory": {"query": "smoke", "workspace_slug": ws},
        "loregarden_upsert_memory": {
            "title": "smoke-memory",
            "workspace_slug": ws,
            "body": "written by the MCP smoke test",
        },
        "loregarden_create_memory_relation": {
            "source_id": memory_id,
            "target_id": other_memory_id,
            "workspace_slug": ws,
        },
        "loregarden_append_learning": {
            "ticket_id": ticket_id,
            "workspace_slug": ws,
            "content": "smoke learning",
        },
        "loregarden_append_checkpoint": {
            "ticket_id": ticket_id,
            "workspace_slug": ws,
            "run_id": run_id,
            "entry": "smoke checkpoint",
        },
        "loregarden_upsert_blog_post": {
            "ticket_id": ticket_id,
            "workspace_slug": ws,
            "title": "smoke-post",
            "body": "smoke body",
        },
        "loregarden_attach_artifact": {
            "run_id": run_id,
            "kind": "log",
            "title": "smoke artifact",
            "content_json": json.dumps({"lines": []}),
        },
        "loregarden_write_document": {
            "ticket_id": ticket_id,
            "title": "smoke document",
            "body": "# Smoke\n\nwritten by the MCP smoke test",
        },
        "loregarden_list_artifacts": {"ticket_id": ticket_id},
        # High confidence and the asking stage itself: an advisory question that
        # neither blocks the stage nor holds the gate.
        "loregarden_ask_operator": {
            "ticket_id": ticket_id,
            "question": "Smoke: keep the default?",
            "options": ["Yes", "No"],
            "default": "Yes",
            "default_changes": {},
            "confidence": "high",
            "reversibility": "easy",
            "affects": stage_key,
            "stage_key": stage_key,
        },
        "loregarden_list_operator_questions": {"ticket_id": ticket_id, "include_settled": True},
        "loregarden_search_prior_work": {
            "query": "smoke prior work",
            "workspace_slug": "loregarden",
        },
        # Reads the shared UI library through the `lore-eden` workspace row,
        # which this seed does not have: the honest answer is a stated failure
        # (`unresolved_scope`) carried in the basis, not an isError and not a
        # bare empty list.
        "loregarden_list_blocks": {"query": "confirm dialog"},
        # A `light` claim, and a real grant: the pool is empty on a fresh test
        # database, so this reserves and holds. Nothing releases it, which is
        # fine — the database is thrown away with the test, and a lease left
        # held is exactly the state the reaper is designed to survive.
        "loregarden_reserve_docker_capacity": {
            "holder_label": "mcp smoke test",
            "footprint": "light",
        },
        # Both of these name a lease that does not exist, on purpose: the tools
        # answer with a structured `unknown_lease` payload rather than raising,
        # so this proves the wiring without depending on the reserve above
        # having run first.
        "loregarden_renew_docker_lease": {"lease_id": "smoke-no-such-lease"},
        "loregarden_release_docker_capacity": {"lease_id": "smoke-no-such-lease"},
        "loregarden_docker_capacity_status": {},
        # Instances: every call answers with a structured payload and none of
        # these starts a process — an unknown template is refused before spawn.
        "loregarden_list_instances": {},
        "loregarden_launch_instance": {"template": "smoke-no-such-template"},
        "loregarden_instance_status": {"instance_id": "smoke-no-such-instance"},
        "loregarden_restart_instance": {"instance_id": "smoke-no-such-instance"},
        "loregarden_stop_instance": {"instance_id": "smoke-no-such-instance"},
        # UI actions: no tab is connected here, so invoke answers with a named
        # `no_tab` failure payload rather than hanging or raising.
        "loregarden_list_ui_actions": {},
        "loregarden_invoke_ui_action": {"action": "navigate.page", "arguments": {"page": "queue"}},
        # An unknown lease is an error for force release, so it names a lease
        # seeded already settled: the call is wired up and releases nothing.
        "loregarden_force_release_docker_lease": {
            "lease_id": SETTLED_LEASE_ID,
            "reason": "smoke",
        },
        "loregarden_prioritize_capacity_lease": {
            "lease_id": WAITING_LEASE_ID,
            "reason": "smoke",
        },
        "loregarden_push_footprints": {"workspace_slug": ws},
        "loregarden_intervention_metric": {"workspace_slug": ws, "days": 7},
        "loregarden_set_push_footprint": {
            "workspace_slug": ws,
            "command": "smoke",
            "footprint": "light",
        },
        "loregarden_fallback_chain": {"workspace_slug": ws},
        "loregarden_set_fallback_chain": {"workspace_slug": ws, "entries": []},
        "loregarden_worktree_setup": {"workspace_slug": ws},
        "loregarden_set_worktree_setup": {"workspace_slug": ws, "steps": []},
        # lg-carry-product-3031: the smoke ticket is open and has no checkout,
        # so this answers "nothing was attempted" — the call is wired up and
        # removes nothing. `discard_uncommitted` is deliberately not sent: it
        # is denied to an orchestrated caller and tested in
        # tests/test_ticket_checkout_release.py.
        "loregarden_release_ticket_checkout": {
            "ticket_id": external_id,
            "workspace_slug": ws,
        },
        "loregarden_clear_provider_unavailable": {"workspace_slug": ws, "adapter": "codex"},
        "loregarden_purge_failed_canaries": {"workspace_slug": ws},
        # hooks_status only reads: the smoke test must not rewrite a real repo's
        # lefthook.yml, and `check` would shell out to both checkers over the
        # whole workspace.
        "loregarden_check_organization": {"workspace_slug": ws, "action": "hooks_status"},
        # The two config checks only read the environment; the rest shell out to
        # git over the whole workspace or stat every backend source, which is
        # more than a smoke test needs to prove the tool is wired up.
        # status only reads the link table; every other action shells out to gh.
        "loregarden_sync_github_issues": {"ticket_id": ticket_id, "action": "status"},
        "loregarden_get_initiative_plan": {"initiative_id": initiative_id},
        # Files a proposal only; the operator accepting it is what reaches the ticket.
        "loregarden_propose_feature_criteria": {
            "chat_session_id": chat_session_id,
            "criteria": ["Smoke criterion"],
        },
        # Holds a draft for review only; nothing is created until the operator's Create.
        "loregarden_propose_ticket_plan": {
            "chat_session_id": chat_session_id,
            "title": "Smoke plan",
            "items": [{"ref": "m", "work_item_type": "milestone", "title": "Smoke milestone"}],
        },
        # Named refuse payload (ok: false) for the same reason the wait below
        # answers one: this smoke thread has no RUNNING turn, so there is no
        # commit for the trailer and nothing is stored.
        "loregarden_declare_turn_ticket": {
            "chat_session_id": chat_session_id,
            "ticket_id": ticket_id,
        },
        # A real PNG on disk: the store sniffs the bytes, so a fake path errors.
        "loregarden_attach_chat_image": {
            "chat_session_id": chat_session_id,
            "path": image_path,
            "caption": "smoke",
        },
        # Named refuse payload (ok: false), not a spawn. pid 1 is not ALIVE as
        # this wait's child, so the tool answers without starting a process.
        "loregarden_register_chat_wait": {
            "pid": 1,
            "command": "true",
            "log_path": "/tmp/loregarden-smoke-chat-wait.log",
            "ticket_id": ticket_id,
        },
        # No items, a mode only: files a pending proposal and writes no target.
        "loregarden_propose_initiative_schedule": {
            "initiative_id": initiative_id,
            "rationale": "smoke",
            "items": [],
            "mode": "fixed",
        },
        # Off and empty: these drive real runs, and a smoke test must start none.
        "loregarden_set_initiative_autopilot": {"initiative_id": initiative_id, "enabled": False},
        "loregarden_start_initiative_work": {"initiative_id": initiative_id, "ticket_ids": []},
        "loregarden_mark_needs_person": {"initiative_id": initiative_id, "ticket_ids": []},
        # Added, then removed again by the next call: the ticket itself is never touched.
        "loregarden_add_initiative_member": {
            "initiative_id": initiative_id,
            "ticket_id": ticket_id,
        },
        "loregarden_remove_initiative_member": {
            "initiative_id": initiative_id,
            "ticket_id": ticket_id,
        },
        # No rescan: a smoke call reads the last scan (or says there is none).
        "loregarden_disk_usage": {},
        "loregarden_branch_moves": {"workspace_slug": ws},
        "loregarden_doctor": {
            "workspace_slug": ws,
            "checks": ["git_core_bare", "git_env_leak"],
        },
        "loregarden_attach_evidence": {
            "run_id": run_id,
            "evidence_kind": "real_surface",
            "title": "smoke evidence",
            "content_json": json.dumps({"status": 200}),
        },
        "loregarden_claim_paths": {
            "run_id": run_id,
            "paths": ["server/smoke_claim.py"],
            "reason": "smoke: declaring a file the plan did not name",
        },
        "loregarden_update_ticket": {"ticket_id": ticket_id, "state": "in_progress"},
        "loregarden_create_ticket": {
            "workspace_slug": ws,
            "title": "MCP smoke ticket",
            "work_item_type": "milestone",
        },
        "loregarden_request_approval": {
            "run_id": run_id,
            "stage_key": gate_stage_key,
            "title": "smoke approval",
        },
        "loregarden_write_handoff": {
            "ticket_id": ticket_id,
            "workspace_slug": ws,
            "from_agent": "ticket_scoper",
            "to_agent": "planner",
            "checklist": [{"item_key": "smoke_item", "item": "Smoke item", "status": "complete"}],
        },
        "loregarden_block_ticket": {"run_id": run_id, "message": "smoke block"},
        "loregarden_record_occurrence": {"ticket_id": ticket_id, "evidence": "seen in smoke"},
        "loregarden_start_orchestration": {"ticket_id": ticket_id, "driver": "external_mcp"},
        "loregarden_complete_orchestration": {"run_id": run_id},
        "loregarden_start_stage": {"run_id": run_id, "stage_key": stage_key},
        "loregarden_complete_stage": {"run_id": run_id, "stage_key": stage_key},
        # Only an optional stage may be skipped; a required one is refused by design.
        "loregarden_skip_stage": {"run_id": run_id, "stage_key": optional_stage_key},
    }
    return table.get(tool)


def _memory_node_id(client, title: str) -> str:
    """Upsert a memory node over MCP and return its graph id."""
    mem = _call(
        client,
        "loregarden_upsert_memory",
        {"title": title, "workspace_slug": "loregarden", "body": "anchor"},
    )
    assert "error" not in mem and not mem.get("result", {}).get("isError"), mem
    # upsert_memory returns {"obsidian": {"id": ...}, "graph": {"id": ...}} — no top-level id.
    payload = json.loads(mem["result"]["content"][0]["text"])
    node_id = (payload.get("graph") or {}).get("id", "")
    assert node_id, f"could not resolve a memory node id from upsert_memory: {mem}"
    return node_id


def _smoke_png(directory: Path) -> Path:
    """A real PNG for `loregarden_attach_chat_image`, which sniffs the bytes."""
    path = directory / "smoke.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    return path


def _feature_loop_chat(client: TestClient) -> str:
    """A chat thread running a feature loop, for the criteria proposal tool."""
    chats = "/api/workspaces/loregarden/baxter-chat/sessions"
    chat_session_id = client.post(chats, json={}).json()["id"]
    looped = client.post(f"{chats}/{chat_session_id}/feature", json={"title": "Smoke feature"})
    assert looped.status_code == 200, looped.text
    return chat_session_id


@pytest.mark.slow(
    reason="it calls every advertised MCP tool over JSON-RPC through a real TestClient — "
    "about 120 round trips — and what it exists to assert is that the WHOLE surface is "
    "wired, so it cannot be split without losing the question"
)
def test_every_advertised_tool_is_callable(client: TestClient, isolated_db, tmp_path):
    """Call each tool once with well-formed args; none may return a JSON-RPC error.

    Ordering matters: an orchestration run must exist before stage tools, and a run_id must
    exist before attach_artifact, so the flow is start -> stage tools -> complete.
    """
    ticket_id, external_id = _seed_ticket(client)

    started = _call(
        client, "loregarden_start_orchestration", {"ticket_id": ticket_id, "driver": "external_mcp"}
    )
    assert "error" not in started, f"start_orchestration: {started.get('error')}"
    run = json.loads(started["result"]["content"][0]["text"])
    run_id = run.get("id", "")
    assert run_id, f"start_orchestration returned no run id: {run}"
    stage_key = run.get("current_stage_key") or "triage"
    # A gate approval signs off work that ran; on an agent stage nothing has run
    # it is refused (`services.gates.gate_approvals`). Give the stage its run first.
    with Session(isolated_db) as session:
        seeded = session.get(Ticket, ticket_id)
        assert seeded is not None
        session.add_all(
            [
                AgentRun(
                    run_code="smoke-run",
                    ticket_id=ticket_id,
                    workspace_id=seeded.workspace_id,
                    agent_id="planner",
                    stage_key=stage_key,
                    status=RunStatus.SUCCEEDED,
                ),
                # A live mark, so clear_provider_unavailable has one to clear.
                ProviderUnavailability(
                    workspace_id=seeded.workspace_id,
                    adapter="codex",
                    cause=ProviderUnavailableCause.AUTH_FAILURE,
                    detail="smoke",
                ),
                DockerLease(
                    id=SETTLED_LEASE_ID, holder_label="smoke", status=DockerLeaseStatus.RELEASED
                ),
                # Bigger than any machine, so no drain a tool sets off grants it:
                # the startup sweep measures the ceiling, so a claim of nothing fits.
                DockerLease(
                    id=WAITING_LEASE_ID,
                    holder_label="smoke waiting",
                    status=DockerLeaseStatus.WAITING,
                    position=1,
                    cpus=1_000_000.0,
                    memory_mb=1_000_000_000,
                ),
            ]
        )
        session.commit()
    detail = client.get(f"/api/tickets/{ticket_id}").json()
    optional_stage_key = next((s["key"] for s in detail.get("stages", []) if s.get("optional")), "")
    assert optional_stage_key, "seed workflow has no optional stage for skip_stage to skip"
    # A workflow gate lists exit actions a person must resolve; a stage with none
    # has nothing to request (`gate_approvals.request_exit_action_gate`).
    with Session(isolated_db) as session:
        seeded = session.get(Ticket, ticket_id)
        assert seeded is not None
        _, seeded_stages = resolve_ticket_stages(session, seeded)
    gate_stage_key = next((s.key for s in seeded_stages if s.exit_actions_enabled), "")
    assert gate_stage_key, "seed workflow has no stage with exit actions to request a gate on"

    # create_memory_relation needs two real node ids: a self-edge is refused.
    memory_id = _memory_node_id(client, "smoke-anchor")
    other_memory_id = _memory_node_id(client, "smoke-anchor-2")

    prereq_id, completed_ticket_id = _other_tickets(client, ticket_id)

    initiative = client.post(
        "/api/tickets", json={"title": "Smoke initiative", "work_item_type": "initiative"}
    )
    assert initiative.status_code == 201, initiative.text
    initiative_id = initiative.json()["id"]

    chat_session_id = _feature_loop_chat(client)
    smoke_png = _smoke_png(tmp_path)

    ordered = [
        "loregarden_get_ticket",
        "loregarden_link_dependency",
        "loregarden_unlink_dependency",
        "loregarden_link_relation",
        "loregarden_unlink_relation",
        "loregarden_get_ticket_by_external",
        "loregarden_list_tickets",
        "loregarden_merge_queue_status",
        "loregarden_memory_status",
        "loregarden_search_memory",
        "loregarden_upsert_memory",
        "loregarden_create_memory_relation",
        "loregarden_append_learning",
        "loregarden_append_checkpoint",
        "loregarden_upsert_blog_post",
        "loregarden_attach_artifact",
        "loregarden_record_ux_answers",
        "loregarden_record_visual_qa_result",
        "loregarden_record_fix_coverage",
        "loregarden_record_friction",
        "loregarden_record_wrong_result",
        "loregarden_record_asserted_not_proven",
        "loregarden_record_occurrence",
        "loregarden_open_claims",
        "loregarden_write_document",
        "loregarden_list_artifacts",
        "loregarden_ask_operator",
        "loregarden_list_operator_questions",
        "loregarden_attach_evidence",
        "loregarden_claim_paths",
        "loregarden_search_prior_work",
        "loregarden_list_blocks",
        "loregarden_check_organization",
        "loregarden_doctor",
        "loregarden_disk_usage",
        "loregarden_branch_moves",
        "loregarden_get_initiative_plan",
        "loregarden_propose_initiative_schedule",
        "loregarden_propose_feature_criteria",
        "loregarden_register_chat_wait",
        "loregarden_declare_turn_ticket",
        "loregarden_attach_chat_image",
        "loregarden_propose_ticket_plan",
        "loregarden_set_initiative_autopilot",
        "loregarden_start_initiative_work",
        "loregarden_mark_needs_person",
        "loregarden_add_initiative_member",
        "loregarden_remove_initiative_member",
        "loregarden_sync_github_issues",
        "loregarden_update_ticket",
        "loregarden_create_ticket",
        "loregarden_request_approval",
        "loregarden_write_handoff",
        "loregarden_start_stage",
        "loregarden_complete_stage",
        "loregarden_skip_stage",
        "loregarden_block_ticket",
        "loregarden_set_ticket_workflow",
        "loregarden_requeue_ticket",
        "loregarden_pin_stage_agent",
        "loregarden_land_ticket",
        "loregarden_repair_integration_branch",
        "loregarden_supersede_ticket",
        "loregarden_fetch_reference",
        "loregarden_search_reference",
        "loregarden_survey_queue",
        "loregarden_research_repo",
        "loregarden_research_record",
        "loregarden_reserve_docker_capacity",
        "loregarden_renew_docker_lease",
        "loregarden_release_docker_capacity",
        "loregarden_docker_capacity_status",
        "loregarden_force_release_docker_lease",
        "loregarden_prioritize_capacity_lease",
        "loregarden_push_footprints",
        "loregarden_set_push_footprint",
        "loregarden_fallback_chain",
        "loregarden_set_fallback_chain",
        "loregarden_worktree_setup",
        "loregarden_set_worktree_setup",
        "loregarden_release_ticket_checkout",
        "loregarden_clear_provider_unavailable",
        "loregarden_purge_failed_canaries",
        "loregarden_intervention_metric",
        "loregarden_list_instances",
        "loregarden_launch_instance",
        "loregarden_instance_status",
        "loregarden_restart_instance",
        "loregarden_stop_instance",
        "loregarden_list_ui_actions",
        "loregarden_invoke_ui_action",
        "loregarden_complete_orchestration",
    ]
    advertised = _advertised(client)
    exempt = {
        SPAWNS_AGENTS_WITH_BUILTIN_DRIVER,
        NEEDS_A_SECOND_WORKSPACE,
        *WRITES_A_REPOSITORY_ON_DISK,
        NEEDS_AN_UNDECIDED_FINDING,
        NEEDS_A_TICKET_CHECKOUT,
        *NEEDS_A_WRITTEN_ARTIFACT,
        NEEDS_A_MERGEABLE_PULL_REQUEST,
        *NEEDS_AN_EXTERNAL_HARNESS_RUN,
        *NEEDS_A_DISPATCHED_SURVEY_PASS,
        *NEEDS_A_QUEUED_PULL_REQUEST,
        NEEDS_A_BLOCKED_TICKET,
        NEEDS_A_CONCEPTUAL_PIECE,
        NEEDS_A_SUPERVISED_RUN,
        NEEDS_AN_INITIATIVE_WITH_PIECES,
        NEEDS_A_CLAUDE_SESSION,
        NEEDS_A_PENDING_INBOX_ITEM,
        NEEDS_A_DELIVERED_COMMIT,
    }
    assert set(ordered) | exempt >= advertised, (
        f"tool advertised but not covered here: {sorted(advertised - (set(ordered) | exempt))}"
    )

    failures: list[str] = []
    for tool in ordered:
        if tool not in advertised:
            continue
        args = _args_for(
            tool,
            ticket_id,
            external_id,
            run_id,
            memory_id,
            other_memory_id,
            stage_key,
            prereq_id,
            optional_stage_key,
            gate_stage_key,
            initiative_id,
            chat_session_id,
            completed_ticket_id,
            str(smoke_png),
        )
        if args is None:
            failures.append(f"{tool}: no args defined in the smoke table")
            continue
        body = _call(client, tool, args)
        if "error" in body:
            failures.append(f"{tool}: {json.dumps(body['error'])[:200]}")
            continue
        result = body.get("result", {})
        if result.get("isError"):
            text = (result.get("content") or [{}])[0].get("text", "")
            failures.append(f"{tool}: isError -> {text[:200]}")

    assert not failures, "MCP tools failed:\n  " + "\n  ".join(failures)


@pytest.mark.parametrize("tool", ["loregarden_get_ticket", "loregarden_complete_stage"])
def test_unknown_ticket_is_a_clean_error_not_a_crash(client: TestClient, tool: str):
    """Agents pass bad ids. That must surface, not be silently accepted or 500.

    `lg-code-knowledge-1113` changed the shape this surfaces in, not whether
    it surfaces: an unknown ticket id is one of the recoverable conditions,
    so it now comes back as ordinary content carrying error/remedy/guidance
    rather than as `isError` with nothing to act on. The property this test
    exists for is unchanged and is asserted below — the call must never read
    as a ticket that was found.
    """
    body = _call(client, tool, {"ticket_id": "does-not-exist", "outcome": "proceed"})
    if "error" in body or body["result"].get("isError"):
        return
    payload = json.loads(body["result"]["content"][0]["text"])
    assert "does-not-exist" in payload.get("error", ""), (
        f"{tool} silently accepted an unknown ticket_id"
    )
    assert payload["remedy"].strip()
    assert payload["guidance"].strip()
