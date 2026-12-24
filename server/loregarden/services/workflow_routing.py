"""Apply workflow transition plans to tickets (forward advance and upstream rework)."""

from __future__ import annotations

import logging

from loregarden.agents.registry import ORCHESTRATOR_PINNED_AGENTS, get_agent
from loregarden.core.state_machine import StageRoutePlan, StateMachine
from loregarden.models.domain import (
    OrchestrationRun,
    StageStatus,
    Ticket,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.services import stage_state
from loregarden.services.studio_routing import (
    is_terminal_stage,
    resolve_classify_branch,
    resolve_stage_execution,
    should_skip_stage,
    stage_offers_agent,
)
from loregarden.services.workflow_state import (
    parse_stage_map,
    parse_stage_notes,
    reconcile_workflow_state,
    serialize_stage_map,
    set_stage_status,
)

logger = logging.getLogger(__name__)


def routes_forward(stages: list[WorkflowStageDef], from_key: str, to_key: str) -> bool:
    """True when `to_key` sits after `from_key` — the one direction rework may not go.

    Equal keys are allowed: gate-autofix re-routes a stage to itself for a redo.
    """
    ordered = [stage.key for stage in sorted(stages, key=lambda s: s.order)]
    if from_key not in ordered or to_key not in ordered:
        return False
    return ordered.index(to_key) > ordered.index(from_key)


def valid_route_targets(
    stages: list[WorkflowStageDef],
    from_key: str,
    outcome: str = "pass",
) -> list[str]:
    """Stage keys an agent may name as a route target from `from_key`.

    Empty on a pass: `next_stage_key` is a rework-only hint. Includes `from_key`
    itself, which is a legal self-redo.
    """
    if outcome != "reject":
        return []
    ordered = [stage.key for stage in sorted(stages, key=lambda s: s.order)]
    if from_key not in ordered:
        return []
    return ordered[: ordered.index(from_key) + 1]


def _validate_route_target(
    stages: list[WorkflowStageDef],
    stage_keys: set[str],
    ticket_id: str,
    *,
    from_key: str,
    outcome: str,
    next_stage_key: str,
    strict: bool,
) -> str:
    """Vet an agent-supplied route target; return why it was discarded ("" if legal).

    A plausible-but-wrong key ("implementation" for "implement") used to be taken
    at face value, parking the cursor on a phantom stage.
    """
    if next_stage_key not in stage_keys:
        reason = f"Unknown target stage '{next_stage_key}'"
    elif outcome != "reject":
        # Honoring a forward target let an agent skip stages outright.
        reason = (
            f"next_stage_key '{next_stage_key}' is only valid with outcome='reject' "
            "(upstream rework); on a pass the workflow decides the next stage"
        )
    elif routes_forward(stages, from_key, next_stage_key):
        # Mirrors the human workflow-gate check.
        reason = f"Rework stage '{next_stage_key}' must not come after stage '{from_key}'"
    else:
        return ""

    if strict:
        targets = valid_route_targets(stages, from_key, outcome)
        hint = ", ".join(targets) if targets else "(none — omit next_stage_key)"
        raise ValueError(f"{reason}. Valid targets from '{from_key}': {hint}")
    logger.warning("Discarding invalid next_stage_key on ticket %s: %s", ticket_id, reason)
    return reason


def _advance_past_skipped(
    stages: list[WorkflowStageDef],
    transitions: list[dict[str, str]],
    ticket: Ticket,
    plan: StageRoutePlan,
    outcome: str,
) -> tuple[StageRoutePlan, list[str]]:
    """Walk forward past stages whose `skip_when` this ticket already satisfies.

    Returns the settled plan and the keys passed over. Those must be recorded
    WONT_DO by the caller: next_executable_stage scans for any PENDING stage, so
    steering the cursor past one is not enough to keep it from running.

    Only forward moves skip — rework must land on the stage it was sent back to.
    """
    if outcome != "pass":
        return plan, []

    by_key = {stage.key: stage for stage in stages}
    skipped: list[str] = []
    # Bounded by the stage count: every hop consumes a distinct stage, and a
    # template with a transition cycle would otherwise spin here.
    for _ in range(len(stages)):
        target = by_key.get(plan.to_key)
        if target is None or not should_skip_stage(ticket, target, stages):
            break
        if is_terminal_stage(target):
            break
        onward = StateMachine.resolve_next_stage_key(
            stages, transitions, plan.to_key, outcome="pass"
        )
        if onward is None or onward.to_key in skipped:
            break
        skipped.append(plan.to_key)
        plan = onward
    return plan, skipped


def _record_passed_over(
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    stage_map: dict[str, StageStatus],
    *,
    skipped_keys: list[str],
    branch_from: str,
    branch_to: str,
) -> dict[str, StageStatus]:
    """Mark stages this advance stepped over as WONT_DO and persist the map.

    Covers both a `skip_when` skip and a classify branch's jumped-over span.
    Left PENDING they would hold the ticket short of DONE and still be picked up
    to run.
    """
    changed = False
    for key in skipped_keys:
        stage_map[key] = StageStatus.WONT_DO
        changed = True
    if branch_to:
        stage_map = StateMachine.skip_intermediate_stages(
            stage_map, stages, from_key=branch_from, to_key=branch_to
        )
        changed = True
    if changed:
        stage_state.rewrite_stages(
            instance,
            serialize_stage_map(stage_map, stages, notes=parse_stage_notes(instance)),
            caller="workflow_routing._record_passed_over",
        )
    return stage_map


def _classify_branch_target(
    stages: list[WorkflowStageDef],
    ticket: Ticket,
    *,
    from_key: str,
    outcome: str,
    next_stage_key: str,
) -> str:
    """Stage the completing classify route branches to, or "" for linear flow.

    Template-declared, so it deliberately bypasses _validate_route_target — that
    guard vets the agent-supplied next_stage_key, which may not jump forward.
    """
    if outcome != "pass" or next_stage_key:
        return ""
    from_stage = next((stage for stage in stages if stage.key == from_key), None)
    if from_stage is None or from_stage.stage_type != "classify":
        return ""
    return resolve_classify_branch(ticket, from_stage)


def previous_stage_key(stages: list[WorkflowStageDef], from_key: str) -> str | None:
    """Immediately preceding stage by `order` — last-resort reject-reroute target.

    Used only when neither an agent-specified reroute target nor a template
    `reject` transition exists, so a stage failure doesn't stall in BLOCKED
    forever just because the template is missing a rework route.
    """
    ordered = sorted(stages, key=lambda s: s.order)
    keys = [s.key for s in ordered]
    try:
        idx = keys.index(from_key)
    except ValueError:
        return None
    if idx <= 0:
        return None
    return keys[idx - 1]


def reject_fallback_key(
    stages: list[WorkflowStageDef], from_key: str, next_agent: str = ""
) -> str | None:
    """Where a reject with no explicit target and no template route goes.

    A reject that names an agent the rejecting stage itself runs is a hand-off
    between specialists, not a defect upstream: re-run this stage with that
    agent. Falling back to the previous stage instead sent implement's
    frontend → backend hand-off through test-break and its sign-off gate on
    every round (lg-durable-remote-336, twice). Anything else goes one stage back.
    """
    agent_id = next_agent.strip()
    stage = next((s for s in stages if s.key == from_key), None)
    if agent_id and stage is not None and stage_offers_agent(stage, agent_id):
        return from_key
    return previous_stage_key(stages, from_key)


def apply_stage_route(
    ticket: Ticket,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    transitions: list[dict[str, str]],
    *,
    from_key: str,
    outcome: str = "pass",
    next_stage_key: str = "",
    next_agent: str = "",
    blocking_issues: str = "",
    orch_run: OrchestrationRun | None = None,
    strict: bool = False,
) -> StageRoutePlan:
    """Move the workflow cursor for `ticket`.

    `strict` raises on a bad target so a live agent can retry; post-run callers
    (the stdout stage report) leave it off and get the logged fallback instead.
    """
    stage_keys = {stage.key for stage in stages}
    if strict and from_key not in stage_keys:
        raise ValueError(f"Unknown stage key: {from_key}")

    misroute_reason = ""
    if next_stage_key:
        misroute_reason = _validate_route_target(
            stages,
            stage_keys,
            ticket.id,
            from_key=from_key,
            outcome=outcome,
            next_stage_key=next_stage_key,
            strict=strict,
        )
        if misroute_reason:
            next_stage_key = ""

    branch_to = _classify_branch_target(
        stages, ticket, from_key=from_key, outcome=outcome, next_stage_key=next_stage_key
    )

    plan = StateMachine.resolve_next_stage_key(
        stages,
        transitions,
        from_key,
        outcome=outcome,
        explicit_to=next_stage_key or branch_to,
    )
    if not plan and outcome == "reject":
        fallback_key = reject_fallback_key(stages, from_key, next_agent)
        if fallback_key:
            plan = StageRoutePlan(
                from_key=from_key,
                to_key=fallback_key,
                outcome=outcome,
                upstream=True,
            )
    if not plan:
        raise ValueError(
            f"No workflow route defined from stage '{from_key}' with outcome '{outcome}'"
        )

    plan, skipped_keys = _advance_past_skipped(stages, transitions, ticket, plan, outcome)

    stage_map = parse_stage_map(instance, stages)
    if plan.upstream or outcome == "reject":
        stage_map = StateMachine.reset_upstream_stages(
            stage_map,
            stages,
            from_key=from_key,
            to_key=plan.to_key,
        )
        stage_state.rewrite_stages(
            instance,
            serialize_stage_map(stage_map, stages, notes=parse_stage_notes(instance)),
            caller="workflow_routing.apply_stage_route",
        )
        ticket.workflow_stage_key = plan.to_key
        ticket.workflow_stage_status = StageStatus.PENDING
        blocking_issues = _rework_blocking_issues(
            blocking_issues,
            misroute_reason=misroute_reason,
            to_key=plan.to_key,
            pin_refusal=_pin_reject_agent(
                ticket,
                stages,
                outcome=outcome,
                from_key=from_key,
                to_key=plan.to_key,
                next_agent=next_agent,
            ),
        )
        if blocking_issues:
            ticket.blocking_issues = blocking_issues[:2000]
        else:
            ticket.blocking_issues = ""
        ticket.next_status = "Proceed"
    else:
        stage_map = _record_passed_over(
            instance,
            stages,
            stage_map,
            skipped_keys=skipped_keys,
            branch_from=from_key if branch_to else "",
            branch_to=plan.to_key if branch_to else "",
        )
        if stage_map.get(from_key) != StageStatus.WONT_DO:
            set_stage_status(ticket, instance, stages, from_key, StageStatus.DONE)
        ticket.workflow_stage_key = plan.to_key
        ticket.blocking_issues = ""
        ticket.block_kind = None
        ticket.next_status = "Proceed"

    # Derives workflow_stage_key/status/ticket.state from the stage map.
    #
    # It used to backfill `ticket.next_agent` from the current stage's static
    # agent_id as a side effect, so this call had to come BEFORE the resolution
    # below or the backfill clobbered a deliberately-resolved value. That
    # backfill is gone — it also meant a plain `GET /api/tickets/{id}` rewrote a
    # ticket's routing — so the ordering here is no longer load-bearing.
    reconcile_workflow_state(ticket, instance, stages, persist=False)

    target_stage = next((stage for stage in stages if stage.key == plan.to_key), None)
    # next_agent is a hint an agent supplies when it calls complete_stage — it's
    # documented (loregarden_mcp_v1.md) as being for routing back to an upstream
    # agent on rework, not for steering a normal forward pass. Honoring it
    # unconditionally let a completing agent silently override the workflow
    # template's own agent assignment for the *next* stage (e.g. sending "review"
    # to whatever agent it named instead of the template's architecture_reviewer).
    agent_hint = next_agent if outcome == "reject" else ""
    chosen_agent = (agent_hint or plan.transition_agent_id or "").strip()
    if not chosen_agent and target_stage:
        chosen_agent, _ = resolve_stage_execution(ticket, target_stage)
    if chosen_agent:
        ticket.next_agent = chosen_agent
    elif target_stage and target_stage.agent_id:
        ticket.next_agent = target_stage.agent_id

    if orch_run is not None:
        orch_run.current_stage_key = plan.to_key
    return plan


def _rework_blocking_issues(
    blocking_issues: str, *, misroute_reason: str, to_key: str, pin_refusal: str
) -> str:
    """The rework message with the router's own notes about what it did not honour."""
    if misroute_reason:
        note = f"({misroute_reason}; routed to '{to_key}' instead.)"
        blocking_issues = f"{blocking_issues}\n\n{note}" if blocking_issues else note
    if pin_refusal:
        # First, not last: the field is cut at 2000 characters and rework
        # context routinely fills it, which would drop the one line saying the
        # requested agent was not honoured.
        note = f"({pin_refusal}.)"
        blocking_issues = f"{note}\n\n{blocking_issues}" if blocking_issues else note
    return blocking_issues


def _pin_reject_agent(
    ticket: Ticket,
    stages: list[WorkflowStageDef],
    *,
    outcome: str,
    from_key: str,
    to_key: str,
    next_agent: str,
) -> str:
    """Pin the agent a reject named for the rework it sends back. Returns why not, or "".

    The pin is `tickets.scope_reroute_agent`: classify routing honours it above
    its own keyword score, and dispatch consumes it once the pinned agent runs —
    so it steers exactly one re-run and cannot go stale (the 441 design). Without
    it a reject could only *ask* for a specialist in prose, and content routing
    re-dispatched the one it was rejecting, eight rounds running on
    blob-procedural-sdf-39 (lg-workflow-integrity-765).

    Valid only for an agent some stage in the rework span — the target through
    the rejecting stage — can run. Any other name would never be consumed and
    would sit on the ticket, so it is refused, and said so, rather than pinned.
    """
    agent_id = next_agent.strip()
    if outcome != "reject" or not agent_id:
        return ""
    if agent_id in ORCHESTRATOR_PINNED_AGENTS:
        # Not a scope pin: dispatch resolves it from `next_agent` itself
        # (`resolve_orchestrator_pin`), so "no agent was pinned" would be false.
        return ""
    by_key = {stage.key: stage for stage in stages}
    # A non-strict caller may route from a key the template no longer has; the
    # span then shrinks to the target rather than raising mid-reroute.
    ends = [by_key[key].order for key in (to_key, from_key) if key in by_key]
    span = [stage for stage in stages if min(ends) <= stage.order <= max(ends)]
    if get_agent(agent_id) is not None and any(stage_offers_agent(s, agent_id) for s in span):
        ticket.scope_reroute_agent = agent_id
        return ""
    reason = (
        f"Reject named agent '{agent_id}', which no stage from '{to_key}' to '{from_key}' "
        f"runs; no agent was pinned and routing chooses as usual"
    )
    logger.warning("%s (ticket %s)", reason, ticket.external_id)
    return reason


def normalize_transitions_for_api(transitions_json: str) -> list[dict[str, str]]:
    """Normalize a template's stored transitions for API/UI."""
    return normalize_transitions(StateMachine.parse_transitions(transitions_json))


def normalize_transitions(items: list[dict[str, str]]) -> list[dict[str, str]]:
    """Normalize parsed transitions for API/UI (handles YAML `when` and legacy `on` quirks)."""
    normalized: list[dict[str, str]] = []
    for item in items:
        when = StateMachine._transition_when(item)
        entry = {
            "from": item.get("from", ""),
            "to": item.get("to", ""),
            "when": when or "default",
        }
        agent_id = item.get("agent_id", "")
        if agent_id:
            entry["agent_id"] = agent_id
        normalized.append(entry)
    return normalized
