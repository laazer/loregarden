"""C9 and C10: one named call, and a prompt that does not grow with the library.

C9 is the whole point of the ticket reduced to a sentence: an agent must be able
to ASK. C10 is why it must be an ask and not an injection — 432 exports across 99
modules would be a prompt block on every stage of every ticket, and the
`CONTROL_PLANE_MODULE_CAP` has 147 characters of headroom.

The two pull against each other, which is why they are in one module: the easy
way to satisfy C9 is to render the inventory into the prompt, and the easy way to
satisfy C10 is to build nothing. Each test below says which of the two it holds.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from block_catalog_fixtures import (
    BLOCK_CATALOG_TOOL,
    LIBRARY_WORKSPACE_SLUG,
    STANDARD_MODULES,
    catalog_module,
    kit_subdir,
    lookup_module,
    write_kit,
)
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.mcp.protocol import handle_request
from loregarden.mcp.tool_ids import STAGE_DEFAULT_MCP_TOOLS, McpTool
from loregarden.models.domain import AgentRun, MemoryBriefingAssembly, Ticket, Workspace
from loregarden.services.seed import seed_database
from loregarden.services.workspace_paths import resolve_agent_context_dir
from sqlmodel import Session, select

TOOL_IDS_SRC = Path(__file__).resolve().parents[1] / "loregarden" / "mcp" / "tool_ids.py"

#: `McpTool`'s member order at the commit this stage ran on (105 members). The
#: criterion is "the diff to mcp/tool_ids.py appends and reorders nothing", and
#: `lg-carry-product-3031` claims the same file — so the assertion is on the
#: ORDER of what was already there, not on a count. Frozen as a literal because
#: comparing against HEAD would compare the file with itself.
FROZEN_MEMBERS = (
    "GET_TICKET",
    "LIST_TICKETS",
    "GET_TICKET_BY_EXTERNAL",
    "START_ORCHESTRATION",
    "START_STAGE",
    "COMPLETE_STAGE",
    "BEGIN_EXTERNAL_STAGE",
    "FINISH_EXTERNAL_STAGE",
    "SKIP_STAGE",
    "BLOCK_TICKET",
    "ATTACH_EVIDENCE",
    "ATTACH_ARTIFACT",
    "RECORD_UX_ANSWERS",
    "CLAIM_PATHS",
    "RECORD_VISUAL_QA_RESULT",
    "RECORD_FIX_COVERAGE",
    "ASK_OPERATOR",
    "LIST_OPERATOR_QUESTIONS",
    "RELAY_OPERATOR_ANSWER",
    "RECORD_ASSERTED_NOT_PROVEN",
    "OPEN_CLAIMS",
    "WRITE_DOCUMENT",
    "LIST_ARTIFACTS",
    "READ_ARTIFACT",
    "REQUEST_APPROVAL",
    "COMPLETE_ORCHESTRATION",
    "UPDATE_TICKET",
    "SET_TICKET_CONCEPTUAL",
    "LINK_DEPENDENCY",
    "UNLINK_DEPENDENCY",
    "LINK_RELATION",
    "UNLINK_RELATION",
    "CREATE_TICKET",
    "MOVE_TICKET_WORKSPACE",
    "SET_TICKET_WORKFLOW",
    "REQUEUE_TICKET",
    "PIN_STAGE_AGENT",
    "LAND_TICKET",
    "REPAIR_INTEGRATION_BRANCH",
    "RECORD_DELIVERY",
    "MERGE_PULL_REQUEST",
    "MERGE_QUEUE_STATUS",
    "ENQUEUE_MERGE",
    "DEQUEUE_MERGE",
    "SUPERSEDE_TICKET",
    "DECIDE_FINDING",
    "SETTLE_CRITERION",
    "MEMORY_STATUS",
    "APPEND_LEARNING",
    "UPSERT_MEMORY",
    "UPSERT_BLOG_POST",
    "APPEND_CHECKPOINT",
    "WRITE_HANDOFF",
    "SEARCH_PRIOR_WORK",
    "SEARCH_MEMORY",
    "CREATE_MEMORY_RELATION",
    "CHECK_ORGANIZATION",
    "CREATE_WORKSPACE",
    "BOOTSTRAP_WORKSPACE",
    "DOCTOR",
    "DISK_USAGE",
    "INTERVENTION_METRIC",
    "BRANCH_MOVES",
    "DEFER_TICKET",
    "FETCH_REFERENCE",
    "SEARCH_REFERENCE",
    "SURVEY_QUEUE",
    "SURVEY_PASS",
    "SURVEY_RECORD",
    "SURVEY_WRITE",
    "RESEARCH_REPO",
    "RESEARCH_RECORD",
    "RESERVE_DOCKER_CAPACITY",
    "RENEW_DOCKER_LEASE",
    "RELEASE_DOCKER_CAPACITY",
    "DOCKER_CAPACITY_STATUS",
    "FORCE_RELEASE_DOCKER_LEASE",
    "PRIORITIZE_CAPACITY_LEASE",
    "PUSH_FOOTPRINTS",
    "SET_PUSH_FOOTPRINT",
    "FALLBACK_CHAIN",
    "SET_FALLBACK_CHAIN",
    "CLEAR_PROVIDER_UNAVAILABLE",
    "WORKTREE_SETUP",
    "SET_WORKTREE_SETUP",
    "PURGE_FAILED_CANARIES",
    "LIST_INSTANCES",
    "LIST_UI_ACTIONS",
    "INVOKE_UI_ACTION",
    "LAUNCH_INSTANCE",
    "INSTANCE_STATUS",
    "RESTART_INSTANCE",
    "STOP_INSTANCE",
    "SYNC_GITHUB_ISSUES",
    "GET_INITIATIVE_PLAN",
    "PROPOSE_INITIATIVE_SCHEDULE",
    "SET_INITIATIVE_AUTOPILOT",
    "START_INITIATIVE_WORK",
    "MARK_NEEDS_PERSON",
    "ADD_INITIATIVE_MEMBER",
    "REMOVE_INITIATIVE_MEMBER",
    "SET_INITIATIVE_ARCHETYPE",
    "PROPOSE_FEATURE_CRITERIA",
    "REGISTER_CHAT_WAIT",
    "ASK_EARLIER_STAGE",
)


def _members_in_source() -> list[str]:
    """`McpTool`'s member names in file order, read from the source.

    From the source rather than from the enum, because the thing under
    assertion is the DIFF a reviewer reads: a member inserted in the middle
    still iterates fine and still turns a sibling's one-line append into a
    hundred-line conflict.
    """
    tree = ast.parse(TOOL_IDS_SRC.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "McpTool":
            return [
                statement.targets[0].id
                for statement in node.body
                if isinstance(statement, ast.Assign)
            ]
    raise AssertionError("McpTool is not defined in mcp/tool_ids.py")


def _registered_library(session: Session, repo: Path) -> Workspace:
    """A real `lore-eden` row over a real fixture kit on disk."""
    subdir = kit_subdir()
    kit = repo / subdir if subdir else repo
    kit.mkdir(parents=True, exist_ok=True)
    write_kit(kit, modules=STANDARD_MODULES)
    workspace = Workspace(slug=LIBRARY_WORKSPACE_SLUG, name="lore-eden", repo_path=str(repo))
    session.add(workspace)
    session.commit()
    return workspace


def _rpc(session: Session, **arguments) -> dict:
    """One `tools/call` through the JSON-RPC handler, returning the raw reply.

    Raw rather than parsed, because the two failure shapes this suite is about
    live in different places: a REFUSED call answers `result.isError`, and a
    malformed envelope answers a top-level `error`. A helper that asserted
    success would hide exactly the half C9 names.
    """
    reply = handle_request(
        session,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": BLOCK_CATALOG_TOOL, "arguments": arguments},
        },
    )
    assert reply is not None, "tools/call must answer"
    return reply


#: What `mcp/tools.py` answers for a name it does not dispatch: an unknown tool
#: falls past every branch to the run_id check (`tools.py:1054-1056`). Named so
#: the red phase reads as "not built yet" instead of as a handler defect — the
#: two need different fixes and the reply text alone does not tell them apart.
_NOT_DISPATCHED = ("run_id is required", "Unknown tool")


def _payload(reply: dict) -> dict:
    result = reply["result"]
    text = result["content"][0]["text"]
    if result.get("isError") and any(text.startswith(marker) for marker in _NOT_DISPATCHED):
        pytest.fail(
            f"`{BLOCK_CATALOG_TOOL}` is not dispatched by mcp/tools.py — the call fell past "
            f"every branch to {text!r}. lg-carry-product-897 R3 adds the handler."
        )
    assert not result.get("isError"), (
        "the tool answered isError, which an agent reads as 'this tool is broken' and "
        f"stops asking: {text}"
    )
    return json.loads(text)


# ---- C9: one named call, in every stage's grant --------------------------------------


def test_the_tool_is_a_member_of_mcptool():
    """C9 — "it is a member of McpTool".

    The enum is the single source of truth for tool names; a handler reachable
    only by a string literal is invisible to every policy set that groups
    members (stage defaults, auto-approve, orchestrated deny).
    """
    values = {member.value for member in McpTool}

    assert BLOCK_CATALOG_TOOL in values, (
        f"lg-carry-product-897 R3 adds `{BLOCK_CATALOG_TOOL}` to McpTool; the members "
        f"mentioning blocks today are {sorted(v for v in values if 'block' in v)}"
    )


def test_the_tool_is_granted_to_every_stage_by_default():
    """C9 — "granted by STAGE_DEFAULT_MCP_TOOLS".

    This grant IS the pointer. C10 forbids rendering the inventory into the
    prompt, so the only thing telling an agent the catalog exists is the tool's
    presence in the prompt's control-plane tool list. A tool implemented and not
    granted reproduces this ticket's own defect: the answer exists and nothing
    tells anyone.
    """
    granted = {member.value for member in STAGE_DEFAULT_MCP_TOOLS}

    assert BLOCK_CATALOG_TOOL in granted, (
        f"`{BLOCK_CATALOG_TOOL}` is not in STAGE_DEFAULT_MCP_TOOLS, so no stage prompt "
        "names it and no agent can call it"
    )


def test_the_tool_ids_diff_appends_and_reorders_nothing():
    """C9's last clause, and `lg-carry-product-3031`'s claim on this file.

    KILLS: a member inserted beside a related one — the tidy, natural edit. It
    changes no behaviour and turns the sibling's one-line append into a conflict
    over a hundred lines.
    """
    members = _members_in_source()

    first_difference = next(
        (i for i, (a, b) in enumerate(zip(members, FROZEN_MEMBERS)) if a != b), None
    )
    assert members[: len(FROZEN_MEMBERS)] == list(FROZEN_MEMBERS), (
        f"McpTool's existing members moved; first difference at index {first_difference}"
    )
    assert len(members) > len(FROZEN_MEMBERS), (
        "no member was appended, so the tool this ticket adds is not in the enum"
    )


def test_the_tool_is_advertised_over_tools_list(db_session):
    """C9 — "test_mcp_all_tools_smoke.py passes with it", asserted in this suite.

    That module is claimed by `lg-carry-product-3031` and discovers tools from
    the enum, so it needs no edit from this ticket — but it would report an
    advertised-and-undispatched tool as a bare failure inside a sibling's file.
    Same assertion, stated where this ticket's reviewer will read it.
    """
    listed = handle_request(db_session, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {tool["name"] for tool in listed["result"]["tools"]}

    assert BLOCK_CATALOG_TOOL in names, (
        f"`{BLOCK_CATALOG_TOOL}` is in McpTool but is not advertised over tools/list, so "
        "an agent reading its own tool list never sees it"
    )


def test_a_well_formed_call_returns_entries_and_basis(db_session, tmp_path):
    """C9 — "it returns {entries, basis} over JSON-RPC where each entry states
    what the block is and which capabilities it covers".

    Driven through the protocol handler rather than the service, because C9's
    named failure is a TRANSPORT error: a frozen dataclass nobody made
    JSON-ready raises inside `json.dumps` and reaches an agent as `isError`,
    and a service-level test cannot see that at all.
    """
    _registered_library(db_session, tmp_path / "lore-eden")

    payload = _payload(_rpc(db_session, query="confirm dialog"))

    assert set(payload) >= {"entries", "basis"}, sorted(payload)
    assert payload["entries"], "the fixture kit declares `confirm dialog` on ConfirmDialog"
    entry = payload["entries"][0]
    assert entry.get("what_it_is"), "an entry must state what the block is"
    assert entry.get("covers"), "an entry must state which capabilities it covers"
    assert entry.get("usage"), "C4's field must survive serialisation"
    assert entry.get("import_from") and entry.get("module"), (
        "an entry an agent cannot import is the same denial in a different costume"
    )


def test_a_call_against_a_workspace_with_no_library_row_returns_the_stated_failure(db_session):
    """C9 — "returns the stated failure, not a transport error and not an empty list".

    KILLS both halves at once: an unhandled exception (`isError`, which an agent
    reads as "the tool is broken") and a bare `[]` (which an agent reads as "the
    library has nothing" and writes the block). The difference between those two
    readings is this entire ticket.
    """
    reply = _rpc(db_session, query="confirm dialog")

    payload = _payload(reply)
    assert not reply["result"].get("isError"), (
        "a well-formed call against an unregistered library answered isError rather than "
        f"a stated failure: {reply['result']['content'][0]['text']}"
    )
    assert payload["entries"] == []
    assert payload["basis"]["emptiness"] != "no_overlap", (
        "an unregistered library was reported as 'nothing matched' — the reply claims the "
        "library holds no such block when the library was never opened"
    )
    assert payload["basis"]["emptiness"] == "unresolved_scope", payload["basis"]
    assert payload["basis"].get("reason"), (
        "the serialised basis must carry the reason the read failed; without it the "
        "distinction exists in Python and not in the answer an agent reads"
    )


def test_the_same_ask_twice_gives_the_same_answer(db_session, tmp_path):
    """Determinism, and a read that records nothing.

    KILLS: a handler that writes a row (a catalog query on the auto-approved
    path every stage holds must not mutate anything) or one whose entry order
    comes out of a set.
    """
    _registered_library(db_session, tmp_path / "lore-eden")

    first = _payload(_rpc(db_session, query="dialog"))
    second = _payload(_rpc(db_session, query="dialog"))

    assert first == second, "the same ask gave two answers"


# ---- C10: the prompt does not grow with the library ----------------------------------


def _entries(size: int) -> list:
    """`size` entries whose prose is long enough that rendering them would show."""
    entry_type = getattr(catalog_module(), "BlockEntry", None)
    if entry_type is None:
        pytest.fail("lg-carry-product-897 R1: `services.block_catalog` must export `BlockEntry`")
    return [
        entry_type(
            key=f"block-{i}",
            name=f"UnmistakableMarkerBlock{i}",
            kind="component",
            module=f"src/b{i}.tsx",
            what_it_is="A block that does one thing. " * 8,
            covers=(f"capability {i}",),
            covers_source="derived",
            usage="While busy every control is disabled. " * 8,
            prerequisites=(),
            import_from="@lore-eden/ui",
        )
        for i in range(size)
    ]


@pytest.fixture(name="render_prompt")
def render_prompt_fixture(db_session: Session, tmp_path):
    """One real stage prompt, rendered through the assembly that owns it.

    `_build_prompt`, not a hand-assembled string: the question is whether ANY
    block in the real assembly carries the inventory, and a test that renders
    its own subset can only answer for the blocks it thought to include.
    """
    seed_database(db_session)
    ticket = db_session.exec(select(Ticket).where(Ticket.title != "")).first()
    assert ticket is not None, "the seed must provide a ticket to render against"
    workspace = db_session.get(Workspace, ticket.workspace_id)
    run = AgentRun(
        run_code="run_block_catalog",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        skill_name="",
        stage_key="implement",
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    executor = CliAgentExecutor(db_session)

    def render() -> str:
        return executor._build_prompt(
            ticket,
            run,
            {"role_file": "agents/9_static_qa/static_qa_v1.md"},
            resolve_agent_context_dir(workspace),
            workspace,
            executor._resolve_stage_def(ticket, run),
            assembly_source=MemoryBriefingAssembly.RENDER,
        )

    return render


def test_the_rendered_prompt_is_the_same_length_for_2_and_200_entries(render_prompt, monkeypatch):
    """C10, in the criterion's own words.

    KILLS: a `## Blocks the shared library provides` block. The natural
    implementation of "an agent should know what exists" is to tell it, and at
    the real kit's 432 exports that block is the whole prompt.

    **This test's own weakness, stated because it is real:** it also passes when
    nothing is built, so it is a GUARD and not a proof of work. The proof of
    work is the C9 group above. Its job is to keep the answer retrieved rather
    than injected, now and against the next change.
    """
    monkeypatch.setattr(catalog_module(), "build_catalog", lambda _root: _entries(2))
    monkeypatch.setattr(lookup_module(), "build_catalog", lambda _root: _entries(2), raising=False)
    small = render_prompt()

    monkeypatch.setattr(catalog_module(), "build_catalog", lambda _root: _entries(200))
    monkeypatch.setattr(
        lookup_module(), "build_catalog", lambda _root: _entries(200), raising=False
    )
    large = render_prompt()

    assert len(small) == len(large), (
        f"the prompt grew by {len(large) - len(small)} characters between a 2-entry and a "
        "200-entry catalog, so the inventory is rendered rather than retrieved"
    )


def test_no_catalog_entry_reaches_the_prompt_body(render_prompt, monkeypatch):
    """C10's other half: equal lengths alone also hold for a CAPPED injection.

    KILLS: `titled_block(HEADING, catalog_text, cap=N)`. `titled_block` REPORTS
    truncation rather than failing, so a capped inventory block renders at a
    constant length, passes the test above, and still spends the prompt budget
    on every stage of every ticket — which is the 147-char-headroom risk the
    spec names as the quiet one.
    """
    monkeypatch.setattr(catalog_module(), "build_catalog", lambda _root: _entries(3))
    monkeypatch.setattr(lookup_module(), "build_catalog", lambda _root: _entries(3), raising=False)

    prompt = render_prompt()

    assert "UnmistakableMarkerBlock" not in prompt, (
        "a catalog entry reached the prompt body; C10 means the catalog is retrieved at "
        "decision time and never rendered"
    )


def test_the_tool_name_does_reach_the_prompt(render_prompt):
    """C10's complement, and the reason the grant is the pointer.

    Nothing renders the inventory — so if the NAME does not reach the prompt
    either, nothing reaches the agent at all and the feature is unreachable by
    construction. This is the one assertion in this module that would fail for a
    correct generator wired to nothing.
    """
    prompt = render_prompt()

    assert BLOCK_CATALOG_TOOL in prompt, (
        f"`{BLOCK_CATALOG_TOOL}` is granted but does not appear in the rendered prompt, so "
        "no agent is told the call exists — the catalog is built and still unaskable"
    )


def test_the_control_plane_asset_still_fits_its_cap():
    """C10's second clause, named here as well as in `test_common_asset_caps.py`.

    That module owns the general rule; this one names the number for this
    ticket's reviewer, because the asset had 147 characters of headroom when
    this stage ran and a row naming the tool must trade at least that much out.

    The cap governs what reaches a prompt, which is the asset *rendered for one
    transport* — the file holds a block per transport and only one of them is
    ever sent. Measuring the raw file instead would fail the moment anyone adds
    a transport block, for a prompt that never grew.
    """
    from loregarden.agents.mcp_context import (
        CONTROL_PLANE_MODULE_CAP,
        load_loregarden_mcp_doc,
    )
    from loregarden.models.domain import ControlPlaneTransport

    for transport in ControlPlaneTransport:
        size = len(load_loregarden_mcp_doc(transport=transport))

        assert size <= CONTROL_PLANE_MODULE_CAP, (
            f"the control-plane asset renders {size} characters for {transport.value} "
            f"against a cap of {CONTROL_PLANE_MODULE_CAP}; over the cap `titled_block` "
            "truncates it on EVERY prompt of every stage rather than failing this feature"
        )
