"""Fixtures shared by the friction suites (ticket `lg-carry-product-828`, spec `b2c65b12`).

Four suites need the same well-formed filing, the same initiative and the same
ticket under it: the record and its refusals, the loop key and the merge, the
roll-up on the plan view, and the per-loop evidence read. A second copy of this
payload would drift, and a drifted copy still passes its own assertions
(the reason `asserted_not_proven_helpers.py` exists next door).

Nothing here imports `loregarden.services.friction`: the suites do that, so a
collection error names the suite that needed the module rather than every one.
"""

from __future__ import annotations

from typing import Any

import pytest
from loregarden.models.domain import Ticket, TicketState, WorkItemType, Workspace
from loregarden.testing.factories import make_ticket, make_workspace_with_workflow
from sqlmodel import Session, select

#: The tool an orchestrated agent calls (F1). A string, not `McpTool.X`, so a
#: helper import cannot be what fails when the member is missing.
RECORD_TOOL = "loregarden_record_friction"

#: A filing with every field answered, whose `proposed_exit` is `allowed[0]` for
#: its role, so it owes no `why_not_earlier` (F3.5) and is actionable (F4.3).
#: Every other case in the suites is this one with overrides.
FRICTION_RECORD: dict[str, Any] = {
    "loop": "the stage boundary reruns gates the previous stage already passed",
    "role": "retry",
    "what_was_manual": "re-ran the same workspace gate by hand after the boundary failed it",
    "should_the_system_have_handled_it": True,
    "proposed_exit": "mechanical_check",
    "outside_judge": "the gate's own exit status on a rerun of the same commit",
    "improvement_metric": "gate reruns per stage transition",
    "proposed_owner_workspace": "loregarden",
}


def record_values(base: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
    """A copy of ``base`` (FRICTION_RECORD by default) with ``overrides`` applied.

    A key whose value is ``None`` is REMOVED rather than passed as null, so a
    case can say "filed without an outside judge" without deciding whether the
    omission is an absent key or an explicit null.
    """
    values = dict(base if base is not None else FRICTION_RECORD)
    values.update(overrides)
    return {key: value for key, value in values.items() if value is not None}


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session) -> Workspace:
    """The seeded workspace. `proposed_owner_workspace` must name a real slug (R7)."""
    return db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


@pytest.fixture(name="other_workspace")
def other_workspace_fixture(db_session: Session) -> Workspace:
    """A second REAL workspace, for the owner outside the initiative (F7.4).

    With a workflow template, because its tickets have to be executable work
    items for the plan graph to hold them.
    """
    return make_workspace_with_workflow(db_session, slug="tinkercg")


@pytest.fixture(name="initiative")
def initiative_fixture(db_session: Session) -> Ticket:
    return make_ticket(
        db_session,
        workspace_id=None,
        external_id="init-friction-1",
        title="Improve the system that builds it",
        work_item_type=WorkItemType.INITIATIVE,
    )


@pytest.fixture(name="milestone")
def milestone_fixture(db_session: Session, workspace: Workspace, initiative: Ticket) -> Ticket:
    return make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="lg-friction-ms-1",
        title="Friction as data",
        work_item_type=WorkItemType.MILESTONE,
        parent_ticket_id=initiative.id,
    )


def leaf(
    session: Session,
    workspace: Workspace,
    parent: Ticket,
    external_id: str,
    *,
    title: str = "A ticket a run was on",
    state: TicketState = TicketState.IN_PROGRESS,
) -> Ticket:
    """A work item under ``parent`` — a node of the initiative's plan graph."""
    return make_ticket(
        session,
        workspace_id=workspace.id,
        external_id=external_id,
        title=title,
        state=state,
        parent_ticket_id=parent.id,
    )


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, workspace: Workspace, milestone: Ticket) -> Ticket:
    """The ticket the filing run is on — inside the initiative's plan graph."""
    return leaf(db_session, workspace, milestone, "lg-friction-t-1", title="The filing ticket")


@pytest.fixture(name="outside_ticket")
def outside_ticket_fixture(db_session: Session, workspace: Workspace) -> Ticket:
    """A ticket with no initiative above it: a filing the roll-up must not count (F7.5)."""
    return make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="lg-friction-outside-1",
        title="A ticket outside every initiative",
        state=TicketState.IN_PROGRESS,
    )
