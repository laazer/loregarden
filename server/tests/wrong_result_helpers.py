"""Fixtures shared by the wrong-result suites (ticket `lg-carry-product-896`, spec `9ccf9540`).

Four suites need the same well-formed filing against the same really-completed
ticket under the same initiative: the record and its refusals (R1-R4), the
prohibition that a filing moves nothing (R5), the initiative's roll-up and the
paired outcome reading (R6, R7), and the intervention attribution next door.
A second copy of this payload would drift, and a drifted copy still passes its
own assertions — the reason `friction_helpers.py` exists beside it.

Nothing here imports `loregarden.services.wrong_result`: the suites do that, so
a collection error names the suite that needed the module rather than every one.

**The ticket a wrong result is filed against is DONE.** That is the whole
premise — "work the pipeline completed that turned out to be wrong" — so the
fixture ticket is `TicketState.DONE` with acceptance criteria and a settlement,
and a suite that needs an unsettled or uncompleted one says so at the call.
"""

from __future__ import annotations

from typing import Any

import pytest
from loregarden.models.domain import (
    CriterionDisposition,
    CriterionSettlement,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.testing.factories import make_ticket, make_workspace_with_workflow
from sqlmodel import Session, select

#: The tool an orchestrated agent calls. A string, not `McpTool.X`, so a helper
#: import cannot be what fails when the member is missing.
RECORD_TOOL = "loregarden_record_wrong_result"

#: The criterion the fixture ticket carries and settled. Named here because
#: three suites assert the record resolves to this ticket's own settlement.
THE_CRITERION = "The suite fails when it collects no tests"

#: `CriterionSettlement.settled_by`'s spelling, verbatim (AC2). The run code is
#: what `completed_by` carries, never the agent id and never the stage.
THE_RUN = "run:run_fb479e"

#: A filing with every field answered, against a ticket the pipeline completed,
#: naming a criterion that ticket really has. Every other case in the suites is
#: this one with overrides.
WRONG_RESULT: dict[str, Any] = {
    "what_was_wrong": "the suite exited 0 after collecting no tests at all",
    "completed_by": THE_RUN,
    "criterion": THE_CRITERION,
    "discovered_by": "later_test",
    "how_discovered": "a later ticket added one test and found the suite had never collected any",
    "could_a_check_have_caught_it": True,
}


def record_values(base: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
    """A copy of ``base`` (WRONG_RESULT by default) with ``overrides`` applied.

    A key whose value is ``None`` is REMOVED rather than passed as null, so a
    case can say "filed without naming a criterion" without deciding whether the
    omission is an absent key or an explicit null. A deliberately BLANK value is
    therefore `""`, not `None`, and the blank-criterion cases say `criterion=""`.
    """
    values = dict(base if base is not None else WRONG_RESULT)
    values.update(overrides)
    return {key: value for key, value in values.items() if value is not None}


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session) -> Workspace:
    return db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


@pytest.fixture(name="other_workspace")
def other_workspace_fixture(db_session: Session) -> Workspace:
    """A second REAL workspace, so the roll-up has more than one group (R6.2).

    With a workflow template, because its tickets have to be executable work
    items for the plan graph to hold them.
    """
    return make_workspace_with_workflow(db_session, slug="tinkercg")


@pytest.fixture(name="initiative")
def initiative_fixture(db_session: Session) -> Ticket:
    return make_ticket(
        db_session,
        workspace_id=None,
        external_id="init-outcome-1",
        title="Can this pipeline carry a product from a brief to launch?",
        work_item_type=WorkItemType.INITIATIVE,
    )


@pytest.fixture(name="milestone")
def milestone_fixture(db_session: Session, workspace: Workspace, initiative: Ticket) -> Ticket:
    return make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="lg-outcome-ms-1",
        title="The wrong-result instrument",
        work_item_type=WorkItemType.MILESTONE,
        parent_ticket_id=initiative.id,
    )


def completed_leaf(
    session: Session,
    workspace: Workspace,
    parent: Ticket,
    external_id: str,
    *,
    title: str = "Work the pipeline completed",
    criteria: list[str] | None = None,
    state: TicketState = TicketState.DONE,
) -> Ticket:
    """A work item under ``parent`` that the pipeline finished — a plan-graph node."""
    return make_ticket(
        session,
        workspace_id=workspace.id,
        external_id=external_id,
        title=title,
        state=state,
        parent_ticket_id=parent.id,
        acceptance_criteria=[THE_CRITERION] if criteria is None else criteria,
    )


def settle(
    session: Session,
    ticket: Ticket,
    *,
    criterion: str = THE_CRITERION,
    settled_by: str = THE_RUN,
) -> CriterionSettlement:
    """The settlement that claimed ``criterion`` met — what AC2's join reads back."""
    row = CriterionSettlement(
        ticket_id=ticket.id,
        criterion=criterion,
        disposition=CriterionDisposition.MET,
        settled_by=settled_by,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, workspace: Workspace, milestone: Ticket) -> Ticket:
    """The completed ticket a wrong result is filed against, with its settlement."""
    done = completed_leaf(db_session, workspace, milestone, "lg-outcome-t-1", title="Ticket 546")
    settle(db_session, done)
    return done


@pytest.fixture(name="outside_ticket")
def outside_ticket_fixture(db_session: Session, workspace: Workspace) -> Ticket:
    """A completed ticket with no initiative above it: a filing the roll-up must not count (R6.1)."""
    return make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="lg-outcome-outside-1",
        title="A completed ticket outside every initiative",
        state=TicketState.DONE,
        acceptance_criteria=[THE_CRITERION],
    )
