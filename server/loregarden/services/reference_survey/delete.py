"""Removing a source from the reference library, with its sixteen child tables.

`SurveySource` is the parent of sixteen child tables and not one of them is
`ON DELETE CASCADE`, while SQLite's foreign-key check is enforced here. So this
is a service operation whose entire content is an *order*, and the order lives
in exactly one function:

    0.  load the source, and refuse before writing anything if a pass of it is
        being read now (`SourceIsReading`)
    1.  NULL the pointers into rows this delete destroys, from inside the source
        and from outside it: `survey_findings.replaced_by_id` and
        `survey_unknowns.resolving_evidence_id`
    2.  survey_pass_tickets, survey_finding_evidence, survey_unknown_evidence
    3.  survey_pass_reads
    4.  survey_unknowns
    5.  survey_findings
    6.  survey_evidence
    7.  survey_coverage
    8.  survey_passes
    9.  survey_source_workspaces, survey_source_areas and survey_source_research
        — the rows that only tie the source to something else — plus the
        research backlinks (`survey_research_candidates.source_id`,
        `survey_capability_claims.source_id`), which are NULLed rather than
        deleted: a candidate belongs to its research question and a claim to a
        URL, both of which outlive the library source. Then one commit for
        phases 1-9
    10. survey_source_initiatives, through `initiatives.unlink_initiative`, which
        owns `survey_initiative_members` too and commits as it goes
    11. the pending admission card, withdrawn through `inbox.close_cards`
    12. the `survey_sources` row

`session.flush()` runs between phases because calling `session.delete()` in the
right Python order does *not* produce that SQL order: the SQLAlchemy unit of
work sorts its own flush by table dependency, and
`services/studio_service.delete_agent` documents the same trap on
`studio_agents`. One table per flush is what makes the Python order the SQL
order.

The refusal is decided by a scan (`passes.dispatched_pass`), never by catching
the database's own integrity error — an `IntegrityError` names a child table as
the blocker, which is a refusal the operator can never clear. This follows
`DELETE /api/studio/agents/{slug}` (`services/studio_agent_references.py`).

What survives, so nobody adds it to the order later: every `Ticket` the passes
wrote (the carrier ticket included) and the learnings recorded on them, the
`survey_discoveries` run that found the source, any `survey_legacy_sections`
row a deleted pass was parsed from, and an `initiative_members` row another
source or a person also added. The schema is not migrated and no cascade is
added: SQLite cannot `ALTER` a constraint, and a cascade would move the order
into the schema, where neither the initiative release nor the card withdrawal
can live.

The delete is deliberately **not** one transaction. `unlink_initiative` commits
per membership, three modules deep through `remove_member` into
`reconcile_lineage`, so a `commit=False` seam there is 9+ call sites. Instead
the phase order makes the only visible partial state "a source that reads as
emptier than it was" — self-evidently mid-delete, and completed by re-running
the delete, because phase 10 is driven off whatever link rows remain. The
reverse ordering is the deceptive one: releasing the links first leaves a source
with its data intact and its memberships silently gone.
"""

from __future__ import annotations

from datetime import datetime

from loregarden.core.timestamps import as_utc, iso_utc
from loregarden.models.domain import Approval, Ticket
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.survey_area_tables import SurveySourceArea
from loregarden.models.domain.survey_research_tables import (
    SurveyCapabilityClaim,
    SurveyResearchCandidate,
    SurveySourceResearch,
)
from loregarden.models.domain.survey_tables import (
    SurveyCoverage,
    SurveyEvidence,
    SurveyFinding,
    SurveyFindingEvidence,
    SurveyPass,
    SurveyPassRead,
    SurveyPassTicket,
    SurveySource,
    SurveySourceInitiative,
    SurveySourceWorkspace,
    SurveyUnknown,
    SurveyUnknownEvidence,
)
from loregarden.services.reference_survey import initiatives as initiatives_module
from loregarden.services.reference_survey.errors import SurveyError, SurveyNotFound
from loregarden.services.reference_survey.inbox import close_cards
from loregarden.services.reference_survey.passes import dispatched_pass
from pydantic import BaseModel
from sqlmodel import Session, col, select

#: Every table this delete empties for the source. `test_reference_library_delete`
#: reflects SQLAlchemy's metadata for the transitive closure of tables
#: referencing `survey_sources` and fails naming any table missing from here, so
#: a future child table fails a named test instead of raising a foreign-key
#: error in production.
#:
#: `survey_discoveries` and `survey_legacy_sections` are deliberately absent:
#: `survey_sources` and `survey_passes` point *at* those rows.
DELETED_TABLES: tuple[str, ...] = (
    "survey_source_workspaces",
    "survey_source_initiatives",
    "survey_initiative_members",
    "survey_passes",
    "survey_coverage",
    "survey_evidence",
    "survey_findings",
    "survey_unknowns",
    "survey_pass_reads",
    "survey_pass_tickets",
    "survey_finding_evidence",
    "survey_unknown_evidence",
    "survey_source_areas",
    "survey_source_research",
    # Emptied of *this source* by NULLing the backlink, not by destroying the
    # row: both outlive the library source they happened to point at.
    "survey_research_candidates",
    "survey_capability_claims",
)

#: Why the card is withdrawn, stored on the approval the way a person's own
#: reason is. Nobody judged the source's merit; the cause went away.
CARD_WITHDRAWN_REASON = "The source was deleted from the reference library."


class SourceIsReading(SurveyError):
    """A pass of the source is dispatched, so the delete is refused.

    Carries the pass itself, not just a sentence: the route reports its ordinal,
    its carrier ticket and how long it has been dispatched, so the operator can
    tell "wait for this to finish" from "this has been stuck since Tuesday".
    """

    def __init__(self, message: str, reading_pass: SurveyPass, detail: dict) -> None:
        super().__init__(message)
        self.reading_pass = reading_pass
        #: The structured half of the 409, exactly as the client reads it.
        self.reading_pass_detail = detail


class DeleteResult(BaseModel):
    """What the delete destroyed, for the toast that names it.

    The same four numbers `LibraryRow` carries, so the warning modal's counts
    and the result the operator is shown cannot disagree.
    """

    passes: int
    findings: int
    unknowns: int
    coverage_entries: int


def _age_in_words(since: datetime | None) -> str:
    """How long ago, in one phrase. Never "None": the age is the diagnosis."""
    if since is None:
        return "an unrecorded length of time"
    # SQLite drops the tzinfo on write, so `dispatched_at` reads back naive
    # while `utcnow` is aware; `as_utc` is how the rest of the tree compares
    # the two without a TypeError.
    seconds = max(0.0, (utcnow() - as_utc(since)).total_seconds())
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        count = int(seconds // size)
        if count:
            return f"{count} {unit}{'s' if count != 1 else ''}"
    return "less than a minute"


def _refuse(session: Session, source: SurveySource, reading: SurveyPass) -> SourceIsReading:
    """One bounded sentence plus the structured half, on the
    `describe_agent_delete_refusal` model.

    `SurveyPass.carrier_ticket_id` is nullable and the survey's own helpers
    build a dispatched pass without one, so the carrier is reported as `None`
    rather than read unguarded — a 500 on the one surface whose whole point is
    being diagnosable is worse than the refusal it replaces.
    """
    carrier = session.get(Ticket, reading.carrier_ticket_id) if reading.carrier_ticket_id else None
    carrier_external_id = carrier.external_id if carrier else None
    age = _age_in_words(reading.dispatched_at)
    name = source.name or source.url
    whose = f"on {carrier_external_id}" if carrier_external_id else "with no carrier ticket"
    sentence = (
        f"Pass {reading.ordinal} of {name} has been dispatched for {age} {whose} and is being "
        "read now, so deleting the source is refused; delete it once that pass finishes."
    )
    detail = {
        "id": reading.id,
        "ordinal": reading.ordinal,
        "carrier_ticket_external_id": carrier_external_id,
        "dispatched_at": iso_utc(reading.dispatched_at),
        "dispatched_age": age,
    }
    return SourceIsReading(sentence, reading, detail)


def _ids(session: Session, model: type, source_id: str) -> list[str]:
    return list(session.exec(select(model.id).where(model.source_id == source_id)).all())


def _clear_inbound_pointers(
    session: Session, finding_ids: list[str], evidence_ids: list[str]
) -> None:
    """Phase 1: NULL every pointer into a row this delete destroys.

    Both columns are nullable foreign keys held by a row that may *survive*:
    `record.py` validates `replaced_by_id` as different-and-active and never
    same-source, so a finding in another source can point at one of ours, and
    `survey_unknowns.resolving_evidence_id` points the same way into our
    evidence. Inside the source the phase order hides both — findings go before
    findings, unknowns before evidence — so a delete can pass a single-source
    test and still raise an `IntegrityError` on real data.
    """
    if finding_ids:
        for finding in session.exec(
            select(SurveyFinding).where(col(SurveyFinding.replaced_by_id).in_(finding_ids))
        ).all():
            finding.replaced_by_id = None
            session.add(finding)
    if evidence_ids:
        for unknown in session.exec(
            select(SurveyUnknown).where(col(SurveyUnknown.resolving_evidence_id).in_(evidence_ids))
        ).all():
            # The pointer goes; the resolution stays. Clearing it must not
            # re-open another source's settled unknown.
            unknown.resolving_evidence_id = None
            session.add(unknown)
    session.flush()


def _delete_all(session: Session, rows) -> None:
    for row in rows:
        session.delete(row)


def _phase(session: Session, *statements) -> None:
    """One flush per phase, which is what makes the Python order the SQL order."""
    for statement in statements:
        _delete_all(session, session.exec(statement).all())
    session.flush()


def _clear_research_backlinks(session: Session, source_id: str) -> None:
    """Phase 9's other half: the two nullable pointers at the source held by
    rows that must survive it.

    A research candidate belongs to the question that proposed it and a
    capability claim to the URL it is about; both record what the research saw,
    which deleting a library source does not undo — the same reason the tickets
    the passes wrote stay. So the backlink goes and the row stays, where
    `survey_source_areas` and `survey_source_research` (the source's own ties)
    go with it.
    """
    for candidate in session.exec(
        select(SurveyResearchCandidate).where(SurveyResearchCandidate.source_id == source_id)
    ).all():
        candidate.source_id = None
        session.add(candidate)
    for claim in session.exec(
        select(SurveyCapabilityClaim).where(SurveyCapabilityClaim.source_id == source_id)
    ).all():
        claim.source_id = None
        session.add(claim)
    session.flush()


def _release_initiatives(session: Session, source_id: str) -> None:
    """Phase 10, through the path that created the memberships.

    `unlink_initiative` clears `survey_initiative_members` and the link row
    itself — two of the sixteen tables — and keeps a membership another source or
    a person also added. It is called once per remaining link row, and the loop
    is driven off what remains, so a delete interrupted here is completed by
    re-running it.
    """
    while True:
        link = session.exec(
            select(SurveySourceInitiative)
            .where(SurveySourceInitiative.source_id == source_id)
            .order_by(col(SurveySourceInitiative.initiative_id))
        ).first()
        if link is None:
            return
        initiatives_module.unlink_initiative(session, source_id, link.initiative_id)


def _withdraw_card(session: Session, source: SurveySource) -> None:
    """Phase 11. `close_cards` filters to PENDING itself, so a card somebody
    already decided keeps their decision rather than being re-stamped."""
    if not source.approval_id:
        return
    card = session.get(Approval, source.approval_id)
    if card is None:
        return
    close_cards(session, [card], reason=CARD_WITHDRAWN_REASON)


def delete_source(session: Session, source_id: str) -> DeleteResult:
    """Remove the source and every row that belongs to it, in the module order.

    Raises `SurveyNotFound` when there is no such source — including the second
    call of a double delete — and `SourceIsReading`, before writing anything,
    when a pass of it is dispatched.
    """
    source = session.get(SurveySource, source_id)
    if source is None:
        raise SurveyNotFound(f"No reference source {source_id!r}")
    reading = dispatched_pass(session, source_id)
    if reading is not None:
        raise _refuse(session, source, reading)

    pass_ids = _ids(session, SurveyPass, source_id)
    coverage_ids = _ids(session, SurveyCoverage, source_id)
    evidence_ids = _ids(session, SurveyEvidence, source_id)
    finding_ids = _ids(session, SurveyFinding, source_id)
    unknown_ids = _ids(session, SurveyUnknown, source_id)
    counts = DeleteResult(
        passes=len(pass_ids),
        findings=len(finding_ids),
        unknowns=len(unknown_ids),
        coverage_entries=len(coverage_ids),
    )

    _clear_inbound_pointers(session, finding_ids, evidence_ids)

    # Phase 2: the join and leaf rows. Each is matched on *either* end, because
    # one evidence row can be cited by two findings and by a row outside the
    # source — a phase written per finding leaves the second join row behind.
    _phase(
        session,
        select(SurveyPassTicket).where(
            col(SurveyPassTicket.pass_id).in_(pass_ids)
            | col(SurveyPassTicket.finding_id).in_(finding_ids)
        ),
        select(SurveyFindingEvidence).where(
            col(SurveyFindingEvidence.finding_id).in_(finding_ids)
            | col(SurveyFindingEvidence.evidence_id).in_(evidence_ids)
        ),
        select(SurveyUnknownEvidence).where(
            col(SurveyUnknownEvidence.unknown_id).in_(unknown_ids)
            | col(SurveyUnknownEvidence.evidence_id).in_(evidence_ids)
        ),
    )
    _phase(
        session,
        select(SurveyPassRead).where(
            col(SurveyPassRead.pass_id).in_(pass_ids)
            | col(SurveyPassRead.coverage_id).in_(coverage_ids)
        ),
    )
    # Unknowns before findings and evidence; evidence before coverage and
    # passes; every one of them matched on `source_id`, which is the whole of
    # what belongs to the source — `SurveyEvidence.pass_id` is nullable, so
    # reaching evidence through the passes misses the rows with no pass.
    _phase(session, select(SurveyUnknown).where(SurveyUnknown.source_id == source_id))
    _phase(session, select(SurveyFinding).where(SurveyFinding.source_id == source_id))
    _phase(session, select(SurveyEvidence).where(SurveyEvidence.source_id == source_id))
    _phase(session, select(SurveyCoverage).where(SurveyCoverage.source_id == source_id))
    _phase(session, select(SurveyPass).where(SurveyPass.source_id == source_id))
    _phase(
        session,
        select(SurveySourceWorkspace).where(SurveySourceWorkspace.source_id == source_id),
        select(SurveySourceArea).where(SurveySourceArea.source_id == source_id),
        select(SurveySourceResearch).where(SurveySourceResearch.source_id == source_id),
    )
    _clear_research_backlinks(session, source_id)
    session.commit()

    _release_initiatives(session, source_id)
    _withdraw_card(session, source)

    session.delete(source)
    session.commit()
    return counts
