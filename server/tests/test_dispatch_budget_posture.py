"""The dispatch budget is a guardrail, not a boundary — and says so.

lg-workflow-integrity-584 decided this after three review rounds on 560, each of
which closed a bypass and found another. The design question underneath: is the
adversary a confused agent that wanders into the wrong tool, or one that routes
around an obstacle?

Guardrail. `orchestrated` comes from a header the agent's own `--mcp-config`
carries, so an agent with a shell can send the same request without it.
Authentication cannot close that: the agent must reach `/mcp` to do its job, so
any credential it holds is one it can reuse.

These tests pin the POSITION, not the impossible guarantee. What must not drift
is the deny-list's membership and the honesty of what it claims.
"""

from loregarden.mcp.tool_ids import ORCHESTRATED_DENIED_MCP_TOOLS, McpTool
from loregarden.models.domain import Workspace
from sqlmodel import Session, select


def test_start_orchestration_is_denied_to_an_orchestrated_agent():
    """AC5, first half. An agent inside a stage starting an orchestration forks
    the pipeline it is running — the same reason BEGIN_EXTERNAL_STAGE is denied.
    """
    assert McpTool.START_ORCHESTRATION in ORCHESTRATED_DENIED_MCP_TOOLS


def test_block_ticket_stays_available_to_an_orchestrated_agent():
    """AC5, second half, and the more interesting one.

    Blocking is the sanctioned way to stop when genuinely stuck; denying it would
    push agents to invent worse signals. The bypass it once enabled — block,
    restart orchestration, wipe the counter — was closed in 560 by narrowing
    `clear_budget` to `budget_reset_pending` alone, so the tool no longer buys
    what it used to.
    """
    assert McpTool.BLOCK_TICKET not in ORCHESTRATED_DENIED_MCP_TOOLS


def test_the_agents_own_config_carries_the_flag_it_is_judged_by():
    """The fact that makes this a guardrail, pinned so it is not rediscovered as
    a surprise in a fourth review round."""
    from loregarden.agents.mcp_context import loregarden_mcp_server_entry

    entry = loregarden_mcp_server_entry(orchestrated=True)
    headers = entry.get("headers") or entry.get("env") or {}
    assert any("Orchestrated" in key or "ORCHESTRATED" in key for key in headers), (
        "the orchestrated flag travels in the agent's own config, which is why "
        "the deny-list cannot be a boundary"
    )


def test_no_auth_credential_reaches_the_agents_mcp_config(db_session: Session):
    """Why authentication is not the fix.

    `/mcp` is not exempt from `LOREGARDEN_API_TOKEN` — only `/health` is — but
    the agent's config carries no token, so setting one breaks every agent's MCP
    tools rather than protecting them. All-or-nothing, not a gradient. If a token
    were injected here, the agent could read its own config and reuse it.
    """
    from loregarden.agents.mcp_context import loregarden_mcp_server_entry

    entry = loregarden_mcp_server_entry(orchestrated=True)
    blob = repr(entry).lower()
    assert "token" not in blob and "authorization" not in blob
    # keeps the fixture honest about which workspace this ran against
    assert db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()


def test_a_rule_a_person_wrote_on_the_ticket_lifts_the_denial(db_session: Session):
    """lg-carry-product-3293. The deny-list's own comment claims "nothing
    legitimate breaks". Two tickets on the TinkerCG initiative falsified that —
    lg-carry-product-2917 and lg-carry-product-898 both parked on a block whose
    message named `start_orchestration` as the call a person had to make.

    A rule a person wrote on the ticket naming that exact call is the decision
    that this ticket is the exception; the denial no longer applies to it.
    """
    from loregarden.models.domain import Ticket
    from loregarden.services.permission_allowlist import (
        add_ticket_allow_rule,
        ticket_allowlist_sanctions,
    )

    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    assert workspace
    ticket = Ticket(
        external_id="lg-3293-sanctioned", title="sanctioned dispatch", workspace_id=workspace.id
    )
    db_session.add(ticket)
    db_session.commit()
    tool = McpTool.START_ORCHESTRATION.value
    call = {"ticket_id": "child-123", "driver": "builtin_autopilot"}

    assert not ticket_allowlist_sanctions(
        db_session, ticket_id=ticket.id, stage_key="", tool_name=tool, tool_input=call
    )
    assert add_ticket_allow_rule(db_session, ticket.id, tool, call)
    assert ticket_allowlist_sanctions(
        db_session, ticket_id=ticket.id, stage_key="", tool_name=tool, tool_input=call
    )
    # Only the call the rule names: a different child is still denied.
    assert not ticket_allowlist_sanctions(
        db_session,
        ticket_id=ticket.id,
        stage_key="",
        tool_name=tool,
        tool_input={"ticket_id": "other", "driver": "builtin_autopilot"},
    )


def test_a_workspace_wide_rule_does_not_lift_the_denial(db_session: Session):
    """The other half of 3293. Lifting a pipeline-wide boundary for every ticket
    in a workspace is not a decision anyone makes once, so workspace scope is
    deliberately not consulted.
    """
    from loregarden.models.domain import Ticket
    from loregarden.services.permission_allowlist import (
        add_workspace_allow_rule,
        ticket_allowlist_sanctions,
    )

    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    assert workspace
    ticket = Ticket(
        external_id="lg-3293-workspace-only", title="workspace rule only", workspace_id=workspace.id
    )
    db_session.add(ticket)
    db_session.commit()
    tool = McpTool.START_ORCHESTRATION.value
    call = {"ticket_id": "child-456"}
    add_workspace_allow_rule(db_session, workspace.id, tool, call)

    assert not ticket_allowlist_sanctions(
        db_session, ticket_id=ticket.id, stage_key="", tool_name=tool, tool_input=call
    )


def test_an_unsanctioned_orchestrated_call_is_still_refused():
    """The guardrail the lift must not dissolve."""
    import pytest
    from loregarden.agents.executors.tool_auto_approve import reject_orchestrated_tool_denial

    with pytest.raises(ValueError, match="not available to orchestrated"):
        reject_orchestrated_tool_denial(McpTool.START_ORCHESTRATION.value, orchestrated=True)
    reject_orchestrated_tool_denial(
        McpTool.START_ORCHESTRATION.value, orchestrated=True, sanctioned=True
    )


def test_a_ticket_rule_naming_only_the_tool_sanctions_the_call_it_cannot_predict(
    db_session: Session,
):
    """lg-carry-product-2917's shape. Its criteria have the run create a
    disposable ticket and then dispatch it, so the `ticket_id` the sanctioned
    call carries does not exist when the rule has to be written. An exact-argument
    rule can never match it; a rule naming the tool alone covers the ticket.
    """
    from loregarden.models.domain import Ticket
    from loregarden.services.permission_allowlist import (
        add_ticket_allow_rule,
        ticket_allowlist_sanctions,
    )

    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    assert workspace
    ticket = Ticket(
        external_id="lg-3293-unpredictable", title="dispatch smoke", workspace_id=workspace.id
    )
    db_session.add(ticket)
    db_session.commit()
    tool = McpTool.START_ORCHESTRATION.value

    assert add_ticket_allow_rule(db_session, ticket.id, tool, {})
    for unpredictable in ({"ticket_id": "created-at-runtime"}, {"ticket_id": "another", "x": 1}):
        assert ticket_allowlist_sanctions(
            db_session,
            ticket_id=ticket.id,
            stage_key="implement",
            tool_name=tool,
            tool_input=unpredictable,
        ), unpredictable
    # Still only the tool the rule names.
    assert not ticket_allowlist_sanctions(
        db_session,
        ticket_id=ticket.id,
        stage_key="implement",
        tool_name=McpTool.BEGIN_EXTERNAL_STAGE.value,
        tool_input={},
    )


def test_a_stage_scoped_rule_naming_only_the_tool_stays_on_its_stage(db_session: Session):
    """The widening is still scoped: a rule written against one stage does not
    sanction the same call from another."""
    from loregarden.models.domain import Ticket
    from loregarden.services.permission_allowlist import (
        add_ticket_allow_rule,
        ticket_allowlist_sanctions,
    )

    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    assert workspace
    ticket = Ticket(
        external_id="lg-3293-stage-scoped", title="stage scoped", workspace_id=workspace.id
    )
    db_session.add(ticket)
    db_session.commit()
    tool = McpTool.START_ORCHESTRATION.value
    assert add_ticket_allow_rule(db_session, ticket.id, tool, {}, stage_key="implement")

    assert ticket_allowlist_sanctions(
        db_session,
        ticket_id=ticket.id,
        stage_key="implement",
        tool_name=tool,
        tool_input={"ticket_id": "runtime"},
    )
    assert not ticket_allowlist_sanctions(
        db_session,
        ticket_id=ticket.id,
        stage_key="review",
        tool_name=tool,
        tool_input={"ticket_id": "runtime"},
    )
