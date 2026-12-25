"""The one place `tickets.state` is written.

Eight call sites used to assign it directly, each remembering its own
bookkeeping — the revision bump, who last touched it, whether to emit
`TicketStateChanged` — and one of them, `update_ticket_manual`, took any value
from the API and wrote it unchecked. `StateMachine.TICKET_TRANSITIONS` existed
the whole time and was consulted at exactly one of the eight.

**Chosen versus derived.** Enforcing that table everywhere was the obvious plan
and it is wrong, because the table rejects things the system correctly does:
the parent rollup reopens a `done` parent to `in_progress`, `block_ticket`
blocks a ticket dispatched straight from the backlog, and
`reconcile_workflow_state` can settle a `blocked` ticket to `done`. None of
those are decisions anybody made — they are recomputations of a state that is a
function of something else (the stage map, the children). A transition table
describes *moves*, and a recomputation is not a move.

So there are two doors:

- `choose` — an operator, an agent or the orchestrator deciding a new state.
  Checked against the table.
- `derive` — the state recomputed from stages or children. Not checked, because
  there is nothing to check it against; the inputs already decided.

Both share the bookkeeping, which is the actual point of this module.

**What the table now permits** is wider than before, and deliberately: two
entries were missing rather than protective. See `_CHOSEN_TRANSITIONS`.
"""

from __future__ import annotations

import logging

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import EventType, Ticket, TicketState, utcnow
from loregarden.models.domain.block_kinds import BlockKind
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.models.domain.wait_tables import ParkWait, WaitSettlement
from loregarden.services.tickets.ticket_waits import settle_open_wait, start_wait
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import object_session
from sqlmodel import Session

logger = logging.getLogger(__name__)


#: Moves an operator, agent or orchestrator may choose.
#:
#: Two additions over `StateMachine.TICKET_TRANSITIONS`, both for transitions
#: the system already performed and the table rejected:
#:
#: - ``backlog -> blocked``: a ticket can be dispatched straight from the
#:   backlog, and the run that fails on it blocks it. The old table required it
#:   to pass through ``in_progress`` first, which is only true by accident of
#:   `start_ticket` happening to run.
#: - ``blocked -> done``: a blocked ticket whose problem turns out to be moot is
#:   finished, not first unblocked and then finished in two writes.
#: - ``backlog -> done``: closing something nobody ever started. The board and
#:   the API have always allowed it and operators use it constantly.
#:
#: What is left is thin, and worth saying plainly: between the three *open*
#: states anything goes, so the only rule this table still encodes is that a
#: ticket already finished or abandoned reopens through `backlog` rather than
#: jumping straight back into flight. Reopening as a *consequence* — a child
#: reviving its parent — is `derive`, which does not consult this at all.
#: PARKED joins the open states, so anything goes between it and the other
#: three. It is reachable from BLOCKED in particular because that is the move
#: this exists for: an agent reported `blocked` on human-only work, and a person
#: (or the parking call) reclassifies it as owed rather than stuck.
_CHOSEN_TRANSITIONS: dict[TicketState, frozenset[TicketState]] = {
    TicketState.BACKLOG: frozenset(
        {
            TicketState.IN_PROGRESS,
            TicketState.BLOCKED,
            TicketState.PARKED,
            TicketState.DONE,
            TicketState.WONT_DO,
        }
    ),
    TicketState.IN_PROGRESS: frozenset(
        {
            TicketState.BLOCKED,
            TicketState.PARKED,
            TicketState.DONE,
            TicketState.BACKLOG,
            TicketState.WONT_DO,
        }
    ),
    TicketState.BLOCKED: frozenset(
        {
            TicketState.IN_PROGRESS,
            TicketState.PARKED,
            TicketState.BACKLOG,
            TicketState.DONE,
            TicketState.WONT_DO,
        }
    ),
    TicketState.PARKED: frozenset(
        {
            TicketState.IN_PROGRESS,
            TicketState.BLOCKED,
            TicketState.BACKLOG,
            TicketState.DONE,
            TicketState.WONT_DO,
        }
    ),
    TicketState.DONE: frozenset({TicketState.BACKLOG, TicketState.WONT_DO}),
    TicketState.WONT_DO: frozenset({TicketState.BACKLOG, TicketState.IN_PROGRESS}),
}


class InvalidTicketTransition(ValueError):
    """A chosen move the state machine does not allow."""


class WaitRequired(InvalidTicketTransition):
    """A move to `parked` that does not say what the ticket is waiting for."""

    def __init__(self, ticket: Ticket) -> None:
        super().__init__(
            f"{ticket.external_id} cannot be parked without a wait: pass wait_reason "
            "(what it is waiting for), and wake_at for a date, waits_for for a ticket "
            "or waits_for_pr for a pull request"
        )


class CriteriaUnanswered(InvalidTicketTransition):
    """A close to done while criteria the workflow settles are still unanswered."""

    def __init__(self, ticket: Ticket, criteria: list[str]) -> None:
        self.criteria = criteria
        quoted = "; ".join(repr(c) for c in criteria[:3])
        more = f" and {len(criteria) - 3} more" if len(criteria) > 3 else ""
        super().__init__(
            f"{ticket.external_id} cannot be closed as done: {len(criteria)} acceptance "
            f"criteria are unanswered ({quoted}{more}). Settle each with "
            "loregarden_settle_criterion, or let its workflow finish."
        )


def _answer_before_done(
    session: Session, ticket: Ticket, *, actor: str, delivered_elsewhere: str
) -> None:
    """Refuse a close that leaves criteria unanswered, or waive them for one delivered elsewhere.

    `done_tickets_have_settled_criteria` re-entered from closes that bypassed
    the check the workflow, rollup and aggregator make: `update_ticket` and the
    merge queue's close. Here every chosen close makes it.
    """
    # Imported here: the criteria check reads workflows, which write through this module.
    from loregarden.services.criteria_answered import criteria_left_unanswered  # noqa: PLC0415
    from loregarden.services.criterion_ledger import waive  # noqa: PLC0415

    unanswered = criteria_left_unanswered(session, ticket)
    if not unanswered:
        return
    if not delivered_elsewhere.strip():
        raise CriteriaUnanswered(ticket, unanswered)
    for criterion in unanswered:
        waive(session, ticket, criterion, by=actor, reason=delivered_elsewhere)


def can_choose(current: TicketState, target: TicketState) -> bool:
    return target in _CHOSEN_TRANSITIONS.get(current, frozenset())


def _write(
    ticket: Ticket,
    target: TicketState,
    *,
    actor: str,
    wait_settled: WaitSettlement = WaitSettlement.CLEARED,
) -> bool:
    """The bookkeeping every state write owes, in one place. False if unchanged.

    Mutates only. Persistence is the caller's transaction to commit: a ticket
    reached through a session is already tracked, so SQLAlchemy writes a dirty
    field at commit whether or not anything called `add` on it.

    Leaving `parked` settles the ticket's open wait here, the one door every
    exit passes through, as ``wait_settled`` says it ended.
    """
    if ticket.state == target:
        return False

    previous = ticket.state
    if previous is TicketState.PARKED:
        _settle_wait_on_leaving(ticket, wait_settled)
    ticket.state = target
    ticket.revision += 1
    ticket.last_updated_by = actor
    if target not in CLOSED_TICKET_STATES:
        ticket.resolved_at = None
    elif previous not in CLOSED_TICKET_STATES:
        # done -> wont_do keeps the original stamp: the work left the plan then.
        ticket.resolved_at = utcnow()

    logger.info(
        "Ticket %s: %s -> %s (%s)",
        ticket.external_id or ticket.id,
        previous.value,
        target.value,
        actor,
    )
    return True


def _settle_wait_on_leaving(ticket: Ticket, how: WaitSettlement) -> None:
    session = object_session(ticket)
    if session is None:
        # The state write this belongs to persists only if a caller adds the
        # ticket later; its wait stays open, and the invariant will name it.
        logger.warning(
            "Ticket %s left parked outside a session; its open wait was not settled",
            ticket.external_id or ticket.id,
        )
        return
    settle_open_wait(session, ticket, how)


def choose(
    session: Session | None,
    ticket: Ticket,
    target: TicketState,
    *,
    actor: str,
    emit: bool = True,
    delivered_elsewhere: str = "",
    wait: ParkWait | None = None,
    wait_settled: WaitSettlement = WaitSettlement.CLEARED,
) -> bool:
    """Move a ticket because someone decided to. Validated. False if unchanged.

    Raises `InvalidTicketTransition` rather than writing a state the machine
    does not allow from here. A decision is worth announcing, so this one takes
    a session in order to publish `TicketStateChanged`; pass ``emit=False`` when
    the caller publishes its own, richer event.

    A close to done raises `CriteriaUnanswered` while criteria its workflow
    settles are unanswered, unless ``delivered_elsewhere`` says where the work
    went (a merged PR, a closed issue); then each is recorded waived.

    A move to parked raises `WaitRequired` without a ``wait``, and records it as
    the ticket's open wait. A move out of parked settles that wait as
    ``wait_settled`` says.
    """
    if ticket.state == target:
        return False
    if not can_choose(ticket.state, target):
        raise InvalidTicketTransition(
            f"Invalid ticket transition {ticket.state.value} -> {target.value}"
        )
    parking_session = _parking_session(session, ticket, target, wait)
    if target is TicketState.DONE:
        reader = session or object_session(ticket)
        if reader is None:
            raise InvalidTicketTransition(
                f"{ticket.external_id} cannot be closed as done without a session to read "
                "whether its acceptance criteria are answered"
            )
        _answer_before_done(reader, ticket, actor=actor, delivered_elsewhere=delivered_elsewhere)
    if not _write(ticket, target, actor=actor, wait_settled=wait_settled):
        return False
    if parking_session is not None and wait is not None:
        start_wait(parking_session, ticket, wait, actor=actor)
    if emit and session is not None:
        event_bus.publish(
            session,
            EventType.TICKET_STATE_CHANGED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload=state_change_payload(ticket, actor=actor),
        )
    return True


#: Where a start moves a ticket out of. Parked is one: whoever starts the work
#: has answered what it waited for, and `derive` never leaves parked itself, so a
#: run on a ticket left parked would read as waiting on a person throughout.
STARTABLE_STATES = frozenset({TicketState.BACKLOG, TicketState.PARKED})


def start_work(session: Session, ticket: Ticket, *, actor: str) -> bool:
    """Move a ticket to in progress because its work is starting. False if it was not waiting.

    Parking by hand pins the state. The pin goes with the park, or the workflow
    could never settle the ticket the run is about to work on.
    """
    if ticket.state not in STARTABLE_STATES:
        return False
    if ticket.state is TicketState.PARKED:
        ticket.state_locked = False
    return choose(session, ticket, TicketState.IN_PROGRESS, actor=actor)


def _parking_session(
    session: Session | None, ticket: Ticket, target: TicketState, wait: ParkWait | None
) -> OrmSession | None:
    """The session a move to parked records its wait in; None for any other move."""
    if target is not TicketState.PARKED:
        return None
    if wait is None:
        raise WaitRequired(ticket)
    writer = session or object_session(ticket)
    if writer is None:
        raise InvalidTicketTransition(
            f"{ticket.external_id} cannot be parked without a session to record its wait in"
        )
    return writer


def record_derived_change(ticket: Ticket, *, actor: str) -> None:
    """Log `TicketStateChanged` for a state `derive` just wrote, in the same transaction.

    `derive` writes no event, so every close through the stage map, which is
    nearly every close, left the event log silent: no ticket's history ever
    showed it reaching `done`. `event_bus.publish` commits, which is why
    `derive` could not call it, so `event_bus.add` puts the row in the session
    that holds the ticket instead, and it commits with the state or not at all.
    """
    session = object_session(ticket)
    if session is None:
        # The write this would describe is not in any transaction either, so it
        # persists only if a caller adds the ticket later, and that caller is
        # what has to be found.
        logger.warning(
            "Ticket %s: derived state %s is not in a session; its TicketStateChanged was not logged",
            ticket.external_id or ticket.id,
            ticket.state.value,
        )
        return
    event_bus.add(
        session,
        EventType.TICKET_STATE_CHANGED,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        payload=state_change_payload(ticket, actor=actor),
    )


def state_change_payload(ticket: Ticket, *, actor: str) -> dict[str, str]:
    """`TicketStateChanged`'s payload for the state ``ticket`` now holds.

    A block also records its kind as it stood when the ticket entered it: the
    ticket row keeps only the current kind, so once a block cleared nothing
    could say who it had waited on (`services.intervention_metric`). Absent
    when the classifier has not yet seen the block.
    """
    payload = {"state": ticket.state.value, "actor": actor}
    if ticket.state is TicketState.BLOCKED and ticket.block_kind is not None:
        payload["block_kind"] = ticket.block_kind.value
    return payload


def derive(ticket: Ticket, target: TicketState, *, actor: str) -> bool:
    """Recompute a ticket's state from its stages or children. False if unchanged.

    No session, because it needs none: the ticket it is handed is already
    tracked by whichever transaction will commit it. It logs no event itself,
    because its two callers announce differently: the stage map through
    `record_derived_change`, in its transaction, and the parent rollup after its
    commit (`ticket_rollup._announce_rollup`). Unvalidated on purpose — see the module docstring. Refuses
    three things the inputs have no authority over:

    - a `state_locked` ticket, which is how an operator says "I decided this"
    - a `wont_do` ticket, since abandoning is a statement about the ticket
      rather than a tally of its parts
    - a `parked` ticket, for the same reason: parking says a person owes this
      work, which no recomputation over stages or children can know. Parking
      through `update_ticket_manual` also sets `state_locked`, so this guard is
      belt and braces — but it is the honest place for the rule, and it keeps a
      parked ticket parked when it is reached by any other writer
      (lg-workflow-integrity-449).

    And it holds from done, blocked with a note saying which, a ticket whose
    acceptance criteria are unanswered, the same check `choose` makes; the
    next recomputation after they are settled closes it and clears the note.
    """
    if ticket.state_locked or ticket.state in (TicketState.WONT_DO, TicketState.PARKED):
        return False
    held = _held_from_done(ticket) if target is TicketState.DONE else []
    # Noted before the write, so the event the caller logs carries the block's kind.
    _note_criteria_hold(ticket, held)
    return _write(ticket, TicketState.BLOCKED if held else target, actor=actor)


#: How the note on a ticket `derive` holds from done starts, so it only ever
#: clears a note it wrote.
CRITERIA_HOLD_NOTE = "Held from done: "


def _held_from_done(ticket: Ticket) -> list[str]:
    """The criteria that keep a ticket its inputs call done from reaching it.

    `choose` asks this of every chosen close; a derived one skipped it, so a
    ticket whose criteria were rewritten after its gate still reached done when
    its stages did (lg-carry-product-3060). A ticket already done is not
    re-held: un-finishing it is the detector's report, not a recomputation's.
    """
    if ticket.state is TicketState.DONE:
        return []
    session = object_session(ticket)
    if session is None:
        # Nothing can read its criteria, and nothing will persist this write
        # until a caller adds the ticket; say so rather than close it unchecked.
        logger.warning(
            "Ticket %s: derived done outside a session; its criteria could not be read, held open",
            ticket.external_id or ticket.id,
        )
        return ["(criteria unreadable outside a session)"]
    # Imported here: the criteria check reads workflows, which write through this module.
    from loregarden.services.criteria_answered import criteria_left_unanswered  # noqa: PLC0415

    return criteria_left_unanswered(session, ticket)


def _note_criteria_hold(ticket: Ticket, held: list[str]) -> bool:
    """Say why a ticket is held from done, or clear the note once it is not. True when it changed.

    Agent work (`BlockKind.WORK`): settling a criterion is a run's job. A block
    someone else recorded keeps its own kind and words.
    """
    ours = ticket.blocking_issues.startswith(CRITERIA_HOLD_NOTE)
    if held:
        if ticket.blocking_issues and not ours:
            return False
        quoted = "; ".join(repr(c) for c in held[:3])
        more = f" and {len(held) - 3} more" if len(held) > 3 else ""
        note = (
            f"{CRITERIA_HOLD_NOTE}its stages finished, but {len(held)} acceptance criteria "
            f"are unanswered ({quoted}{more}). Settle each with loregarden_settle_criterion."
        )
        if ticket.blocking_issues == note and ticket.block_kind is BlockKind.WORK:
            return False
        ticket.blocking_issues = note
        ticket.block_kind = BlockKind.WORK
        return True
    if not ours:
        return False
    ticket.blocking_issues = ""
    ticket.block_kind = None
    return True
