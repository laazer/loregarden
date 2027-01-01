"""A filing against work the pipeline did not complete is refused AT THE WRITE.

Ticket `lg-carry-product-896`, twelfth acceptance criterion · spec artifact
`b4dab292` (R11) · finding `lg-carry-product-3398`, amended into this ticket.

The record is "a correctness defect in work the pipeline COMPLETED". Without
this guard the instrument accepts a wrong result about work that was never
delivered — the instrument itself reporting something untrue, which is the exact
class the ticket exists to close. The verify stage observed that filing
succeeding on a snapshot (`wrong_results` 4 -> 5 against a `backlog` ticket).

Three things this suite insists on that a narrower one would miss:

- **`done` ALONE.** `wont_do` is refused, and `status_groups.CLOSED_TICKET_STATES`
  ({DONE, WONT_DO}) is deliberately not reused: it answers "is this part still
  owed work", which is not "what did this thing deliver". The enumerating test
  reads the state enum ITSELF, so a seventh state fails here rather than being
  admitted or refused by whichever branch happens to catch it.
- **At the write, never at the read.** A row that exists is a row some other
  reader can count, so the roll-up is NOT allowed to be what hides it — and the
  test that proves this asserts a stored row stays visible after its ticket
  leaves `done`, which is the opposite of what a read filter would do.
- **`Ticket.state` and nothing else.** A `done` ticket that never landed is
  still one the pipeline reported complete, which is precisely the case this
  instrument records, so a guard widened to `landed_sha` or to a settlement
  would refuse the filings the ticket is for.

The break pass added the last four tests; each says on its line which wrong
implementation it kills.
"""

from __future__ import annotations

import ast
from datetime import timedelta

_DOCSTRING_NODES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)

import pytest
from loregarden.models.domain import Ticket, TicketState
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.models.domain.wrong_result_tables import WrongResult
from loregarden.services.wrong_result.record import record_wrong_result
from loregarden.services.wrong_result.schemas import parse_wrong_result
from sqlmodel import Session, select
from tests.source_ast import PACKAGE, parse_source
from tests.test_outcome_rollup import outcome
from tests.test_wrong_result_record import file_wrong_result, results
from tests.wrong_result_helpers import (  # noqa: F401 - fixtures by name
    THE_CRITERION,
    WRONG_RESULT,
    completed_leaf,
    initiative_fixture,
    milestone_fixture,
    other_workspace_fixture,
    outside_ticket_fixture,
    record_values,
    settle,
    ticket_fixture,
    workspace_fixture,
)

RECORD_PY = PACKAGE / "services" / "wrong_result" / "record.py"

#: The one state that means "the pipeline completed this". Spelled out here
#: rather than imported from any group constant: every group in
#: `status_groups` answers a different question, and the whole point of R11 is
#: that none of them answers this one.
THE_ACCEPTED_STATE = TicketState.DONE


def set_state(session: Session, ticket: Ticket, state: TicketState) -> Ticket:
    """Put ``ticket`` in ``state`` without going near a transition path.

    Written straight onto the column, because every real transition writes an
    event and the AC5 suite next door asserts the filing emits none — a test
    that moved the ticket through `ticket_state_service` would be asserting that
    service's behaviour rather than this guard's.
    """
    ticket.state = state
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


# =========================================================================== #
# R11 — every accepted and every refused state, from the enum itself
# =========================================================================== #


@pytest.mark.parametrize("state", list(TicketState), ids=[s.value for s in TicketState])
def test_every_ticket_state_is_accepted_or_refused_and_only_done_is_accepted(
    db_session, ticket, state
):
    """The twelfth criterion's one test: every member of `TicketState`, named.

    Parametrized from the ENUM, not from a hand-written list, so a seventh
    ticket state fails here until someone decides which side it is on — the risk
    R11 names. `done` writes the row exactly as before; every other state raises
    and leaves the table empty, so the refusal is the write refusing rather than
    a reader declining to show it.
    """
    set_state(db_session, ticket, state)

    if state is THE_ACCEPTED_STATE:
        file_wrong_result(db_session, ticket)
        assert len(results(db_session)) == 1
        return

    with pytest.raises(ValueError):
        file_wrong_result(db_session, ticket)
    assert results(db_session) == [], (
        f"a filing against a {state.value} ticket was stored; refused at the read is not refused"
    )


def test_the_refusal_names_the_ticket_its_state_and_the_accepted_states(db_session, ticket):
    """The message is the same shape as the criterion refusal beside it.

    An agent told only "invalid ticket" re-files against the same ticket. It is
    told which ticket, what state that ticket is actually in, and what the write
    would accept — three facts, asserted separately, because a message carrying
    two of them passes a single `in` check on the third's absence.
    """
    set_state(db_session, ticket, TicketState.BACKLOG)

    with pytest.raises(ValueError) as excinfo:
        file_wrong_result(db_session, ticket)
    message = str(excinfo.value)

    assert ticket.external_id in message
    assert TicketState.BACKLOG.value in message
    assert TicketState.DONE.value in message


def test_wont_do_is_refused_explicitly_and_not_by_omission(db_session, ticket):
    """`wont_do` is the state a reader expects `CLOSED_TICKET_STATES` to admit.

    It is the one refusal a brevity-minded author re-admits by reaching for that
    constant, so it is asserted here by name and not left to the enumeration:
    abandoned work delivered nothing a wrong result can be about, and counting
    abandonment as a wrong outcome is the confusion the Outcome panel's own
    `abandoned` number exists to prevent.
    """
    set_state(db_session, ticket, TicketState.WONT_DO)

    with pytest.raises(ValueError) as excinfo:
        file_wrong_result(db_session, ticket)

    assert TicketState.WONT_DO.value in str(excinfo.value)
    assert results(db_session) == []
    assert TicketState.WONT_DO in CLOSED_TICKET_STATES, (
        "the constant this guard deliberately does not reuse has stopped containing wont_do, "
        "so the reason recorded in record.py no longer describes it"
    )


def test_the_guard_neither_imports_nor_respells_the_closed_states_constant():
    """R11. The guard is `{done}`, reached without a resolved-set constant.

    Asserted on the SOURCE as well as on behaviour: a module can import the
    constant, subtract `wont_do` from it, and pass every behavioural test here
    while carrying the substitution the learning on this ticket is about. The
    docstring reason is asserted non-empty in the same place the guard lives,
    because a decision recorded only in a commit message is not readable where
    the next author edits.
    """
    text = RECORD_PY.read_text(encoding="utf-8")

    assert "CLOSED_TICKET_STATES" not in _code_of(text), (
        "the resolved-set constant is reached in code; it answers a different question"
    )
    assert "status_groups" not in _code_of(text)
    assert "wont_do" in text.lower(), "record.py does not say why wont_do is excluded"
    assert "CLOSED_TICKET_STATES" in text, (
        "the docstring does not name the constant it deliberately does not reuse, so the next "
        "author reads a guard with no stated reason"
    )


def _code_of(text: str) -> str:
    """``text`` with its docstrings removed — the code a guard is actually built from.

    The reason for the exclusion is REQUIRED in the docstring and FORBIDDEN in
    the code, so a single substring search over the file cannot tell the two
    apart and would make one of the two assertions unfalsifiable.
    """
    tree = parse_source(text)
    docstrings = {
        node.body[0].value
        for node in ast.walk(tree)
        if isinstance(node, _DOCSTRING_NODES)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    }
    spans = {(node.lineno, node.end_lineno) for node in docstrings}
    lines = text.splitlines()
    kept = [
        line
        for number, line in enumerate(lines, start=1)
        if not any(start <= number <= (end or start) for start, end in spans)
    ]
    return "\n".join(kept)


# =========================================================================== #
# The break pass — four wrong implementations that pass everything above
# =========================================================================== #


def test_a_blank_criterion_filing_against_an_unfinished_ticket_is_still_refused(db_session, ticket):
    """Kills: the guard nested inside `_resolve_criterion`'s non-blank branch.

    Every other case in this file names a criterion, so a state check written
    beside the criterion lookup — the natural place, since that is the other
    resolution the write performs — passes all of them and lets the blank
    filing through. The blank is the shape the instrument exists for, so that
    mutation re-opens the whole defect on the commonest path.
    """
    set_state(db_session, ticket, TicketState.IN_PROGRESS)

    with pytest.raises(ValueError) as excinfo:
        file_wrong_result(db_session, ticket, criterion="")

    assert TicketState.IN_PROGRESS.value in str(excinfo.value)
    assert results(db_session) == []


def test_a_recurrence_against_a_ticket_that_has_since_left_done_is_refused_and_advances_nothing(
    db_session, ticket
):
    """Kills: the guard placed AFTER insert-or-get.

    A check that runs once the row has been fetched refuses the first filing
    correctly and still advances `last_seen_at` on a recurrence, because the
    amendment branch has already run by the time it raises. `last_seen_at` is
    what the windowed counts and the panel's recency order read, so the row
    would go on looking current while its ticket is no longer completed work.
    """
    file_wrong_result(db_session, ticket)
    (row,) = results(db_session)
    before = row.last_seen_at
    row.last_seen_at = before - timedelta(days=3)
    db_session.add(row)
    db_session.commit()
    stale = row.last_seen_at

    set_state(db_session, ticket, TicketState.PARKED)
    with pytest.raises(ValueError):
        file_wrong_result(db_session, ticket)

    (after,) = results(db_session)
    db_session.refresh(after)
    assert after.last_seen_at == stale, "a refused recurrence advanced the row it refused"


def test_a_stored_row_stays_visible_after_its_ticket_leaves_done(db_session, initiative, ticket):
    """Kills: "solving" this criterion with a filter in the roll-up or the panel.

    The criterion rejects refusing at the read, and `out_of_scope` says so twice:
    a row that exists is a row some other reader can count, and a second answer
    to one question is how the two disagree. So a row filed legitimately and then
    orphaned by a later state change must STILL be counted — the opposite
    assertion to the write guard's, and the one a read filter breaks.
    """
    file_wrong_result(db_session, ticket)
    set_state(db_session, ticket, TicketState.IN_PROGRESS)

    rollup = outcome(db_session, initiative)

    assert rollup.total_results == 1, (
        "the roll-up dropped a stored row by reading Ticket.state, which is the read filter "
        "the twelfth criterion refuses"
    )
    assert [row.ticket_external_id for group in rollup.groups for row in group.results] == [
        ticket.external_id
    ]


def test_the_guard_is_in_the_record_service_and_not_only_in_the_tool(db_session, ticket):
    """Kills: the check living in the operation's `Call` or in `_record`.

    `record_wrong_result` is called directly by the tool today and by anything
    else tomorrow; AC4's own exercise and the service's public `__init__` export
    it. A guard in the transport layer refuses the MCP path — which is every
    test above — and leaves the service accepting the filing, so the shape of
    the fix matters as much as the refusal.
    """
    set_state(db_session, ticket, TicketState.BLOCKED)
    record = parse_wrong_result(record_values())

    with pytest.raises(ValueError) as excinfo:
        record_wrong_result(db_session, record, ticket=ticket, run_id="run_test")

    assert TicketState.BLOCKED.value in str(excinfo.value)
    assert db_session.exec(select(WrongResult)).all() == []


def test_a_done_ticket_that_never_landed_is_still_accepted(db_session, ticket):
    """Kills: a guard widened past `Ticket.state` to landing or to a settlement.

    `out_of_scope` forecloses this explicitly. A `done` ticket that has not
    landed is still one the pipeline reported complete, which is exactly the
    case this instrument records, so widening the test would refuse the filings
    the ticket is for — a refusal that would look like extra rigour and would
    make AC3's three real filings unfilable.
    """
    assert not ticket.landed_sha, "the fixture landed, so this test no longer tests anything"
    ticket.resolved_at = utcnow()
    db_session.add(ticket)
    db_session.commit()

    answer = file_wrong_result(db_session, ticket)

    assert answer["ok"] is True
    assert len(results(db_session)) == 1
