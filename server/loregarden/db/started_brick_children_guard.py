"""A running brick gains no children; work found mid-run goes to scope control.

"Refining applies only to unstarted bricks" (design 2.1 §2.1). Once a stage has
started, adding a child silently changes what the running work means and rolls
the brick's state up from children nobody planned.

Registered on the session rather than at the writers, for the reason the
integration-subtree guard already paid for: about thirty files assign
`parent_ticket_id`, and the recorded `block_kind`/`blocking_issues` learning
measured 12 setters against 22 clearers — a grep of call sites is provably
incomplete, while a `before_flush` listener IS the enumeration. A new writer
inherits the rule instead of remembering it, and
`tests/test_started_brick_children.py` shares the parent-writer census with the
integration-subtree guard so a new assignment fails at the commit that adds it.

**What the censuses in that file actually check**, so this docstring claims
nothing they cannot:
`test_every_reachable_parent_writer_is_refused_by_the_started_brick_guard` runs
the guard against each writer in the parent-writer enumeration and
`test_the_parent_writer_census_still_covers_every_assignment_in_the_package`
keeps that enumeration complete, while
`test_the_scope_control_enterer_census_covers_every_module` holds the list of
modules that enter `scope_control_refinement()` — a new entrant fails there at
the commit that adds it. Neither census reads call sites for correctness; what
keeps the admission honest is that it is narrowed to the parent its caller
names (see below). In `tests/test_started_brick_children.py`,
`test_no_enterer_opens_an_admission_naming_no_parent` asserts per enterer that
every module in that census names a parent when it opens the admission, and
four cases say what naming one buys:
`test_inside_an_admission_the_named_brick_gains_its_child`,
`test_inside_an_admission_a_different_started_brick_is_still_refused`,
`test_an_admission_naming_no_parent_admits_nothing` and
`test_the_admission_does_not_outlive_its_context`.

**What it refuses:** a ticket created under, or reparented onto, a brick with any
started stage — "started" being any stage-map status other than `pending`, a
skipped one (here `WONT_DO`) included, because work has moved PAST a pruned
stage and the brick's shape is already fixed.

**Two scoping traps, both with a test.** It judges the `parent_ticket_id`
attribute's HISTORY and only when the value actually changed, so an unrelated
edit to a child that already sits under a started brick is not refused by the
guard meant to stop new ones, and neither is a writer re-assigning the parent it
already holds. And it judges only the NEW parent: moving a child AWAY from a
started brick is the clear direction, and refusing it would make the very
scope-control repair this guard points at impossible to perform.

**Cost.** A flush carrying no Ticket that is new or whose parent changed returns
before any query.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from loregarden.models.domain import StageStatus, Ticket, WorkflowInstance
from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import UOWTransaction

#: The started bricks this call is admitted to add children to — the parents its
#: caller named, never "scope control is happening". A ContextVar, so it is per
#: task and cannot leak across a concurrent request.
_ADMITTED_PARENTS: ContextVar[frozenset[str]] = ContextVar(
    "started_brick_scope_control", default=frozenset()
)


@contextmanager
def scope_control_refinement(parent_id: str | None = None) -> Iterator[None]:
    """The sanctioned way a started brick gains children: scope control (§4.1).

    This is NOT a bypass for a writer that finds the guard inconvenient. The
    refusal below tells an agent that work found mid-run "goes through scope
    control", and these are the writers that ARE that path — the oversized-ticket
    split and the criterion split, both server-side, both asked at a stage
    boundary precisely because a ticket grows while its pipeline runs. Refusing
    them would leave the refusal pointing at a door that is nailed shut.

    **It admits the parent the caller names, and nothing else.** A flush carries
    more than its caller's own writes, so an admission that said only "scope
    control is happening" would have exempted every ticket in that flush: inside
    it, any ticket could be reparented onto any started brick, which is the rule
    this guard exists to hold. Both enterers know their parent (the criterion
    split's `parent_id`, the oversized split's own `ticket.id`), so there is
    nothing to discover. Naming no parent admits no parent, because an admission
    that names nothing has asked for nothing.

    Nesting composes: the admitted set is the union of the parents named by the
    contexts currently open, so an enterer that calls another does not lose its
    own.

    Two further things keep it from spreading. It is a context manager rather
    than a flag, so the admission lasts exactly one call and nothing can leave
    it on; and `test_the_scope_control_enterer_census_covers_every_module` in
    `tests/test_started_brick_children.py` enumerates every module under
    `loregarden/` that enters it, so a new entrant fails that census at the
    commit that adds it.

    What the paragraph above claims is checked, in that same file, by five
    tests: `test_no_enterer_opens_an_admission_naming_no_parent` runs over the
    enterer census and asserts each module opens the admission with a parent
    rather than bare; `test_inside_an_admission_the_named_brick_gains_its_child`
    and `test_inside_an_admission_a_different_started_brick_is_still_refused`
    bound it from both sides — the named brick takes its child, a second started
    brick in the same flush is still refused;
    `test_an_admission_naming_no_parent_admits_nothing` holds the
    `parent_id=None` case; and `test_the_admission_does_not_outlive_its_context`
    holds that the refusal returns once the block exits. None of them claims
    that an unrelated ticket cannot be parented onto the NAMED brick: the
    admission is keyed on the parent, not on the child, so inside
    `scope_control_refinement(A.id)` anything may become a child of `A`. That is
    the narrowing on offer, and it is what these tests check.
    """
    admitted = _ADMITTED_PARENTS.get()
    token = _ADMITTED_PARENTS.set(admitted if parent_id is None else admitted | {parent_id})
    try:
        yield
    finally:
        _ADMITTED_PARENTS.reset(token)


class StartedBrickChildRefused(ValueError):
    """A write would add a child to a brick whose work has already started.

    A `ValueError`, so every surface that already turns a refusal into a 400 or
    an abandoned claim handles this one too.
    """


def _label(ticket: Ticket) -> str:
    return ticket.external_id or ticket.id


@event.listens_for(Ticket.parent_ticket_id, "set", active_history=True)
def _load_previous_parent(
    _target: Ticket, value: str | None, _oldvalue: object, _initiator: object
) -> str | None:
    """Registered for `active_history=True` alone; it changes no value.

    Without it the old parent is not loaded when the attribute is expired — which
    it is after every commit — so SQLAlchemy reports a same-value assignment as
    `added=[v], deleted=()`, indistinguishable from a real move. Many writers
    re-assign the parent they already hold, and refusing those would break the
    orchestrator's writes on a started brick's existing children.
    """
    return value


def _new_parent_id(ticket: Ticket, *, new: bool) -> str | None:
    """The parent this flush would GIVE the ticket, or None when it gives none.

    None for an unchanged parent as well as for no parent: the question is "did
    the parent actually move", not "was the attribute touched". The listener above
    is what makes the old value available to answer it.
    """
    if new:
        return ticket.parent_ticket_id
    history = inspect(ticket).attrs["parent_ticket_id"].history
    if not history.has_changes():
        return None
    added = history.added[0] if history.added else None
    deleted = history.deleted[0] if history.deleted else None
    return None if added == deleted else added


def _started_stages(session: OrmSession, parent_id: str) -> list[str]:
    """The parent's stage keys that are not `pending`, read from its stage map.

    Read as raw rows rather than through `parse_stage_map`, which resolves the
    ticket's template version: a flush listener must not take that read, and a
    stage absent from the map is `pending` either way, so the two agree on the
    only question asked here.

    A brick with no workflow instance has never been run and is not started —
    reading "no map" as "started" would refuse every child of every freshly
    filed parent, which is how a milestone gets scoped in the first place. The
    instance a pending flush carries counts, so a parent and its own workflow
    arriving together are judged on what the flush would leave.
    """
    stored = session.scalars(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == parent_id)
    ).all()
    pending = [
        obj
        for obj in session.new
        # session.new is SQLAlchemy's heterogeneous set of every mapped object in
        # the flush; there is no protocol to dispatch on, only the type.
        # isinstance: SQLAlchemy session sets hold every mapped class
        if isinstance(obj, WorkflowInstance)  # py-org: allow-isinstance
        and obj.ticket_id == parent_id
    ]
    started: list[str] = []
    for instance in [*stored, *pending]:
        for row in json.loads(instance.stages_json or "[]"):
            if row.get("status") != StageStatus.PENDING.value:
                started.append(row["key"])
    return started


def _judge(session: OrmSession, ticket: Ticket, *, new: bool) -> None:
    parent_id = _new_parent_id(ticket, new=new)
    if not parent_id:
        return
    if parent_id in _ADMITTED_PARENTS.get():
        return
    parent = session.get(Ticket, parent_id)
    if parent is None:
        return
    started = _started_stages(session, parent_id)
    if not started:
        return
    raise StartedBrickChildRefused(
        f"{_label(parent)} has already started ({', '.join(sorted(set(started)))}), so it "
        f"cannot gain {_label(ticket)} as a child: refining applies only to unstarted "
        "bricks, and work found mid-run goes through scope control (file it as a finding "
        "on the running ticket, and its spec stage decides the scope)."
    )


# ceiling: raw SQL and bulk update() writes bypass ORM events, so a writer that skips the session is unguarded; holds for 0 such writers in loregarden/ today (the census test lists every writer) -- upgrade: a SQLite trigger on tickets enforcing the same rule in the database
@event.listens_for(OrmSession, "before_flush")
def guard_started_brick_children(
    session: OrmSession, _flush: UOWTransaction, _objects: object
) -> None:
    """Judge every ticket this flush gives a parent; query nothing when there is none.

    Scope control does not short-circuit here: it admits the parents it named,
    which `_judge` asks per ticket, so every other write in the same flush is
    still judged.
    """
    # Same heterogeneous-set reason as above: only the type is available.
    # isinstance: SQLAlchemy session sets hold every mapped class
    new = [o for o in session.new if isinstance(o, Ticket)]  # py-org: allow-isinstance
    # isinstance: SQLAlchemy session sets hold every mapped class
    dirty = [o for o in session.dirty if isinstance(o, Ticket)]  # py-org: allow-isinstance
    moved = [t for t in dirty if _new_parent_id(t, new=False)]
    if not new and not moved:
        return
    with session.no_autoflush:
        for ticket in new:
            _judge(session, ticket, new=True)
        for ticket in moved:
            _judge(session, ticket, new=False)
