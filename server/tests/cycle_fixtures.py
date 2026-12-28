"""Workflows, pieces and runs for the cycle-accounting suites.

Three suites (`test_stage_attempts`, `test_cycle_accounting`,
`test_cycle_calibration`) all need the same two things: a workflow template
whose *attemptable* stage count is known exactly, and a ticket pinned to a
version of it with `agent_runs` hung off named stages. Writing that three times
is how the divisor in one suite drifts from the divisor in another, and the
divisor is the whole unit under test.

The stage lists here are deliberately explicit about which stages name an agent.
`lg-cycles-one-2852`'s divisor is the *attemptable* stages — those whose
definition names at least one agent — so a helper that quietly gave every stage
an agent would make the 1.0 / 1.2 / 0.9 arithmetic unfalsifiable.
"""

from __future__ import annotations

import json
from typing import Any

from loregarden.db.started_brick_children_guard import scope_control_refinement
from loregarden.models.domain import (
    AgentRun,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowTemplate,
    WorkflowTemplateVersion,
    WorkItemType,
    WorkKind,
    Workspace,
)
from sqlmodel import Session

#: A stage that produces no run: the agentless terminal marker every seeded
#: template ends with. Counting it in the divisor is what makes a clean trip
#: 0.9 instead of AC1's pinned 1.0, so every fixture here carries one.
DONE_STAGE: dict[str, Any] = {
    "key": "done",
    "name": "Done",
    "agent_id": "",
    "order": 99,
    "terminal": True,
}


def agent_stage(key: str, order: int, *, agent_id: str = "", **extra: Any) -> dict[str, Any]:
    """One attemptable stage: it names an agent, so a run on it is a trip through it."""
    return {
        "key": key,
        "name": key.replace("-", " ").title(),
        "agent_id": agent_id or f"{key}_agent",
        "order": order,
        **extra,
    }


def attemptable_stages(count: int, *, prefix: str = "s") -> list[dict[str, Any]]:
    """`count` stages that each name an agent, plus the agentless terminal marker.

    So a workflow of `attemptable_stages(10)` has 11 stages and a divisor of 10.
    """
    return [agent_stage(f"{prefix}{n}", n) for n in range(1, count + 1)] + [DONE_STAGE]


def make_template(
    session: Session,
    *,
    slug: str,
    stages: list[dict[str, Any]],
    version: int = 1,
) -> WorkflowTemplate:
    """A template, with a version snapshot so a pinned instance can be resolved."""
    template = WorkflowTemplate(
        slug=slug,
        name=slug,
        version=version,
        stages_json=json.dumps(stages),
        transitions_json="[]",
    )
    session.add(template)
    session.commit()
    session.refresh(template)
    snapshot_version(session, template, version, stages)
    return template


def snapshot_version(
    session: Session,
    template: WorkflowTemplate,
    version: int,
    stages: list[dict[str, Any]],
) -> None:
    """Append the version snapshot `resolve_ticket_stages` reads for a pinned instance."""
    session.add(
        WorkflowTemplateVersion(
            template_id=template.id,
            version=version,
            snapshot_json=json.dumps({"stages_json": json.dumps(stages), "transitions_json": "[]"}),
        )
    )
    session.commit()


def publish_new_version(
    session: Session,
    template: WorkflowTemplate,
    stages: list[dict[str, Any]],
) -> WorkflowTemplate:
    """Bump the live template to a new version, leaving every earlier snapshot intact.

    What a studio publish does. A finished piece pinned to the old version must
    not move, which is the whole reason the divisor is read off the instance.
    """
    template.version += 1
    template.stages_json = json.dumps(stages)
    session.add(template)
    session.commit()
    session.refresh(template)
    snapshot_version(session, template, template.version, stages)
    return template


def make_cycles_workspace(
    session: Session,
    template: WorkflowTemplate,
    *,
    slug: str = "cycles",
) -> Workspace:
    workspace = Workspace(
        slug=slug,
        name=slug,
        repo_path="/loregarden-test-workspace-with-no-repo",
        workflow_template_id=template.id,
    )
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


def make_piece(
    session: Session,
    workspace: Workspace,
    template: WorkflowTemplate,
    *,
    external_id: str,
    stages: list[dict[str, Any]],
    template_version: int | None = None,
    state: TicketState = TicketState.DONE,
    kind: WorkKind = WorkKind.BUILD,
    work_item_type: WorkItemType = WorkItemType.FEATURE,
    parent_ticket_id: str | None = None,
    wont_do_stages: tuple[str, ...] = (),
    estimate_low_cycles: int | None = None,
    estimate_high_cycles: int | None = None,
) -> Ticket:
    """A ticket with a workflow instance pinned to one version of `template`."""
    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id,
        title=external_id,
        state=state,
        kind=kind,
        work_item_type=work_item_type,
        parent_ticket_id=parent_ticket_id,
        estimate_low_cycles=estimate_low_cycles,
        estimate_high_cycles=estimate_high_cycles,
    )
    session.add(ticket)
    # These fixtures reconstruct finished history, so a parent already carries a
    # done stage map by the time its children are written and
    # `started_brick_children_guard` would refuse them. The subtree is the unit
    # under test here, not the order it was filed in, so the write enters the
    # guard's own sanctioned admission, named to this one parent — exactly the
    # scope-control path the refusal points at.
    with scope_control_refinement(parent_ticket_id):
        session.commit()
    session.refresh(ticket)
    session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            template_version=template_version if template_version is not None else template.version,
            current_stage_key=stages[0]["key"],
            stages_json=json.dumps(
                [
                    {
                        "key": stage["key"],
                        "status": (
                            StageStatus.WONT_DO.value
                            if stage["key"] in wont_do_stages
                            else StageStatus.DONE.value
                        ),
                    }
                    for stage in stages
                ]
            ),
        )
    )
    session.commit()
    return ticket


def make_run(
    session: Session,
    ticket: Ticket,
    *,
    stage_key: str,
    agent_id: str = "",
    run_code: str = "",
    **fields: Any,
) -> AgentRun:
    """One `agent_runs` row on a named stage. Everything else passes through.

    Defaults are the shape of a run that *did the work*: succeeded, with measured
    usage. Every exclusion rule under test is therefore something the caller has
    to state, not something it has to remember to switch off.
    """
    fields.setdefault("status", RunStatus.SUCCEEDED)
    fields.setdefault("input_tokens", 1_000)
    fields.setdefault("output_tokens", 100)
    run = AgentRun(
        run_code=run_code or f"{ticket.external_id}-{stage_key}-{agent_id or 'a'}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=agent_id or f"{stage_key}_agent",
        stage_key=stage_key,
        **fields,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def one_run_per_stage(
    session: Session,
    ticket: Ticket,
    stages: list[dict[str, Any]],
    *,
    skip: tuple[str, ...] = (),
    unmeasured: tuple[str, ...] = (),
    tokens: int = 1_000,
) -> None:
    """A straight-through trip: one counted run on each attemptable stage.

    `skip` leaves a stage with no run at all (a skipped stage still in the
    divisor). `unmeasured` gives a stage's run no usage figures, which is the
    common production case — 32% of pieces with runs have at least one.
    """
    for stage in stages:
        if not (stage.get("agent_id") or "").strip():
            continue
        if stage["key"] in skip:
            continue
        measured = stage["key"] not in unmeasured
        make_run(
            session,
            ticket,
            stage_key=stage["key"],
            agent_id=stage["agent_id"],
            input_tokens=tokens if measured else None,
            output_tokens=0 if measured else None,
            cache_read_tokens=None,
            cache_write_tokens=None,
        )
