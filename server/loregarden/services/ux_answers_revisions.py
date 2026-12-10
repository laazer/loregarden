"""A ticket's newest surface record is the one its readers see.

`latest_ux_answers` ranks `ux_answers` rows by revision, then time. A design
output recorded at revision 0 after the visual lane had amended an earlier one
lost to that amendment, so the design stage's newest answer was never read:
blob-sprite-studio-224's brief re-recorded twice, was held on a revision-3
amendment both times, and was blocked as a stuck rework loop.
`ux_answers.next_ux_revision` is the guard at the writer. This module finds
and repairs rows already in the state.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from loregarden.models.domain import Artifact, ArtifactKind, InvariantReentry, Ticket
from loregarden.services.artifact_write import write_artifact
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, select


@dataclass(frozen=True)
class _Shadowed:
    newest: Artifact
    highest_revision: int


def _revision(artifact: Artifact) -> int:
    return int(json.loads(artifact.content_json or "{}").get("revision", 0))


def _shadowed(session: Session) -> dict[str, _Shadowed]:
    """Tickets whose newest `ux_answers` row carries a lower revision than an
    older one. Among rows sharing the newest `created_at`, the highest revision
    is the newest, as an amendment can share its design output's timestamp."""
    rows: dict[str, list[Artifact]] = defaultdict(list)
    for artifact in session.exec(
        select(Artifact).where(Artifact.kind == ArtifactKind.UX_ANSWERS)
    ).all():
        rows[artifact.ticket_id].append(artifact)
    found: dict[str, _Shadowed] = {}
    for ticket_id, artifacts in rows.items():
        newest = max(artifacts, key=lambda a: (a.created_at, _revision(a)))
        highest = max(_revision(a) for a in artifacts)
        if _revision(newest) < highest:
            found[ticket_id] = _Shadowed(newest=newest, highest_revision=highest)
    return found


def shadowed_design_outputs(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=ticket_id,
            ticket_id=ticket_id,
            entered_at=shadow.newest.created_at,
            detail=(
                f"newest UX record {shadow.newest.id} is revision "
                f"{_revision(shadow.newest)}, below an older record's revision "
                f"{shadow.highest_revision}, so readers see the older one"
            ),
        )
        for ticket_id, shadow in _shadowed(session).items()
    ]


def restore_newest_design_output(session: Session, violations: Sequence[Violation]) -> int:
    """Append the newest record again at one past the highest revision.

    Content is copied verbatim from the row the design stage last wrote; only
    `revision` moves. Artifacts are append-only, so the shadowed rows stay.
    """
    shadowed = _shadowed(session)
    repaired = 0
    for violation in violations:
        shadow = shadowed.get(violation.subject_id)
        ticket = session.get(Ticket, violation.subject_id)
        if shadow is None or ticket is None:
            continue
        content = json.loads(shadow.newest.content_json or "{}")
        content["revision"] = shadow.highest_revision + 1
        write_artifact(
            session,
            ticket,
            Artifact(
                ticket_id=ticket.id,
                kind=ArtifactKind.UX_ANSWERS,
                title=shadow.newest.title,
                content_json=json.dumps(content),
            ),
        )
        repaired += 1
    return repaired


NEWEST_DESIGN_OUTPUT_IS_READ = Invariant(
    name="newest_design_output_is_read",
    ticket="blob-sprite-studio-224",
    statement=(
        "no ticket's newest UX answers record carries a lower revision than an older one, "
        "so the record its readers rank first is the one written last"
    ),
    detect=shadowed_design_outputs,
    repair=restore_newest_design_output,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 9),
    prevented_by=(
        "server/tests/test_ux_answers_design_decisions.py"
        "::test_a_design_output_recorded_after_an_amendment_is_the_one_read"
    ),
)
