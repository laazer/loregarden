"""Filing a wrong result: identity, resolution, insert-or-get, and the one amendment.

Identity is the STATEMENT SCOPED TO ITS TICKET — not the run, and not the
criterion. `claim_slug` is IMPORTED from `services.asserted_not_proven.record`
and never copied: it is a readable 60-character prefix plus a 12-character
SHA-256 digest of the WHOLE statement, and a folding or truncating key merges
unrelated defects while the first write always looks right. A copy here would
fork the day that one changes. The ticket id is the scope, because "a suite that
collected nothing exited 0" is true of more than one ticket, and merging them
would file the second ticket's defect onto the first.

`wrong_results.result_key` carries a unique index and this module does
insert-or-get. Not insert-or-raise: a recurrence is the NORMAL path, and letting
the index raise would turn the second filing of a defect — the filing that
proves it recurs — into a failed tool call.

**Two resolutions, and the difference between them is a mutation nothing else
kills.** The raise is keyed on THE TICKET not having the criterion, which is
acceptance criterion 2's own wording. Resolving that criterion to a
`CriterionSettlement` is a SEPARATE step that may find nothing. An
implementation that validated against `criterion_settlements` instead would
refuse a criterion the ticket really carries — and a completed ticket whose
criteria were never settled is exactly the case this instrument is for.

What a later filing may do, and may not:

* advances `last_seen_at`, always;
* FILLS a blank `criterion` and its settlement link — without which a defect
  first filed as uncovered stays uncovered forever and the uncovered count is
  unrepairable;
* never changes a criterion the row already has. Overwriting would make the row
  last-writer-wins, which is the quiet way a count starts lying.

**The write refuses a ticket the pipeline did not complete.** `done` alone is
accepted; every other `TicketState` raises, naming the ticket, the state it is
actually in and the state the write accepts, in the same shape as the criterion
refusal above. `models.domain.status_groups.CLOSED_TICKET_STATES` ({DONE,
WONT_DO}) is deliberately NOT reused: it answers "is this part still owed work",
which is not "what did this thing deliver". `wont_do` is therefore excluded —
abandoned work delivered nothing a wrong result can be about, and counting
abandonment as a wrong outcome is the confusion the Outcome panel's own
`abandoned` number exists to prevent. The guard is a bare `{done}` test over
`Ticket.state` and nothing else: a `done` ticket that never landed is still one
the pipeline reported complete, which is exactly the case this instrument
records. It runs BEFORE the criterion resolution, so a blank-criterion filing is
refused too, and BEFORE insert-or-get, so a refused recurrence advances no row
(spec artifact R11, b4dab292).

**Nothing here moves a ticket.** No state, no revision, no stage key, no
settlement, no event. The prohibition is enforced by what this module does not
import, which `test_wrong_result_not_a_transition.py` asserts on the imports
rather than on the behaviour: a transition reached conditionally would pass
every behavioural test and fire on the one filing nobody tested.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain import CriterionSettlement, Ticket, TicketState
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.wrong_result_tables import WrongResult
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.asserted_not_proven.record import claim_slug
from loregarden.services.wrong_result.schemas import WrongResultRecord, normalize_statement
from sqlmodel import Session, select


def result_key_for(ticket_id: str, statement: str) -> str:
    """The identity of ``statement`` on ``ticket_id``.

    The ticket id, then `claim_slug` of the whitespace-normalized statement.
    Two filings merge iff they name the same defect on the same ticket — case
    and punctuation significant.
    """
    return f"{ticket_id}:{claim_slug(normalize_statement(statement))}"


#: The one state that means "the pipeline completed this work". Spelled here
#: as a bare set rather than taken from a resolved-set constant — the module
#: docstring says which one, and why it answers a different question.
_COMPLETED_STATES = frozenset({TicketState.DONE})


def _require_completed(ticket: Ticket) -> None:
    """Raise unless ``ticket`` is in a state the pipeline reports as completed.

    Three facts in the message — which ticket, the state it is in, and the state
    the write accepts — because an agent told only "invalid ticket" re-files
    against the same one.
    """
    if ticket.state in _COMPLETED_STATES:
        return
    accepted = ", ".join(sorted(state.value for state in _COMPLETED_STATES))
    raise ValueError(
        f"Ticket {ticket.external_id or ticket.id} is {ticket.state.value}, so the pipeline "
        f"has no completed work a wrong result can be about; a wrong result is only accepted "
        f"against a ticket in state {accepted}"
    )


def _resolve_criterion(session: Session, ticket: Ticket, criterion: str) -> str | None:
    """The settlement id for ``criterion`` on ``ticket``, or None. Raises if the
    ticket has no such criterion.

    Three answers, and only one of them is a refusal:

    * blank — accepted, no settlement, counted as uncovered. The point of the
      instrument, not an error;
    * a criterion the ticket CARRIES — stored verbatim, linked to its
      settlement when one exists and left unlinked when it does not;
    * anything else — refused at the write, naming the text it could not find,
      because such a record could never be read back from the ticket's own
      criteria. An agent told only "invalid" re-files the same wrong text.
    """
    if not criterion:
        return None
    carried = load_criteria(ticket.acceptance_criteria_json)
    if criterion not in carried:
        raise ValueError(
            f"Ticket {ticket.external_id or ticket.id} has no acceptance criterion "
            f"{criterion!r}; file the criterion text as the ticket states it, or leave "
            "`criterion` blank when no criterion covered the defect"
        )
    settlement = session.exec(
        select(CriterionSettlement).where(
            CriterionSettlement.ticket_id == ticket.id,
            CriterionSettlement.criterion == criterion,
        )
    ).first()
    return settlement.id if settlement is not None else None


def record_wrong_result(
    session: Session, record: WrongResultRecord, *, ticket: Ticket, run_id: str = ""
) -> dict[str, Any]:
    """File ``record`` against ``ticket``. One row, or an advanced one.

    Creates NO ticket, writes no artifact row, and leaves the ticket's state,
    revision, stage key and every settlement exactly as it found them. Returns
    the key and whether the defect is uncovered AFTER this filing, so a filing
    that fills a blank criterion reports the repair it made rather than the gap
    it arrived with.
    """
    _require_completed(ticket)
    settlement_id = _resolve_criterion(session, ticket, record.criterion)
    now = utcnow()
    key = result_key_for(ticket.id, record.what_was_wrong)

    row = session.exec(select(WrongResult).where(WrongResult.result_key == key)).first()
    if row is None:
        row = WrongResult(
            result_key=key,
            ticket_id=ticket.id,
            what_was_wrong=record.what_was_wrong,
            completed_by=record.completed_by,
            criterion=record.criterion,
            criterion_settlement_id=settlement_id,
            discovered_by=record.discovered_by,
            how_discovered=record.how_discovered,
            could_a_check_have_caught_it=record.could_a_check_have_caught_it,
            run_id=run_id,
            first_seen_at=now,
            last_seen_at=now,
        )
    else:
        # The ONE amendment: a defect first filed as uncovered may later be
        # traced to a criterion. A criterion the row already names is never
        # changed — that would be last-writer-wins on the field the panel's
        # uncovered-only filter selects by.
        if not row.criterion and record.criterion:
            row.criterion = record.criterion
            row.criterion_settlement_id = settlement_id
        row.last_seen_at = now
    session.add(row)
    session.commit()
    session.refresh(row)

    return {
        "ok": True,
        "result_key": row.result_key,
        "ticket": ticket.external_id,
        "what_was_wrong": row.what_was_wrong,
        "criterion": row.criterion,
        "uncovered_by_any_criterion": not row.criterion,
        "settled_criterion_linked": row.criterion_settlement_id is not None,
    }
