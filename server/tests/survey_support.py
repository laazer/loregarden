"""Shared setup for the reference-survey tests: a seeded workspace with a ticket
tree to land findings on, a carrier parent, and a running pass over a real tree."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.survey_enums import (
    LicenceBasis,
    LicenceKind,
    LicenceUse,
    SurveyEpistemic,
    SurveyEvidenceStance,
    SurveyFindingClaim,
    SurveyFindingStatus,
    SurveyPassMode,
    SurveyPassOutcome,
    SurveyPassStatus,
    SurveyReadState,
    SurveySourceKind,
    SurveySourceStatus,
    SurveyTicketAction,
    SurveyTopic,
    SurveyUnknownStatus,
)
from loregarden.models.domain.survey_tables import (
    SurveyCoverage,
    SurveyDiscovery,
    SurveyEvidence,
    SurveyFinding,
    SurveyFindingEvidence,
    SurveyLegacySection,
    SurveyPass,
    SurveyPassRead,
    SurveyPassTicket,
    SurveySource,
    SurveySourceWorkspace,
    SurveyUnknown,
    SurveyUnknownEvidence,
)
from loregarden.services.reference_survey.coverage import map_tree
from loregarden.services.reference_survey.passes import store_map
from loregarden.services.seed import seed_database
from loregarden.services.tickets.ticket_tags import serialize_tags
from sqlmodel import Session, col, select
from tests.factories import make_ticket

MIT_TEXT = """MIT License

Copyright (c) 2026 Someone

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.
"""


@dataclass
class SurveyWorld:
    workspace_id: str
    workspace_slug: str
    milestone_id: str
    feature_id: str
    feature_ext: str
    carrier_parent_id: str


def build_world(session: Session) -> SurveyWorld:
    seed_database(session)
    ws = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    milestone = make_ticket(
        session, workspace_id=ws.id, external_id="lg-survey-m-1", title="Survey milestone",
        work_item_type=WorkItemType.MILESTONE,
    )  # fmt: skip
    # No criteria to start with: the survey suites assert the COUNT a landed
    # finding leaves on this ticket (appended -> 1, split -> 2), so the factory's
    # runnable-by-default criterion would shift every one of those oracles. These
    # tickets are never dispatched here, so the start hold does not reach them.
    feature = make_ticket(
        session, workspace_id=ws.id, external_id="lg-survey-f-2", title="Typed reference sources",
        work_item_type=WorkItemType.FEATURE, parent_ticket_id=milestone.id,
        acceptance_criteria=[],
    )  # fmt: skip
    carrier = make_ticket(
        session, workspace_id=ws.id, external_id="lg-survey-f-3", title="Survey passes",
        work_item_type=WorkItemType.FEATURE, parent_ticket_id=milestone.id,
    )  # fmt: skip
    carrier.tags_json = serialize_tags(["reference-survey-carrier"])
    session.add(carrier)
    session.commit()
    return SurveyWorld(ws.id, ws.slug, milestone.id, feature.id, feature.external_id, carrier.id)


def write_tree(root: Path, files: dict[str, str]) -> Path:
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    return root


def serve(session: Session, source: SurveySource, workspace_id: str, question: str = "q") -> None:
    """Make `source` answer `workspace_id`'s backlog."""
    session.add(
        SurveySourceWorkspace(source_id=source.id, workspace_id=workspace_id, question=question)
    )
    session.commit()


def second_workspace(session: Session, world: SurveyWorld, slug: str = "blobert") -> Workspace:
    """Another workspace with the same workflow, so tickets can be created in it."""
    home = session.get(Workspace, world.workspace_id)
    other = Workspace(
        slug=slug,
        name=slug,
        repo_path=home.repo_path,
        workflow_template_id=home.workflow_template_id,
    )
    session.add(other)
    session.commit()
    session.refresh(other)
    return other


def running_pass(
    session: Session, world: SurveyWorld, tree: Path, *, url: str = "https://github.com/acme/widget"
) -> tuple[SurveySource, SurveyPass]:
    """An admitted MIT source with its map stored and one dispatched pass."""
    source = SurveySource(
        workspace_id=world.workspace_id, kind=SurveySourceKind.REPO, url=url, name="widget",
        question="How do they gate?", queued_reason="test", status=SurveySourceStatus.ACTIVE,
        licence_kind=LicenceKind.OPEN, licence_basis=LicenceBasis.FILE_AT_COMMIT, licence_use=LicenceUse.FULL,
        licence_name="MIT", licence_constraint="MIT: permissive.", pinned_commit="abc1234def",
    )  # fmt: skip
    session.add(source)
    session.commit()
    serve(session, source, world.workspace_id)
    store_map(session, source, map_tree(tree), "abc1234def")
    survey_pass = SurveyPass(
        source_id=source.id, ordinal=1, mode=SurveyPassMode.INITIAL, question=source.question,
        status=SurveyPassStatus.DISPATCHED,
    )  # fmt: skip
    session.add(survey_pass)
    session.commit()
    session.refresh(source)
    session.refresh(survey_pass)
    return source, survey_pass


@dataclass
class PopulatedSource:
    """A source with a row in every one of `SurveySource`'s twelve child tables,
    plus the rows a delete must leave alone.

    Built for `test_reference_library_delete.py`: a delete test over a source
    that only has passes proves nothing about the order the other eleven tables
    have to go in. Two rows here are the ones a careless cascade trips over and
    are therefore not optional — a finding superseded through `replaced_by_id`
    (a self-referencing foreign key inside `survey_findings`) and an unknown
    carrying `resolving_evidence_id` (a forward reference from `survey_unknowns`
    into `survey_evidence`, which a naive "evidence last" order breaks).
    """

    source: SurveySource
    #: Finished passes, oldest first. `reading_pass` is not among them.
    passes: list[SurveyPass]
    #: A DISPATCHED pass, when the source was built reading; None otherwise.
    reading_pass: SurveyPass | None
    coverage: list[SurveyCoverage]
    #: [supporting, resolving] — the second settles `unknowns[1]`.
    evidence: list[SurveyEvidence]
    #: [superseded, superseding] — the first points at the second through
    #: `replaced_by_id`, so deleting findings in id order raises an FK error.
    findings: list[SurveyFinding]
    #: [open, resolved] — the second carries `resolving_evidence_id`.
    unknowns: list[SurveyUnknown]
    #: The open ticket a pass appended to, and the carrier ticket of pass 1.
    tickets: list[Ticket]
    #: Rows that survive the delete: the run that found the source, the legacy
    #: section a pass was parsed from, and the initiative following it.
    discovery: SurveyDiscovery
    legacy_section: SurveyLegacySection
    initiative: Ticket
    #: The pending admission card, when built with one; None otherwise.
    card: Approval | None
    #: What `LibraryRow` should report for it (criterion 7).
    counts: dict[str, int]


#: The legacy reference `populated_source` leaves unmatched, so a test can tell
#: `LibraryRow.tickets` (resolved ids only) from the references a delete destroys.
UNMATCHED_LEGACY_REF = "267"


def _surrounding_rows(
    session: Session, world: SurveyWorld, name: str, *, pending_card: bool
) -> tuple[SurveyDiscovery, SurveyLegacySection, Approval | None]:
    """The three rows a source points *at*, all of which survive its delete."""
    discovery = SurveyDiscovery(
        workspace_id=world.workspace_id, topic=SurveyTopic.SIMILAR_TOOLS, focus="gating", wanted=5
    )
    section = SurveyLegacySection(
        origin=f"scratch/{name}.md", ordinal=1, heading="PASS 1", body="read the gate",
        sha256="f" * 64,
    )  # fmt: skip
    card = (
        Approval(
            workspace_id=world.workspace_id,
            kind=ApprovalKind.HUMAN_ACTION,
            title=f"Admit {name}",
            status=ApprovalStatus.PENDING,
        )  # fmt: skip
        if pending_card
        else None
    )
    session.add_all([discovery, section] + ([card] if card else []))
    session.commit()
    return discovery, section, card


def _two_finished_passes(
    session: Session, world: SurveyWorld, source: SurveySource, section: SurveyLegacySection
) -> tuple[SurveyPass, SurveyPass, Ticket]:
    """Passes 1 and 2, and pass 1's carrier ticket."""
    carrier = make_ticket(
        session, workspace_id=world.workspace_id, external_id=f"lg-{source.name}-carrier",
        title=f"Survey pass 1 of {source.name}", work_item_type=WorkItemType.TASK,
        parent_ticket_id=world.carrier_parent_id, state=TicketState.DONE,
    )  # fmt: skip
    first = SurveyPass(
        source_id=source.id, ordinal=1, mode=SurveyPassMode.INITIAL, question=source.question,
        status=SurveyPassStatus.FINISHED, outcome=SurveyPassOutcome.PARTIAL,
        outcome_note="read the gate", carrier_ticket_id=carrier.id, legacy_section_id=section.id,
        legacy_text="PASS 1: read the gate", dispatched_at=utcnow(), finished_at=utcnow(),
    )  # fmt: skip
    second = SurveyPass(
        source_id=source.id, ordinal=2, mode=SurveyPassMode.CONTINUATION, question=source.question,
        status=SurveyPassStatus.FINISHED, outcome=SurveyPassOutcome.ANSWERED, outcome_note="done",
        dispatched_at=utcnow(), finished_at=utcnow(),
    )  # fmt: skip
    session.add_all([first, second])
    session.commit()
    return first, second, carrier


def _recorded_rows(
    session: Session, source: SurveySource, first: SurveyPass, second: SurveyPass
) -> tuple[list[SurveyEvidence], list[SurveyFinding], list[SurveyUnknown]]:
    """Evidence, findings and unknowns, with the two pointers that decide the
    delete's order: a finding's `replaced_by_id` and an unknown's
    `resolving_evidence_id`. Their link tables go in here too."""
    supporting = SurveyEvidence(
        source_id=source.id, pass_id=first.id, epistemic=SurveyEpistemic.OBSERVED,
        operation="read gate.py", result="the gate refuses on a scan",
        authority="the file at abc1234",
    )  # fmt: skip
    resolving = SurveyEvidence(
        source_id=source.id, pass_id=second.id, epistemic=SurveyEpistemic.OBSERVED,
        operation="read CONTRIBUTING.md", result="they answer the question",
        authority="their docs",
    )  # fmt: skip
    session.add_all([supporting, resolving])
    session.commit()

    superseding = SurveyFinding(
        source_id=source.id, pass_id=second.id, claim=SurveyFindingClaim.ASSERTION,
        epistemic=SurveyEpistemic.OBSERVED, statement="They refuse from a scan, not the FK error.",
        status=SurveyFindingStatus.ACTIVE,
    )  # fmt: skip
    session.add(superseding)
    session.commit()
    superseded = SurveyFinding(
        source_id=source.id, pass_id=first.id, claim=SurveyFindingClaim.ASSERTION,
        epistemic=SurveyEpistemic.INFERRED, statement="They probably catch the FK error.",
        status=SurveyFindingStatus.RETRACTED, retracted_reason="read the code",
        replaced_by_id=superseding.id, retracted_at=utcnow(),
    )  # fmt: skip
    session.add(superseded)
    session.commit()

    open_unknown = SurveyUnknown(
        source_id=source.id, opened_by_pass_id=first.id,
        question="Does the gate run on a worktree?", authority_required="a run on their CI",
        status=SurveyUnknownStatus.OPEN,
    )  # fmt: skip
    resolved_unknown = SurveyUnknown(
        source_id=source.id, opened_by_pass_id=first.id,
        question="Do they document the order?", authority_required="their docs",
        status=SurveyUnknownStatus.RESOLVED, resolution="They do, in CONTRIBUTING.md.",
        resolving_evidence_id=resolving.id, revision=2,
    )  # fmt: skip
    session.add_all([open_unknown, resolved_unknown])
    session.commit()

    session.add_all(
        [
            SurveyFindingEvidence(finding_id=superseding.id, evidence_id=resolving.id),
            SurveyFindingEvidence(finding_id=superseded.id, evidence_id=supporting.id),
            SurveyUnknownEvidence(
                unknown_id=open_unknown.id,
                evidence_id=supporting.id,
                stance=SurveyEvidenceStance.CONTRADICTING,
            ),  # fmt: skip
            SurveyUnknownEvidence(
                unknown_id=resolved_unknown.id,
                evidence_id=resolving.id,
                stance=SurveyEvidenceStance.SUPPORTING,
            ),  # fmt: skip
        ]
    )
    session.commit()
    return (
        [supporting, resolving],
        [superseded, superseding],
        [open_unknown, resolved_unknown],
    )


def _landed_tickets(
    session: Session,
    world: SurveyWorld,
    source: SurveySource,
    passes: tuple[SurveyPass, SurveyPass],
    carrier: Ticket,
    finding: SurveyFinding,
) -> Ticket:
    """A resolved ticket, the carrier, and one legacy reference that matched no
    ticket — so `LibraryRow.tickets` and the references a delete destroys are
    different numbers, which is what criterion 9's copy rule turns on."""
    first, second = passes
    landed = make_ticket(
        session, workspace_id=world.workspace_id, external_id=f"lg-{source.name}-landed",
        title=f"What {source.name} says about gating", work_item_type=WorkItemType.CAPABILITY,
        parent_ticket_id=world.feature_id, state=TicketState.BACKLOG,
        description="Carries the finding.",
    )  # fmt: skip
    session.add_all(
        [
            SurveyPassTicket(
                pass_id=second.id,
                ticket_id=landed.id,
                action=SurveyTicketAction.APPENDED,
                finding_id=finding.id,
                criteria_added=2,
                verified=True,
            ),  # fmt: skip
            SurveyPassTicket(
                pass_id=first.id, ticket_id=carrier.id, action=SurveyTicketAction.CREATED
            ),
            SurveyPassTicket(
                pass_id=first.id,
                ticket_id=None,
                action=SurveyTicketAction.MENTIONED,
                legacy_ref=UNMATCHED_LEGACY_REF,
            ),  # fmt: skip
        ]
    )
    session.commit()
    return landed


def populated_source(
    session: Session,
    world: SurveyWorld,
    tree: Path,
    *,
    url: str = "https://github.com/acme/widget",
    name: str = "widget",
    reading: bool = False,
    pending_card: bool = False,
    link_initiative: bool = True,
) -> PopulatedSource:
    """Fill every child table of one source, and the tables around it.

    `reading` adds a DISPATCHED pass, which is what `delete_source` refuses on.
    `pending_card` gives the source a PENDING admission card to withdraw.
    `link_initiative` links an initiative, which is what puts rows in
    `survey_source_initiatives` and `survey_initiative_members`; pass False to
    build a source whose delete has no memberships to release.
    """
    # Imported here rather than at module scope: `initiatives` pulls in the
    # ticket-rollup chain, and this builder is the only user of it.
    from loregarden.services.reference_survey.initiatives import link_initiative as _link

    discovery, section, card = _surrounding_rows(session, world, name, pending_card=pending_card)
    source = SurveySource(
        workspace_id=world.workspace_id, kind=SurveySourceKind.REPO, url=url, name=name,
        question="How do they gate?", queued_reason="test", status=SurveySourceStatus.DONE,
        licence_kind=LicenceKind.OPEN, licence_basis=LicenceBasis.FILE_AT_COMMIT,
        licence_use=LicenceUse.FULL, licence_name="MIT", licence_constraint="MIT: permissive.",
        pinned_commit="abc1234def", discovery_id=discovery.id,
        approval_id=card.id if card else None,
    )  # fmt: skip
    session.add(source)
    session.commit()

    serve(session, source, world.workspace_id)
    store_map(session, source, map_tree(tree), "abc1234def")
    coverage = list(
        session.exec(
            select(SurveyCoverage)
            .where(SurveyCoverage.source_id == source.id)
            .order_by(col(SurveyCoverage.path))
        ).all()
    )
    assert coverage, "populated_source needs a tree with files in it"

    first, second, carrier = _two_finished_passes(session, world, source, section)
    for row in coverage:
        session.add(
            SurveyPassRead(
                pass_id=first.id,
                coverage_id=row.id,
                state=SurveyReadState.READ,
                files_read=row.file_count or 1,
                note="read in full",
            )  # fmt: skip
        )
    session.commit()

    evidence, findings, unknowns = _recorded_rows(session, source, first, second)
    landed = _landed_tickets(session, world, source, (first, second), carrier, findings[1])

    initiative = make_ticket(
        session, workspace_id=None, external_id=f"init-{name}-1", title=f"Follow {name}",
        work_item_type=WorkItemType.INITIATIVE,
    )  # fmt: skip
    if link_initiative:
        _link(session, source.id, initiative.id, actor="operator")

    reading_pass = None
    if reading:
        reading_pass = SurveyPass(
            source_id=source.id, ordinal=3, mode=SurveyPassMode.CONTINUATION,
            question=source.question, status=SurveyPassStatus.DISPATCHED,
            carrier_ticket_id=carrier.id, dispatched_at=utcnow(),
        )  # fmt: skip
        session.add(reading_pass)
        session.commit()
        session.refresh(reading_pass)

    session.refresh(source)
    return PopulatedSource(
        source=source,
        passes=[first, second],
        reading_pass=reading_pass,
        coverage=coverage,
        evidence=evidence,
        findings=findings,
        unknowns=unknowns,
        tickets=[landed, carrier],
        discovery=discovery,
        legacy_section=section,
        initiative=initiative,
        card=card,
        counts={
            "passes": 3 if reading else 2,
            "tickets": 2,
            "unresolved_refs": 1,
            "open_unknowns": 1,
            "unknowns": 2,
            "findings": 2,
            "coverage_entries": len(coverage),
        },
    )
