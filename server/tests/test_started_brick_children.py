"""A running brick gains no children; work found mid-run goes to scope control.

lg-work-model-2853 R4 (AC4). "Refining applies only to unstarted bricks" —
once a stage has started, adding a child silently changes what the running work
means and rolls the brick's state up from children nobody planned.

The guard is an ORM `before_flush` listener in the shape of
`db/integration_subtree_guard.py`, registered where the row is written rather
than at the call sites, because a grep of parent-setting callers is provably
incomplete: the recorded learning on `block_kind`/`blocking_issues` measured 12
setters against 22 clearers, and the census in
`tests/test_integration_subtree_writers.py` enumerates 27 files that assign
`parent_ticket_id` where the ticket proposing a guard named one.

Two scoping traps, both of which the integration-subtree guard already paid
for and both of which have a test here:

  * the listener watches the `parent_ticket_id` attribute's HISTORY, so an
    unrelated edit to a child that already sits under a started brick is not
    refused by the guard meant to stop new ones;
  * moving a child AWAY from a started brick is the clear direction, and
    refusing it would make the repair impossible with the guard installed.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest
from loregarden.db.started_brick_children_guard import (
    StartedBrickChildRefused,
    guard_started_brick_children,
    scope_control_refinement,
)
from loregarden.models.domain import (
    StageStatus,
    Ticket,
    TicketState,
    UpdateTicketRequest,
    WorkItemType,
    Workspace,
)
from loregarden.services.hierarchy_service import reparent_ticket
from loregarden.services.operations.call import run_operation
from loregarden.services.operations.spec import Caller, OperationId, Transport
from loregarden.services.operations.ticket_writes import TicketCreateArgs
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.seed import seed_database
from loregarden.services.ticket_service import TicketService
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.workflow_state import set_stage_status
from sqlalchemy import event
from sqlalchemy.orm import Session as OrmSession
from sqlmodel import Session, select
from tests.test_integration_subtree_writers import (
    _ASSIGNMENT_RE,
    _SOURCE_ROOT,
    PARENT_WRITERS,
    WAIVED_FILES,
)

#: The parent-writer census belongs in pre-commit's registry checks, like the
#: integration-subtree one: a new parent writer should fail at the commit that
#: adds it, not two stages later. (Deferred during test-design only because
#: `registry-checks.sh` runs every marked module on every commit, which would
#: have blocked the red commit these tests were written for.)
pytestmark = pytest.mark.registry


@pytest.fixture(autouse=True)
def _seeded(db_session: Session) -> None:
    seed_database(db_session)


def _workspace(session: Session) -> Workspace:
    return session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


def _brick(session: Session, external_id: str) -> Ticket:
    """An unstarted brick: a workflow instance with every stage still pending.

    A MILESTONE, because `validate_parent_assignment` refuses a parentless
    FEATURE and this fixture is about the PARENT edge; `VALID_HIERARCHY` lets a
    milestone hold the features and tasks the tests below try to add to it.
    """
    ticket = TicketService(session).create_ticket(
        workspace_slug="loregarden",
        title=external_id,
        work_item_type=WorkItemType.MILESTONE,
    )
    OrchestrationService(session).ensure_workflow_instance(ticket, commit=True)
    session.refresh(ticket)
    return ticket


def _feature_under(session: Session, holder: Ticket, external_id: str) -> Ticket:
    """A FEATURE that already has a (different) parent, ready to be reparented.

    `VALID_HIERARCHY` lets a milestone hold features and bugs only, and
    `validate_parent_assignment` refuses a parentless feature — so a ticket to
    reparent has to start life somewhere legal, or the hierarchy rules refuse
    the write before the guard under test ever sees it.
    """
    return TicketService(session).create_ticket(
        workspace_slug="loregarden",
        title=external_id,
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=holder.id,
    )


def _start_stage(session: Session, ticket: Ticket, status: StageStatus) -> Ticket:
    """Put the brick's first stage into ``status`` through the real writer."""
    instance, _ = OrchestrationService(session).ensure_workflow_instance(ticket, commit=True)
    _, stages = resolve_ticket_stages(session, ticket)
    set_stage_status(ticket, instance, stages, stages[0].key, status)
    session.add_all([ticket, instance])
    session.commit()
    session.refresh(ticket)
    return ticket


# ---- the refusal, and its reason (AC4) -------------------------------------


def test_a_child_under_an_unstarted_brick_is_allowed(db_session: Session):
    """AC4 is about STARTED bricks; refining an unstarted one is the normal path
    the whole work model is built on, so this is the control every refusal below
    is measured against.
    """
    parent = _brick(db_session, "sbc-unstarted")

    child = TicketService(db_session).create_ticket(
        workspace_slug="loregarden",
        title="sbc-unstarted-child",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=parent.id,
    )

    assert child.parent_ticket_id == parent.id


def test_a_child_under_a_started_brick_is_refused_pointing_at_scope_control(
    db_session: Session,
):
    """AC4: "refused with a reason pointing at scope control".

    The reason matters as much as the refusal: an agent that finds extra work
    mid-run has somewhere to put it (§4.1), and a bare "refused" sends it to
    file the child again under a different parent.
    """
    parent = _start_stage(db_session, _brick(db_session, "sbc-started"), StageStatus.RUNNING)

    with pytest.raises(StartedBrickChildRefused, match="(?i)scope"):
        TicketService(db_session).create_ticket(
            workspace_slug="loregarden",
            title="sbc-started-child",
            work_item_type=WorkItemType.FEATURE,
            parent_ticket_id=parent.id,
        )

    db_session.rollback()
    assert db_session.exec(select(Ticket).where(Ticket.parent_ticket_id == parent.id)).all() == []


@pytest.mark.parametrize(
    "status",
    [
        StageStatus.RUNNING,
        StageStatus.DONE,
        StageStatus.BLOCKED,
        StageStatus.AWAITING,
        StageStatus.WONT_DO,
    ],
)
def test_any_stage_status_other_than_pending_counts_as_started(
    db_session: Session, status: StageStatus
):
    """Plan rev 2 / binding decision 8: "any started stage" = any stage-map
    status other than `pending`, a skipped stage included — which in this
    schema is `WONT_DO` (`StageStatus` has no `skipped` member; `skip_stage`
    prunes to WONT_DO).

    WONT_DO is the one a reasonable implementation gets wrong, because it reads
    like "nothing happened"; it is exactly the case where work has moved PAST
    the stage, so the brick's shape is already fixed. The matrix also kills
    `status is StageStatus.RUNNING` as the predicate, which would let a brick
    that is already `done` grow children.
    """
    parent = _start_stage(db_session, _brick(db_session, f"sbc-{status.value}"), status)

    with pytest.raises(StartedBrickChildRefused):
        TicketService(db_session).create_ticket(
            workspace_slug="loregarden",
            title=f"sbc-child-{status.value}",
            work_item_type=WorkItemType.FEATURE,
            parent_ticket_id=parent.id,
        )
    db_session.rollback()


def test_reparenting_an_existing_ticket_onto_a_started_brick_is_refused(db_session: Session):
    """AC4: "adding a child" is not only a create — a reparent adds one too, and
    `hierarchy_service.reparent_ticket` is a different writer from
    `create_ticket`.
    """
    parent = _start_stage(db_session, _brick(db_session, "sbc-reparent"), StageStatus.RUNNING)
    holder = _brick(db_session, "sbc-reparent-holder")
    loose = _feature_under(db_session, holder, "sbc-loose")

    with pytest.raises(StartedBrickChildRefused):
        reparent_ticket(db_session, loose, parent.id)
        db_session.flush()

    db_session.rollback()
    db_session.refresh(loose)
    assert loose.parent_ticket_id == holder.id


def test_moving_a_child_away_from_a_started_brick_is_allowed(db_session: Session):
    """The CLEAR direction, which every writer forgets because each thinks of
    itself as the setter (recorded learning: 12 setters, 22 clearers).

    A guard that refuses any write naming a started brick in `parent_ticket_id`
    history also refuses the move that takes a child OUT of one — so the
    scope-control repair this ticket points at could not be performed with the
    guard installed.
    """
    started = _start_stage(db_session, _brick(db_session, "sbc-away-parent"), StageStatus.PENDING)
    child = TicketService(db_session).create_ticket(
        workspace_slug="loregarden",
        title="sbc-away-child",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=started.id,
    )
    _start_stage(db_session, started, StageStatus.RUNNING)
    elsewhere = _brick(db_session, "sbc-away-new-home")

    reparent_ticket(db_session, child, elsewhere.id)
    db_session.commit()

    db_session.refresh(child)
    assert child.parent_ticket_id == elsewhere.id


def test_editing_a_child_that_already_sits_under_a_started_brick_is_allowed(
    db_session: Session,
):
    """The scoping trap `integration_subtree_guard` pays for in its own docstring:
    the listener is scoped to the `parent_ticket_id` attribute's history, so a
    pre-existing arrangement is not refused for an unrelated edit.

    Without this, every stage write on a started brick's child — a status, a
    title, a criterion — fails, and the orchestrator cannot run the subtree it
    is already running.
    """
    parent = _start_stage(db_session, _brick(db_session, "sbc-edit-parent"), StageStatus.PENDING)
    child = TicketService(db_session).create_ticket(
        workspace_slug="loregarden",
        title="sbc-edit-child",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=parent.id,
    )
    _start_stage(db_session, parent, StageStatus.RUNNING)

    child.title = "sbc-edit-child renamed"
    child.state = TicketState.IN_PROGRESS
    db_session.add(child)
    db_session.commit()

    db_session.refresh(child)
    assert child.title == "sbc-edit-child renamed"
    assert child.parent_ticket_id == parent.id


def test_re_assigning_the_same_parent_on_an_existing_child_is_allowed(db_session: Session):
    """SQLAlchemy reports a same-value assignment as `History(added=(),
    unchanged=[...], deleted=())`, so a guard that fires on "the attribute was
    touched" rather than on "the parent actually changed" refuses the many
    writers that re-assign the value they already hold.
    """
    parent = _start_stage(db_session, _brick(db_session, "sbc-same-parent"), StageStatus.PENDING)
    child = TicketService(db_session).create_ticket(
        workspace_slug="loregarden",
        title="sbc-same-child",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=parent.id,
    )
    _start_stage(db_session, parent, StageStatus.RUNNING)

    child.parent_ticket_id = parent.id
    db_session.add(child)
    db_session.commit()

    db_session.refresh(child)
    assert child.parent_ticket_id == parent.id


def test_a_brick_with_no_workflow_instance_is_not_started(db_session: Session):
    """A ticket nothing has ever run carries no stage map at all. Reading "no
    map" as "started" would refuse every child of every freshly filed parent —
    which is how a milestone gets scoped in the first place.
    """
    parent = TicketService(db_session).create_ticket(
        workspace_slug="loregarden", title="sbc-no-instance", work_item_type=WorkItemType.MILESTONE
    )

    child = TicketService(db_session).create_ticket(
        workspace_slug="loregarden",
        title="sbc-no-instance-child",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=parent.id,
    )

    assert child.parent_ticket_id == parent.id


# ---- the writers (AC4: "a test enumerates the writers that set a parent") ---


def _via_ticket_service_create(session: Session, parent: Ticket) -> None:
    TicketService(session).create_ticket(
        workspace_slug="loregarden",
        title="sbc-writer-create",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=parent.id,
    )


def _via_direct_orm_flush(session: Session, parent: Ticket) -> None:
    session.add(
        Ticket(
            external_id="sbc-writer-direct",
            workspace_id=_workspace(session).id,
            title="sbc-writer-direct",
            work_item_type=WorkItemType.FEATURE,
            parent_ticket_id=parent.id,
        )
    )
    session.flush()


def _via_hierarchy_reparent(session: Session, parent: Ticket) -> None:
    loose = _feature_under(
        session, _brick(session, "sbc-writer-reparent-home"), "sbc-writer-reparent"
    )
    reparent_ticket(session, loose, parent.id)
    session.flush()


def _via_ticket_manual_edit(session: Session, parent: Ticket) -> None:
    loose = _feature_under(session, _brick(session, "sbc-writer-manual-home"), "sbc-writer-manual")
    OrchestrationService(session).update_ticket_manual(
        loose, UpdateTicketRequest(parent_ticket_id=parent.id)
    )


def _via_operations_ticket_writes(session: Session, parent: Ticket) -> None:
    run_operation(
        session,
        OperationId.TICKET_CREATE,
        TicketCreateArgs(
            workspace_slug="loregarden",
            title="sbc-writer-operation",
            work_item_type=WorkItemType.FEATURE.value,
            parent=parent.external_id,
        ),
        caller=Caller(transport=Transport.MCP),
    )


#: The parent-setting writers reachable with arguments, each exercised against a
#: started brick. The remaining 22 files in `PARENT_WRITERS` derive their parent
#: from a ticket they were handed; they reach the same `before_flush` listener,
#: which `_via_direct_orm_flush` exercises directly.
STARTED_BRICK_WRITERS: dict[str, Callable[[Session, Ticket], None]] = {
    "direct ORM flush": _via_direct_orm_flush,
    "services/ticket_service.py": _via_ticket_service_create,
    "services/hierarchy_service.py": _via_hierarchy_reparent,
    "services/ticket_manual_edit.py": _via_ticket_manual_edit,
    "services/operations/ticket_writes.py": _via_operations_ticket_writes,
}


@pytest.mark.parametrize(
    ("label", "attempt"), sorted(STARTED_BRICK_WRITERS.items()), ids=sorted(STARTED_BRICK_WRITERS)
)
def test_every_reachable_parent_writer_is_refused_by_the_started_brick_guard(
    db_session: Session, label: str, attempt: Callable[[Session, Ticket], None]
):
    """AC4: each writer, not one of them. A guard enforced in `create_ticket`
    alone passes the first row here and lets the other four through.
    """
    parent = _start_stage(
        db_session, _brick(db_session, f"sbc-writer-{abs(hash(label))}"), StageStatus.RUNNING
    )

    with pytest.raises(ValueError):
        attempt(db_session, parent)

    db_session.rollback()
    assert db_session.exec(select(Ticket).where(Ticket.parent_ticket_id == parent.id)).all() == []


def test_the_parent_writer_census_still_covers_every_assignment_in_the_package():
    """AC4: "a test enumerates the writers that set a parent".

    The enumeration is `PARENT_WRITERS` + `WAIVED_FILES`, shared with the
    integration-subtree guard rather than copied: both guards sit on the same
    attribute, and two lists would drift. A new file that assigns
    `parent_ticket_id` fails here as well as there, which is the point — the
    listener covers it automatically, and this is what says so out loud.
    """
    matched = {
        path.relative_to(_SOURCE_ROOT).as_posix()
        for path in sorted(_SOURCE_ROOT.rglob("*.py"))
        if _ASSIGNMENT_RE.search(path.read_text(encoding="utf-8"))
    }

    unlisted = sorted(matched - set(PARENT_WRITERS) - set(WAIVED_FILES))

    assert not unlisted, (
        "These files assign parent_ticket_id and are covered by neither guard's census: "
        f"{unlisted}. The started-brick guard is a before_flush listener, so they are "
        "already guarded — add them to PARENT_WRITERS (or WAIVED_FILES, with a reason)."
    )


def test_the_guard_is_armed_on_every_session(db_session: Session):
    """A listener nothing imports guards nothing. `db/session.py` must import the
    module, and the listener must actually be registered on the ORM Session —
    the import alone passed while the decorator was commented out.
    """
    session_source = (_SOURCE_ROOT / "db" / "session.py").read_text(encoding="utf-8")

    assert "started_brick_children_guard" in session_source
    assert event.contains(OrmSession, "before_flush", guard_started_brick_children)


def test_the_guard_module_carries_a_ceiling_marker():
    """Like `integration_subtree_guard`: raw SQL and bulk `update()` writes
    bypass ORM events, so the guard states the quantity at which it stops
    holding rather than claiming to be total.
    """
    source = (_SOURCE_ROOT / "db" / "started_brick_children_guard.py").read_text(encoding="utf-8")

    assert "# ceiling:" in source
    assert "upgrade:" in source


def test_module_is_marked_for_registry_checks(request: pytest.FixtureRequest):
    """AC4: this census belongs in pre-commit's registry checks, like the
    integration-subtree one — a new parent writer should fail at the commit
    that adds it, not two stages later.

    Opted in with the guard; see the `pytestmark` at the top of this module.
    """
    assert request.node.get_closest_marker("registry") is not None, (
        "Opt this module into the `registry` pytest marker (a module-level "
        "`pytestmark`) once db/started_brick_children_guard.py exists, and "
        "delete the note at the top explaining why it was deferred."
    )


# ---- the enterers of the admission (AC4, second census) ---------------------

#: Every module under `loregarden/` that enters `scope_control_refinement()`.
#: In the shape of `PARENT_WRITERS` above and for the same reason: the admission
#: turns the guard off for the whole flush, so a new entrant is a new hole, and
#: it must fail at the commit that adds it rather than at a later review.
SCOPE_CONTROL_ENTERERS: dict[str, str] = {
    "services/criterion_split_creator.py": (
        "the gatekeeper's criterion split: it files the criteria it peeled off as "
        "children of the ticket whose stages already ran"
    ),
    "services/oversized_ticket_split.py": (
        "the oversized-ticket split, asked at every stage boundary, which gives a "
        "running brick the parts it was too big to be"
    ),
}

_ENTERS_RE = re.compile(r"\bscope_control_refinement\s*\(")


def test_the_scope_control_enterer_census_covers_every_module():
    """AC4: "a second census ... enumerates every module under loregarden/ that
    enters scope_control_refinement(), in the shape of the parent-writer census
    beside it, so a new entrant fails at the commit that adds it."

    The guard module itself is excluded: it DEFINES the context manager rather
    than entering it.
    """
    guard = Path("db/started_brick_children_guard.py")
    entering = {
        path.relative_to(_SOURCE_ROOT).as_posix()
        for path in sorted(_SOURCE_ROOT.rglob("*.py"))
        if _ENTERS_RE.search(path.read_text(encoding="utf-8"))
        and path.relative_to(_SOURCE_ROOT) != guard
    }

    assert entering == set(SCOPE_CONTROL_ENTERERS), (
        "The scope-control admission turns the started-brick guard off for the "
        "whole flush. These modules enter it and are not in the census: "
        f"{sorted(entering - set(SCOPE_CONTROL_ENTERERS))}; these are listed and no "
        f"longer enter it: {sorted(set(SCOPE_CONTROL_ENTERERS) - entering)}."
    )


@pytest.mark.parametrize("enterer", sorted(SCOPE_CONTROL_ENTERERS))
def test_no_unrelated_ticket_is_parented_onto_a_started_brick_inside_the_admission(
    db_session: Session, enterer: str
):
    """AC4: "the admission is either narrowed to the writes its caller names or
    the census asserts, per enterer, that no ticket other than its own children
    can be parented onto a started brick inside its context."

    `_IN_SCOPE_CONTROL` is a plain boolean, so inside the context the guard
    returns before judging anything: every ticket in the flush is admitted, not
    only the children the split is creating. A split that touches an unrelated
    ticket's parent — or any writer that runs inside the same flush — reparents
    it onto a started brick with no refusal, which is the rule this guard
    exists to hold.
    """
    assert enterer in SCOPE_CONTROL_ENTERERS

    started = _start_stage(
        db_session, _brick(db_session, f"sbc-admit-{enterer.count('/')}"), StageStatus.RUNNING
    )
    unrelated = _feature_under(
        db_session, _brick(db_session, "sbc-admit-home"), f"sbc-admit-loose-{enterer[-12:]}"
    )

    with scope_control_refinement(), pytest.raises(StartedBrickChildRefused):
        unrelated.parent_ticket_id = started.id
        db_session.add(unrelated)
        db_session.flush()
