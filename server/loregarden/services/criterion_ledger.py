"""Each acceptance criterion of a ticket, settled met, delegated or a person's (`criterion_tables`).

The writers are here, and so is the question the gate check asks: which of
this ticket's current criteria are not answered for? A settlement names the
criterion by its stable id and records the text it proved, so a settlement
counts while its criterion still has that id and that text. A reworded
criterion is unsettled until it is proven again.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum

from loregarden.models.domain import (
    Artifact,
    CriterionDisposition,
    CriterionSettlement,
    PersonJudgment,
    Ticket,
    TicketState,
    utcnow,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.criterion_ids import criteria_with_ids, load_ids
from loregarden.services.evidence import ARTIFACT_KIND
from loregarden.services.person_judgment import fact_problem, reason_problem
from pydantic import TypeAdapter
from sqlmodel import Session, col, select

_TEST_IDS = TypeAdapter(list[str])


class GapKind(StrEnum):
    """Why a criterion is not answered for."""

    #: No settlement carries its current text.
    UNSETTLED = "unsettled"
    #: Settled met by tests, and a rerun at HEAD did not pass them.
    TESTS_FAILED = "tests_failed"
    #: Settled met by evidence captured at another commit.
    EVIDENCE_STALE = "evidence_stale"
    #: Delegated to a ticket that no longer carries its text.
    DELEGATE_LOST_IT = "delegate_lost_it"
    #: Delegated to a ticket that was closed without doing it.
    DELEGATE_DROPPED = "delegate_dropped"


@dataclass(frozen=True)
class CriterionGap:
    criterion: str
    kind: GapKind
    detail: str = ""

    def line(self) -> str:
        detail = f" — {self.detail}" if self.detail else ""
        return f"- [{self.kind.value}] {self.criterion}{detail}"


def unanswered_list(ticket: Ticket, gaps: list[CriterionGap]) -> str:
    """ "N acceptance criteria of <ticket> are not answered for:" and one line per gap.

    The words the gate's brief and the settling stage's refused pass share, so an
    agent told either way reads the same list.
    """
    listed = "\n".join(gap.line() for gap in gaps)
    return (
        f"{len(gaps)} acceptance criteria of {ticket.external_id} are not answered for:\n\n{listed}"
    )


def test_ids(settlement: CriterionSettlement) -> list[str]:
    return _TEST_IDS.validate_json(settlement.tests_json or "[]")


def current_criteria(ticket: Ticket) -> list[tuple[str, str]]:
    """``(id, text)`` for each of the ticket's criteria, in order.

    Read after a query has autoflushed the ticket, so the guard has given any
    criterion written in this transaction its id.
    """
    return criteria_with_ids(
        load_criteria(ticket.acceptance_criteria_json), load_ids(ticket.criterion_ids_json)
    )


def settlements_of(session: Session, ticket: Ticket) -> dict[str, CriterionSettlement]:
    """The settlements answering for the ticket's current criteria, by criterion text.

    One answers while its criterion has its id and the text it proved.
    """
    rows = session.exec(
        select(CriterionSettlement).where(CriterionSettlement.ticket_id == ticket.id)
    ).all()
    by_id = {row.criterion_id: row for row in rows if row.criterion_id}
    answering = {}
    for cid, text in current_criteria(ticket):
        row = by_id.get(cid)
        if row is not None and row.criterion == text:
            answering[text] = row
    return answering


def proofs_of_earlier_wordings(session: Session, ticket: Ticket) -> dict[str, str]:
    """Current criterion text -> the wording its last proof was for, for each
    criterion reworded since it was proven.

    The proof still names the criterion's id, but not its words, so it answers
    for nothing (`settlements_of`); this says what it was, so a reader is told
    "reworded since proven" rather than shown a bare "no proof".
    """
    rows = session.exec(
        select(CriterionSettlement).where(CriterionSettlement.ticket_id == ticket.id)
    ).all()
    by_id = {row.criterion_id: row for row in rows if row.criterion_id}
    earlier = {}
    for cid, text in current_criteria(ticket):
        row = by_id.get(cid)
        if row is not None and row.criterion != text:
            earlier[text] = row.criterion
    return earlier


def unsettled(session: Session, ticket: Ticket) -> list[str]:
    """The ticket's current criteria with no settlement, in the ticket's order."""
    settled = settlements_of(session, ticket)
    return [c for c in load_criteria(ticket.acceptance_criteria_json) if c not in settled]


def _current_criterion(ticket: Ticket, criterion: str) -> str:
    text = criterion.strip()
    if text not in load_criteria(ticket.acceptance_criteria_json):
        raise ValueError(
            f"{ticket.external_id} has no acceptance criterion worded exactly "
            f"{text!r}. Settle a criterion by its exact current text."
        )
    return text


def _upsert(session: Session, ticket: Ticket, criterion: str) -> CriterionSettlement:
    """The ticket's settlement row for ``criterion``, now keyed by its id and text.

    Found by its text (the same words are the same claim, even for a criterion
    removed and written again), else by its id (a stale proof of an earlier
    wording is replaced). Text is unique per ticket, so at most one row each.
    """
    rows = session.exec(
        select(CriterionSettlement).where(CriterionSettlement.ticket_id == ticket.id)
    ).all()
    cid = next(i for i, text in current_criteria(ticket) if text == criterion)
    by_text = next((r for r in rows if r.criterion == criterion), None)
    by_id = next((r for r in rows if r.criterion_id == cid), None)
    if by_text is not None and by_id is not None and by_id is not by_text:
        # The id's proof of an earlier wording is superseded by the row for these words.
        session.delete(by_id)
    row = by_text or by_id
    if row is None:
        row = CriterionSettlement(ticket_id=ticket.id, disposition=CriterionDisposition.MET)
    row.criterion_id = cid
    row.criterion = criterion
    return row


def settle_met(
    session: Session,
    ticket: Ticket,
    criterion: str,
    *,
    tests: list[str],
    evidence_artifact_id: str | None,
    commit_sha: str,
    settled_by: str,
    reason: str,
) -> CriterionSettlement:
    """Record ``criterion`` met by ``tests`` or by an evidence artifact. Commits.

    Tests are the floor: the gate check reruns them at HEAD. Evidence without a
    test is for a criterion only a real surface can show (an HTTP response, a
    screenshot), and it must name an evidence artifact of this ticket.
    """
    text = _current_criterion(ticket, criterion)
    tests = [t.strip() for t in tests if t.strip()]
    if not tests and not evidence_artifact_id:
        raise ValueError("met needs the tests that prove it, or an evidence artifact")
    if evidence_artifact_id:
        artifact = session.get(Artifact, evidence_artifact_id)
        if artifact is None or artifact.ticket_id != ticket.id or artifact.kind != ARTIFACT_KIND:
            raise ValueError(f"{evidence_artifact_id} is not an evidence artifact of this ticket")
    if not reason.strip():
        raise ValueError("A reason is required: say how the tests or evidence prove it.")
    row = _upsert(session, ticket, text)
    row.disposition = CriterionDisposition.MET
    row.tests_json = json.dumps(tests)
    row.evidence_artifact_id = evidence_artifact_id
    row.commit_sha = commit_sha
    row.delegated_to_ticket_id = None
    row.by_split = False
    row.judges = None
    row.person_ask = ""
    row.settled_by = settled_by
    row.settled_at = utcnow()
    row.reason = reason.strip()
    session.add(row)
    session.commit()
    return row


def waive(session: Session, ticket: Ticket, criterion: str, *, by: str, reason: str) -> None:
    """Record ``criterion`` waived by a close that delivered the work elsewhere.

    Not committed: `ticket_state_service.choose` writes it beside the close it
    belongs to, and the caller's commit records both or neither.
    """
    if not reason.strip():
        raise ValueError("A waiver needs a reason: where the work was delivered.")
    row = _upsert(session, ticket, _current_criterion(ticket, criterion))
    row.disposition = CriterionDisposition.WAIVED
    row.tests_json = "[]"
    row.evidence_artifact_id = None
    row.commit_sha = ""
    row.delegated_to_ticket_id = None
    row.by_split = False
    row.judges = None
    row.person_ask = ""
    row.settled_by = by
    row.settled_at = utcnow()
    row.reason = reason.strip()
    session.add(row)


def settle_person(
    session: Session,
    ticket: Ticket,
    criterion: str,
    *,
    judges: PersonJudgment,
    ask: str,
    commit_sha: str,
    settled_by: str,
    reason: str,
) -> CriterionSettlement:
    """Record ``criterion`` as the judgment of the person at the human gate. Commits.

    ``ask`` is the question they are shown, so it carries the wording check
    rather than the criterion, which may mix a judgment with constants only an
    agent reads. The caller has checked that a human gate is still ahead.
    """
    text = _current_criterion(ticket, criterion)
    if not ask.strip():
        raise ValueError("person needs ask: the question the person answers at the gate")
    problem = fact_problem(ask)
    if problem:
        raise ValueError(
            f"{problem}. Prove that part with a test and ask the person only for the judgment; "
            "when nothing else is left, the criterion is met, not a person's"
        )
    problem = reason_problem(reason)
    if problem:
        raise ValueError(f"reason: {problem}")
    row = _upsert(session, ticket, text)
    row.disposition = CriterionDisposition.PERSON
    row.tests_json = "[]"
    row.evidence_artifact_id = None
    row.commit_sha = commit_sha
    row.delegated_to_ticket_id = None
    row.by_split = False
    row.judges = judges
    row.person_ask = ask.strip()
    row.settled_by = settled_by
    row.settled_at = utcnow()
    row.reason = reason.strip()
    session.add(row)
    session.commit()
    return row


def record_delegation(
    session: Session,
    ticket: Ticket,
    criterion: str,
    *,
    target: Ticket,
    settled_by: str,
    reason: str,
    by_split: bool = False,
) -> CriterionSettlement:
    """Record ``criterion`` handed to ``target``. Does not commit.

    The caller has already given ``target`` the criterion's exact text; this
    refuses a target that does not carry it, because a delegation the target
    does not know about is a criterion nobody owns.
    """
    text = _current_criterion(ticket, criterion)
    if target.id == ticket.id:
        raise ValueError("A criterion cannot be delegated to its own ticket")
    if text not in load_criteria(target.acceptance_criteria_json):
        raise ValueError(f"{target.external_id} does not carry {text!r} as a criterion")
    if target.state in CLOSED_TICKET_STATES and target.state is not TicketState.DONE:
        raise ValueError(f"{target.external_id} is closed {target.state.value}; it will not do it")
    if not reason.strip():
        raise ValueError("A reason is required: say why this is another ticket's work.")
    row = _upsert(session, ticket, text)
    row.disposition = CriterionDisposition.DELEGATED
    row.tests_json = "[]"
    row.evidence_artifact_id = None
    row.commit_sha = ""
    row.delegated_to_ticket_id = target.id
    row.by_split = by_split
    row.judges = None
    row.person_ask = ""
    row.settled_by = settled_by
    row.settled_at = utcnow()
    row.reason = reason.strip()
    session.add(row)
    return row


def was_split_into(session: Session, ticket: Ticket, criterion: str) -> bool:
    """Whether ``criterion`` reached ``ticket`` by a split: a second failure is a person's."""
    return (
        session.exec(
            select(CriterionSettlement.id).where(
                CriterionSettlement.delegated_to_ticket_id == ticket.id,
                CriterionSettlement.criterion == criterion,
                col(CriterionSettlement.by_split).is_(True),
            )
        ).first()
        is not None
    )


def delegation_gaps(session: Session, ticket: Ticket) -> list[CriterionGap]:
    """Delegated criteria whose target lost the text or was closed without doing it."""
    gaps: list[CriterionGap] = []
    for text, row in settlements_of(session, ticket).items():
        if row.disposition is not CriterionDisposition.DELEGATED:
            continue
        target = (
            session.get(Ticket, row.delegated_to_ticket_id) if row.delegated_to_ticket_id else None
        )
        if target is None or text not in load_criteria(target.acceptance_criteria_json):
            name = target.external_id if target else "a missing ticket"
            gaps.append(
                CriterionGap(text, GapKind.DELEGATE_LOST_IT, f"{name} no longer carries it")
            )
        elif target.state in CLOSED_TICKET_STATES and target.state is not TicketState.DONE:
            gaps.append(
                CriterionGap(
                    text,
                    GapKind.DELEGATE_DROPPED,
                    f"{target.external_id} closed {target.state.value}",
                )
            )
    return gaps
