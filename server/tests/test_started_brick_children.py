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

import ast
import asyncio
import importlib.util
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
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.workflow_state import set_stage_status
from loregarden.testing.factories import DEFAULT_CRITERIA
from sqlalchemy import event
from sqlalchemy.orm import Session as OrmSession
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT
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
        acceptance_criteria=DEFAULT_CRITERIA,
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
        acceptance_criteria=DEFAULT_CRITERIA,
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
            acceptance_criteria=DEFAULT_CRITERIA,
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
            acceptance_criteria=DEFAULT_CRITERIA,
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
        acceptance_criteria=DEFAULT_CRITERIA,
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
        acceptance_criteria=DEFAULT_CRITERIA,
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
        acceptance_criteria=DEFAULT_CRITERIA,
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
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=parent.id,
    )

    assert child.parent_ticket_id == parent.id


# ---- the writers (AC4: "a test enumerates the writers that set a parent") ---


def _via_ticket_service_create(session: Session, parent: Ticket) -> None:
    TicketService(session).create_ticket(
        workspace_slug="loregarden",
        title="sbc-writer-create",
        work_item_type=WorkItemType.FEATURE,
        acceptance_criteria=DEFAULT_CRITERIA,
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
    "services/tickets/ticket_service.py": _via_ticket_service_create,
    "services/hierarchy_service.py": _via_hierarchy_reparent,
    "services/tickets/ticket_manual_edit.py": _via_ticket_manual_edit,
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
#: In the shape of `PARENT_WRITERS` above and for the same reason: each entrant
#: is a new place the guard is relaxed FOR THE PARENT THAT ENTRANT NAMES, so the
#: list of entrants must fail at the commit that adds one rather than at a later
#: review. (The admission is `ContextVar[frozenset[str]]`, not a flag: see
#: `test_inside_an_admission_a_different_started_brick_is_still_refused`.)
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

#: A call that opens the admission with NO parent named, in every shape an
#: enterer would really write one: empty parens, an explicit `None`, the keyword
#: form, and any of those broken across lines. The whole value of the narrowing
#: is lost at such a call site, so no enterer may contain one. `\s` spans
#: newlines, which is why the helper below runs this over whole source rather
#: than line by line — `scope_control_refinement(\n)` is reachable by no
#: per-line scan at any regex.
_BARE_ADMISSION_RE = re.compile(
    r"\bscope_control_refinement\s*\(\s*(?:None|parent_id\s*=\s*None)?\s*,?\s*\)"
)


def _bare_admission_lines(source: str) -> list[int]:
    """Line numbers in `source` where the admission is opened naming no parent.

    One code path for the census over the real enterers and for the synthetic
    call shapes `test_the_bare_admission_matcher_and_the_guard_docstring_agree`
    puts through it. A matcher checked only against strings written beside it
    can be widened in its own test and left unwidened for the census.
    """
    return [
        source.count("\n", 0, match.start()) + 1 for match in _BARE_ADMISSION_RE.finditer(source)
    ]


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
        "Each module entering the scope-control admission relaxes the "
        "started-brick guard for the parent it names, so every entrant is "
        "enumerated here. These enter it and are not in the census: "
        f"{sorted(entering - set(SCOPE_CONTROL_ENTERERS))}; these are listed and no "
        f"longer enter it: {sorted(set(SCOPE_CONTROL_ENTERERS) - entering)}."
    )


@pytest.mark.parametrize("enterer", sorted(SCOPE_CONTROL_ENTERERS))
def test_no_enterer_opens_an_admission_naming_no_parent(enterer: str):
    """AC4, the narrowing half: the admission is only as narrow as its callers
    make it, and `scope_control_refinement()` with no argument asks for nothing
    while reading, to a later maintainer, like "scope control is happening".

    A third enterer that writes a bare context fails here at the commit that
    adds it, naming the module and the line.
    """
    bare = _bare_admission_lines((_SOURCE_ROOT / enterer).read_text(encoding="utf-8"))

    assert not bare, (
        f"{enterer} opens scope_control_refinement() with no parent at "
        f"line(s) {bare}. Scope control is in force inside that context all the "
        "same: a parentless admission admits no parent, so this module's own "
        "write onto the started brick is the one that gets refused. Name the "
        "brick the write touches — the criterion split has `parent_id`, the "
        "oversized split has `ticket.id`."
    )


def test_the_bare_admission_detector_tells_the_two_call_shapes_apart():
    """The test above is only worth its green if its matcher can go red.

    A matcher that merely looks for `scope_control_refinement(` matches the
    guard module's own `def` line and every prose mention; one that looks for
    the literal `()` must still survive whitespace. Both halves are asserted
    here so the census above cannot pass by matching nothing.
    """
    assert _BARE_ADMISSION_RE.search("    with scope_control_refinement():")
    assert _BARE_ADMISSION_RE.search("    with scope_control_refinement( ):")

    assert not _BARE_ADMISSION_RE.search("    with scope_control_refinement(ticket.id):")
    assert not _BARE_ADMISSION_RE.search("    with scope_control_refinement(parent_id):")
    assert not _BARE_ADMISSION_RE.search(
        "def scope_control_refinement(parent_id: str | None = None):"
    )


# ---- what the admission actually admits (AC4, the narrowed branch) ----------


def _admitted_child(session: Session, parent: Ticket, title: str) -> Ticket:
    """Create a FEATURE directly under ``parent`` through the real writer."""
    return TicketService(session).create_ticket(
        workspace_slug="loregarden",
        title=title,
        work_item_type=WorkItemType.FEATURE,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=parent.id,
    )


def test_inside_an_admission_the_named_brick_gains_its_child(db_session: Session):
    """§4.1: scope control IS the sanctioned path, so the enterers' own write
    must succeed. Without this, the narrowing could be "admit nothing" and
    every other test in this section would still pass.
    """
    started = _start_stage(db_session, _brick(db_session, "sbc-adm-own"), StageStatus.RUNNING)

    with scope_control_refinement(started.id):
        child = _admitted_child(db_session, started, "sbc-adm-own-child")

    assert child.parent_ticket_id == started.id


def test_inside_an_admission_a_different_started_brick_is_still_refused(db_session: Session):
    """AC4: the admission is "narrowed to the writes its caller names".

    A flush carries more than its caller's own writes. This is the assertion the
    narrowing exists for, and the one that kills the boolean the admission used
    to be: with a flag, or with any check of the shape "an admission is open",
    brick B would be admitted here because brick A's caller opened a context.
    """
    brick_a = _start_stage(db_session, _brick(db_session, "sbc-adm-a"), StageStatus.RUNNING)
    brick_b = _start_stage(db_session, _brick(db_session, "sbc-adm-b"), StageStatus.RUNNING)
    loose = _feature_under(db_session, _brick(db_session, "sbc-adm-home"), "sbc-adm-loose")

    with scope_control_refinement(brick_a.id), pytest.raises(StartedBrickChildRefused):
        loose.parent_ticket_id = brick_b.id
        db_session.add(loose)
        db_session.flush()

    db_session.rollback()
    assert db_session.exec(select(Ticket).where(Ticket.parent_ticket_id == brick_b.id)).all() == []


def test_an_admission_naming_no_parent_admits_nothing(db_session: Session):
    """ "Naming no parent admits no parent, because an admission that names
    nothing has asked for nothing."

    The default argument is the hole a later caller reaches for when it does not
    know its parent; it must buy that caller nothing at all.
    """
    started = _start_stage(db_session, _brick(db_session, "sbc-adm-bare"), StageStatus.RUNNING)

    with scope_control_refinement(), pytest.raises(StartedBrickChildRefused):
        _admitted_child(db_session, started, "sbc-adm-bare-child")

    db_session.rollback()
    assert db_session.exec(select(Ticket).where(Ticket.parent_ticket_id == started.id)).all() == []


def test_the_admission_does_not_outlive_its_context(db_session: Session):
    """ "It is a context manager rather than a flag, so the admission lasts
    exactly one call and nothing can leave it on."

    Kills the mutant that sets the ContextVar and never resets the token: the
    first scope-control split of a process would otherwise leave its brick
    permanently open to children for every later request on that task.
    """
    started = _start_stage(db_session, _brick(db_session, "sbc-adm-after"), StageStatus.RUNNING)

    with scope_control_refinement(started.id):
        _admitted_child(db_session, started, "sbc-adm-after-inside")
    db_session.commit()

    with pytest.raises(StartedBrickChildRefused):
        _admitted_child(db_session, started, "sbc-adm-after-outside")

    db_session.rollback()


def test_the_admission_is_released_when_the_body_raises(db_session: Session):
    """The same reset, on the path a `finally` is needed for.

    A split that fails half way through (a hierarchy refusal, a dependency
    error) must not leave its brick admitted; this is the mutant where the
    `reset` is written after the `yield` with no `try`.
    """
    started = _start_stage(db_session, _brick(db_session, "sbc-adm-raise"), StageStatus.RUNNING)

    with pytest.raises(RuntimeError, match="split failed"), scope_control_refinement(started.id):
        raise RuntimeError("split failed")

    with pytest.raises(StartedBrickChildRefused):
        _admitted_child(db_session, started, "sbc-adm-raise-child")

    db_session.rollback()


def test_nested_admissions_union_and_unwind_one_at_a_time(db_session: Session):
    """ "Nesting composes: the admitted set is the union of the parents named by
    the contexts currently open."

    The oversized split calls `finalize_hierarchy`, which may itself enter the
    admission, so this is a live shape and not a hypothetical. It kills two
    mutants at once: a `set()` that REPLACES on entry (the outer brick would be
    refused inside the inner context) and a reset that clears the whole set on
    the inner exit (the outer brick would be refused after it).
    """
    outer = _start_stage(db_session, _brick(db_session, "sbc-nest-outer"), StageStatus.RUNNING)
    inner = _start_stage(db_session, _brick(db_session, "sbc-nest-inner"), StageStatus.RUNNING)

    with scope_control_refinement(outer.id):
        with scope_control_refinement(inner.id):
            assert _admitted_child(db_session, inner, "sbc-nest-inner-child")
            assert _admitted_child(db_session, outer, "sbc-nest-outer-child-1")
        db_session.commit()

        with pytest.raises(StartedBrickChildRefused):
            _admitted_child(db_session, inner, "sbc-nest-inner-after")
        db_session.rollback()

        assert _admitted_child(db_session, outer, "sbc-nest-outer-child-2")
        db_session.commit()


def test_an_admission_does_not_leak_into_a_concurrent_task(db_session: Session):
    """ "A ContextVar, so it is per task and cannot leak across a concurrent
    request."

    That sentence is the reason the admission is not a module-level global, and
    nothing else in this file can tell the two apart: a plain global passes
    every test above. Two tasks run from the same root context; the second
    attempts its write while the first is inside its admission.
    """
    started = _start_stage(db_session, _brick(db_session, "sbc-adm-task"), StageStatus.RUNNING)

    async def exercise() -> None:
        inside = asyncio.Event()
        may_leave = asyncio.Event()

        async def enterer() -> None:
            with scope_control_refinement(started.id):
                inside.set()
                await may_leave.wait()

        async def bystander() -> None:
            await inside.wait()
            try:
                with pytest.raises(StartedBrickChildRefused):
                    _admitted_child(db_session, started, "sbc-adm-task-child")
            finally:
                may_leave.set()

        await asyncio.gather(enterer(), bystander())

    asyncio.run(exercise())

    db_session.rollback()
    assert db_session.exec(select(Ticket).where(Ticket.parent_ticket_id == started.id)).all() == []


def test_the_admission_is_keyed_on_the_parent_and_not_on_the_caller_s_own_children(
    db_session: Session,
):
    """The ceiling of the narrowing, asserted so no docstring can overstate it.

    AC4 offers two shapes and the shipped one is the left: the admission names a
    PARENT. Inside `scope_control_refinement(A.id)` a ticket the caller never
    created can therefore be moved under A, and that is by design — the
    enterers do not know their children's ids before creating them. This test
    exists to fail if someone re-keys the admission to child ids without
    re-reading AC4, and to stop any prose claiming "only its own children".
    """
    started = _start_stage(db_session, _brick(db_session, "sbc-adm-key"), StageStatus.RUNNING)
    loose = _feature_under(db_session, _brick(db_session, "sbc-adm-key-home"), "sbc-adm-key-loose")

    with scope_control_refinement(started.id):
        reparent_ticket(db_session, loose, started.id)
        db_session.commit()

    db_session.refresh(loose)
    assert loose.parent_ticket_id == started.id


# ---- the documentation claims only what the tests above verify (AC4) -------

#: The name the admission carried while it was a boolean, built by concatenation
#: so that this assertion does not match its own source text.
_RETIRED_FLAG_NAME = "_IN_SCOPE" + "_CONTROL"

#: Claims that were true of that boolean and are false of the ContextVar. Split
#: for the same reason — this module's own source is swept below, so an entry
#: written whole would flag the line that forbids it.
# ceiling: 3 enumerated wordings — this catches the three the boolean era actually produced and nothing detects a fourth, so it stops holding at the first wording nobody listed -- upgrade: grade every sentence that cites the admission against what the four admission tests assert, the way test_both_guard_docstrings_name_the_tests_that_verify_the_admission already grades citations
_RETIRED_CLAIMS = (
    "turns the guard off " + "for the whole flush",
    "turns the started-brick " + "guard off for the whole flush",
    "the guard is relaxed for every par" + "ent in that flush",
)

#: The tests the two docstrings in the guard module must name, because they are
#: what verifies the sentence those docstrings make about the admission.
_DOCUMENTED_TESTS = (
    "test_no_enterer_opens_an_admission_naming_no_parent",
    "test_inside_an_admission_the_named_brick_gains_its_child",
    "test_inside_an_admission_a_different_started_brick_is_still_refused",
    "test_an_admission_naming_no_parent_admits_nothing",
    "test_the_admission_does_not_outlive_its_context",
)

#: A cited test name. The negative lookahead keeps the module's own path,
#: `tests/test_started_brick_children.py`, from reading as a cited function.
_TEST_NAME_RE = re.compile(r"\btest_[a-z0-9_]+\b(?!\.py)")

#: Only a `def` line defines a test; a name quoted in a docstring or in the
#: xfail reason above must not satisfy the citation check below.
_TEST_DEF_RE = re.compile(r"^def (test_[a-z0-9_]+)", re.MULTILINE)


def _documented_sources() -> dict[str, str]:
    return {
        "loregarden/db/started_brick_children_guard.py": (
            _SOURCE_ROOT / "db" / "started_brick_children_guard.py"
        ).read_text(encoding="utf-8"),
        "tests/test_started_brick_children.py": Path(__file__).read_text(encoding="utf-8"),
    }


def _retired_claim_offenders(source: str) -> list[int]:
    """Line numbers in `source` carrying a claim the ContextVar retired.

    Shared by the sweep over the real documentation and by
    `test_the_removed_relaxation_clause_cannot_return_in_these_words`, which
    puts a synthetic line through it: a phrase added to the list with a typo,
    or a check narrowed until it matches nothing, is green in the sweep and
    red there.
    """
    return [
        line_no
        for line_no, line in enumerate(source.splitlines(), start=1)
        if _RETIRED_FLAG_NAME in line or any(claim in line for claim in _RETIRED_CLAIMS)
    ]


def test_no_documentation_still_describes_the_admission_as_a_boolean():
    """AC4: the guard's documentation must "claim nothing it cannot verify".

    The admission was a boolean once, and prose outlives code: a reader told the
    context "turns the guard off" is told the opposite of what
    `test_inside_an_admission_a_different_started_brick_is_still_refused`
    proves, and goes looking for a hole that is not there — or trusts one that
    is. Asserting on prose is normally a smell; here the prose IS the criterion.
    """
    offenders = {
        label: _retired_claim_offenders(source) for label, source in _documented_sources().items()
    }
    offenders = {label: lines for label, lines in offenders.items() if lines}

    assert not offenders, (
        "These lines describe the admission as the flag it no longer is "
        f"({_RETIRED_FLAG_NAME} was removed; it is a ContextVar of admitted "
        f"parent ids): {offenders}."
    )


def test_both_guard_docstrings_name_the_tests_that_verify_the_admission():
    """AC4: both docstrings "name that test by path and claim nothing it cannot
    verify".

    Naming a test that asserts something else is the same defect as naming no
    test: the docstring's claim about per-caller narrowing is only as good as
    the test it points at, and the previous version pointed at one that opened a
    context naming no parent.
    """
    source = _documented_sources()["loregarden/db/started_brick_children_guard.py"]

    assert "tests/test_started_brick_children.py" in source

    missing = [name for name in _DOCUMENTED_TESTS if name not in source]
    assert not missing, (
        "The guard module's docstrings must name the tests that verify what "
        f"they claim about the admission; these are not named: {missing}."
    )


def test_every_test_the_guard_module_names_exists_in_this_file():
    """A named test that has been renamed or deleted is a citation to nothing,
    and nothing else here would notice: the two tests above only check that
    certain names are present.
    """
    source = _documented_sources()["loregarden/db/started_brick_children_guard.py"]
    defined = set(_TEST_DEF_RE.findall(Path(__file__).read_text(encoding="utf-8")))

    cited = set(_TEST_NAME_RE.findall(source))
    assert cited, "The guard module cites no test at all."

    missing = sorted(cited - defined)
    assert not missing, (
        "The guard module's docstrings cite tests that do not exist in "
        f"tests/test_started_brick_children.py: {missing}."
    )


# ---- the scaffolding says only what it checks (AC8, AC9, AC10) -------------
#
# Three tests in this section grade prose and one grades a comment marker, and
# all four exist for the same reason: 83 green tests caught none of the three
# defects they cover, because a false assertion message never renders while its
# test passes, and a matcher narrower than the sentence advertising it is only
# visible to a reader who opens both.


def _assert_message_source(function_name: str) -> str:
    """The source text of the single `assert` message in `function_name`.

    Read out of this module's own AST rather than by running the assertion:
    the message is the thing under test and it is only rendered on failure, so
    nothing else in the suite ever reads it.
    """
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    found = [
        node
        for node in ast.walk(tree)
        if getattr(node, "name", None) == function_name and hasattr(node, "body")
    ]
    assert len(found) == 1, (
        f"{function_name} is named by AC8 and must exist exactly once in this "
        f"module; found {len(found)} definitions."
    )

    messages = [node.msg for node in ast.walk(found[0]) if type(node) is ast.Assert and node.msg]
    assert len(messages) == 1, (
        f"{function_name} must carry exactly one assertion message for AC8 to "
        f"be checkable; found {len(messages)}."
    )

    source = ast.get_source_segment(Path(__file__).read_text(encoding="utf-8"), messages[0])
    assert source, f"The assertion message in {function_name} could not be read back."
    return source


#: Words that say the guard STOPS APPLYING. Each is the boolean-era reading the
#: ContextVar retired, and `test_inside_an_admission_a_different_started_brick_
#: is_still_refused` proves the opposite of every one of them.
_RELAXATION_WORDS = (
    "relax",
    "widen",
    "guard off",
    "turns the guard",
    "turned off",
    "opened for",
    "every parent",
    "whole flush",
    "that flush",
    "for the flush",
)

#: What the message must say instead. Citing
#: `test_an_admission_naming_no_parent_admits_nothing` by name is not enough:
#: a reader who hits this failure is reading the message, not the suite.
_BARE_ADMISSION_COSTS = (
    "admits no parent",
    "admits no parents",
    "no parent is admitted",
)


def test_the_bare_admission_refusal_message_says_what_a_bare_admission_costs():
    """AC8: the message in `test_no_enterer_opens_an_admission_naming_no_parent`
    must state that a parentless `scope_control_refinement()` admits no parent,
    so the enterer's own write is refused — and must claim nowhere that the
    guard is relaxed, turned off, widened or opened, for any parent or for the
    flush.

    `started_brick_children_guard.py` sets
    `admitted if parent_id is None else admitted | {parent_id}`, so a bare
    admission adds nothing, and the test 69 lines below this message asserts
    exactly that. The message is the only place in the file that says otherwise.
    """
    message = _assert_message_source("test_no_enterer_opens_an_admission_naming_no_parent").lower()

    offending = [word for word in _RELAXATION_WORDS if word in message]
    assert not offending, (
        "The bare-admission refusal message claims the guard stops applying "
        f"({offending}); a bare admission adds no parent to the admitted set, "
        "so what it costs the enterer is its own write."
    )

    assert any(phrase in message for phrase in _BARE_ADMISSION_COSTS), (
        "The message must say what a bare admission costs, in words a reader "
        f"meeting the failure can act on — one of {list(_BARE_ADMISSION_COSTS)} "
        f"— rather than only naming the parent to pass. Message: {message}"
    )

    assert "refus" in message, (
        "The message must say the enterer's own write is refused: that is the "
        "consequence a bare admission buys, and the reason to pass the parent."
    )


#: The clause AC8 removes, split mid-phrase so that this module's own source
#: does not carry it — `test_no_documentation_still_describes_the_admission_as_
#: a_boolean` sweeps this file too, and a test that trips its own sweep cannot
#: be committed. Split anything added to `_RETIRED_CLAIMS` the same way.
_REMOVED_RELAXATION_CLAUSE = "the guard is relaxed for every par" + "ent in that flush"


def test_the_removed_relaxation_clause_cannot_return_in_these_words():
    """AC8, second half: the boolean-era sweep must cover the negation of the
    clause AC8 removes, so it cannot come back in these words.

    Asserted against the detector rather than against the list, because the
    two ways to get this wrong — a phrase added with a typo, and a check
    narrowed under AC10 until it enumerates nothing — both leave the real
    sweep green while matching nothing.
    """
    assert _retired_claim_offenders(f"    # {_REMOVED_RELAXATION_CLAUSE}\n") == [1], (
        "A line carrying the clause AC8 removes is not caught by the "
        "boolean-era claim sweep, so nothing stops it being written again."
    )

    assert _retired_claim_offenders(
        f"one\nsome prose, or {_REMOVED_RELAXATION_CLAUSE}, in a docstring\n"
    ) == [2], "The clause is caught only when it is the whole line."

    assert (
        _retired_claim_offenders("    # the guard is relaxed FOR THE PARENT THAT ENTRANT NAMES\n")
        == []
    ), (
        "The true sentence about the narrowing must not be caught: a sweep "
        "that also refuses the correct wording leaves no way to say it."
    )


#: Parentless call shapes, written as a third enterer would really write them.
#: A docstring sentence claiming every enterer NAMES A PARENT claims to catch
#: all five; one narrowed to the literal empty-parens shape claims the first two.
_PARENTLESS_SHAPES = {
    "empty parens": "    with scope_control_refinement():\n",
    "empty parens, spaced": "    with scope_control_refinement( ):\n",
    "an explicit None": "    with scope_control_refinement(None):\n",
    "the keyword form": "    with scope_control_refinement(parent_id=None):\n",
    "broken across lines": "    with scope_control_refinement(\n    ):\n",
}

#: Call shapes that DO name a parent. None may be flagged: a detector widened
#: until it matches every call site reports the census complete by refusing
#: everything, which reads identically to a census that passes.
_PARENT_NAMING_SHAPES = {
    "an attribute": "    with scope_control_refinement(ticket.id):\n",
    "a local name": "    with scope_control_refinement(parent_id):\n",
    "the keyword form": "    with scope_control_refinement(parent_id=ticket.id):\n",
    "broken across lines": "    with scope_control_refinement(\n        ticket.id,\n    ):\n",
    "the definition itself": "def scope_control_refinement(parent_id: str | None = None):\n",
}

#: A sentence making the GENERAL claim: every enterer names a parent, whatever
#: shape the parentless call would have taken.
_GENERAL_CLAIM_PHRASES = (
    "names a parent",
    "name a parent",
    "naming a parent",
    "names the parent",
    "with a parent",
)

#: A sentence narrowed to the shape the matcher literally checks.
_LITERAL_CLAIM_PHRASES = (
    "scope_control_refinement()",
    "empty",
    "no argument",
    "literal",
)


def _guard_sentences_citing_the_enterer_test() -> list[str]:
    """Every sentence in the guard module that cites the per-enterer test.

    Both the module docstring and `scope_control_refinement()`'s own docstring
    advertise that test, so grading one of them leaves the other free to
    overclaim.
    """
    source = _documented_sources()["loregarden/db/started_brick_children_guard.py"]
    flattened = " ".join(source.split())
    sentences = re.split(r"(?<=[.;:])\s+", flattened)
    return [
        sentence
        for sentence in sentences
        if "test_no_enterer_opens_an_admission_naming_no_parent" in sentence
    ]


def test_the_bare_admission_matcher_and_the_guard_docstring_agree():
    """AC9: the matcher and the sentence advertising it must claim the same
    shape — either the matcher catches every parentless call, or the docstring
    says it catches only the literal empty-parens one.

    At HEAD the docstring says the test "asserts per enterer that every module
    in that census names a parent when it opens the admission" while
    `_BARE_ADMISSION_RE` is `\\bscope_control_refinement\\s*\\(\\s*\\)`, so a
    third enterer writing `scope_control_refinement(None)` passes a census that
    says it cannot.
    """
    citing = _guard_sentences_citing_the_enterer_test()
    assert citing, (
        "No sentence in started_brick_children_guard.py cites "
        "test_no_enterer_opens_an_admission_naming_no_parent, so nothing states "
        "what the matcher is claimed to catch and AC9 has no second side."
    )

    general = [
        sentence
        for sentence in citing
        if any(phrase in sentence.lower() for phrase in _GENERAL_CLAIM_PHRASES)
    ]

    for label, shape in _PARENT_NAMING_SHAPES.items():
        assert _bare_admission_lines(shape) == [], (
            f"A call naming a parent ({label}) is reported as bare, so the "
            "census refuses correct enterers and proves nothing about the rest."
        )

    if general:
        missed = [
            label for label, shape in _PARENTLESS_SHAPES.items() if not _bare_admission_lines(shape)
        ]
        assert not missed, (
            "The guard docstring claims every enterer names a parent when it "
            f"opens the admission, but these parentless shapes pass: {missed}. "
            "Either match them, or narrow the sentence to the literal "
            f"empty-parens shape. Sentence(s): {general}"
        )
        return

    vague = [
        sentence
        for sentence in citing
        if not any(phrase in sentence.lower() for phrase in _LITERAL_CLAIM_PHRASES)
    ]
    assert not vague, (
        "The docstring no longer makes the general claim, so it must name the "
        "literal shape the matcher checks rather than leaving it unsaid; these "
        f"sentences name neither: {vague}"
    )

    literal_only = ("empty parens", "empty parens, spaced")
    missed = [
        label for label in literal_only if not _bare_admission_lines(_PARENTLESS_SHAPES[label])
    ]
    assert not missed, (
        f"The docstring claims the literal empty-parens shape and these pass: {missed}."
    )


def _ceiling_gate():
    """`.lefthook/scripts/py_ceiling_marker_check.py`, imported by path.

    AC10's ceiling branch is satisfied by THAT gate, not by a second reading of
    the marker shape written here: two graders of one marker drift, and the one
    that blocks the commit is the gate.
    """
    path = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "py_ceiling_marker_check.py"
    assert path.is_file(), f"The ceiling-marker gate AC10 names is not at {path}."
    spec = importlib.util.spec_from_file_location("py_ceiling_marker_check", path)
    assert spec and spec.loader, f"{path} could not be loaded as a module."
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _comment_block_above(lines: list[str], lineno: int) -> list[str]:
    """The contiguous run of comment lines directly above `lineno` (1-indexed)."""
    block: list[str] = []
    number = lineno - 1
    while number >= 1 and lines[number - 1].lstrip().startswith("#"):
        block.append(lines[number - 1].strip())
        number -= 1
    return list(reversed(block))


def test_the_retired_claim_list_states_its_own_ceiling():
    """AC10: `_RETIRED_CLAIMS` either stops being an enumeration of exact
    phrases, or carries a ceiling marker, so no reader mistakes
    `test_no_documentation_still_describes_the_admission_as_a_boolean` for a
    general guarantee that the boolean-era claim is gone.

    Two phrases is not a class. The marker is the honest version of the claim:
    it names the quantity at which a phrase blacklist stops holding and the way
    off it, which is a thing a later reader can close against a measurement.
    """
    source = Path(__file__).read_text(encoding="utf-8")
    lines = source.splitlines()
    assignments = [
        number for number, line in enumerate(lines, start=1) if line.startswith("_RETIRED_CLAIMS")
    ]

    if "_RETIRED_CLAIMS" not in globals():
        assert not assignments, (
            "_RETIRED_CLAIMS is assigned at "
            f"{assignments} but is not bound at module scope; AC10's first "
            "branch means the fixed phrase list is gone, not hidden."
        )
        # Renaming the tuple is not taking the first branch. A check that is
        # "not an enumeration of exact phrases" catches a claim worded a way
        # nobody listed; a renamed list of two phrases still misses this one.
        near_variant = "# the admission turns the started-brick guard off for the whole "
        assert _retired_claim_offenders(f"{near_variant}transaction\n") == [1], (
            "The fixed phrase list is gone by name, but the check still misses "
            "a boolean-era claim worded a way nobody enumerated — so it is the "
            "same enumeration under another name, and AC10's first branch is "
            "not taken. Either catch the class, or keep the list and mark its "
            "ceiling."
        )
        return

    assert len(assignments) == 1, (
        "_RETIRED_CLAIMS is still a fixed phrase list, so AC10 requires a "
        "ceiling marker directly above its single assignment; found "
        f"{len(assignments)} assignments at {assignments}."
    )

    gate = _ceiling_gate()
    block = _comment_block_above(lines, assignments[0])
    markers = [body for body in (gate.marker_body(line) for line in block) if body is not None]

    assert len(markers) == 1, (
        "_RETIRED_CLAIMS is a two-entry list of exact phrases and reads as a "
        "guarantee about the whole class of boolean-era claims. Put one "
        f"'# {gate.MARKER} <quantity at which a phrase blacklist stops holding> "
        f"— {gate.UPGRADE} <the path>' marker in the comment block directly "
        f"above it, or stop enumerating phrases. Markers found: {len(markers)}."
    )

    why = gate._problem_with(markers[0])
    assert why is None, f"The ceiling marker above _RETIRED_CLAIMS is refused by the gate: {why}"

    assert not gate.violations_in(Path(__file__).resolve(), repo=None), (
        "The ceiling-marker gate reports violations in this file: "
        f"{gate.violations_in(Path(__file__).resolve(), repo=None)}"
    )
