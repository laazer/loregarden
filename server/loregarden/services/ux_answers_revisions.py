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
from loregarden.services.ux_answers import raw_revision, stored_body
from sqlmodel import Session, select


@dataclass(frozen=True)
class _Shadowed:
    newest: Artifact
    #: `newest`'s body, already read back as a JSON object. Carried rather than
    #: re-parsed in the repair: a second `json.loads` there is exactly how the
    #: detector and the repair came to disagree about which rows are readable
    #: (lg-carry-product-3228), and holding the parsed body makes the repair's
    #: precondition structural instead of an assumption about its caller.
    newest_body: dict[str, object]
    highest_revision: int


def _newest_stored_row(artifacts: Sequence[Artifact]) -> Artifact:
    """``artifacts``' newest row, ranked `(created_at, raw revision)`.

    NOT `ux_answers.latest_stored_row`'s `(raw revision, created_at)`, and the
    difference is this module's whole subject: the two keys disagreeing is the
    state it detects. Among rows sharing the newest `created_at` the highest
    revision is the newest, as an amendment can share its design output's
    timestamp. The raw-revision READER is shared; this key is not.
    """
    return max(artifacts, key=lambda a: (a.created_at, raw_revision(a)))


def unrepairable_newest_row(artifacts: Sequence[Artifact]) -> Artifact | None:
    """``artifacts``' newest row when this module's repair cannot copy it
    forward, or None when it can.

    The handover boundary, and the only reason it is public.
    `restore_newest_design_output` copies the newest body verbatim and moves
    only `revision`, so a body that is not a JSON object is not repairable
    here; `_shadowed` drops those tickets rather than report a violation the
    repair would raise on. `ux_answers_readability` asks the same question
    through this function and reports exactly that set, so a ticket cannot fall
    out of both invariants — the exclusion is a handover, not a skip.
    """
    newest = _newest_stored_row(artifacts)
    return newest if stored_body(newest) is None else None


def _shadowed(session: Session) -> dict[str, _Shadowed]:
    """Tickets whose newest `ux_answers` row carries a lower revision than an
    older one, excluding those whose newest row the repair cannot read back.
    """
    rows: dict[str, list[Artifact]] = defaultdict(list)
    for artifact in session.exec(
        select(Artifact).where(Artifact.kind == ArtifactKind.UX_ANSWERS)
    ).all():
        rows[artifact.ticket_id].append(artifact)
    found: dict[str, _Shadowed] = {}
    for ticket_id, artifacts in rows.items():
        newest = _newest_stored_row(artifacts)
        body = stored_body(newest)
        if body is None:
            # `latest_ux_answers_is_readable` owns it; see `unrepairable_newest_row`.
            continue
        highest = max(raw_revision(a) for a in artifacts)
        if raw_revision(newest) < highest:
            found[ticket_id] = _Shadowed(newest=newest, newest_body=body, highest_revision=highest)
    return found


def shadowed_design_outputs(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=ticket_id,
            ticket_id=ticket_id,
            entered_at=shadow.newest.created_at,
            detail=(
                f"newest UX record {shadow.newest.id} is revision "
                f"{raw_revision(shadow.newest)}, below an older record's revision "
                f"{shadow.highest_revision}, so readers see the older one"
            ),
        )
        for ticket_id, shadow in _shadowed(session).items()
    ]


def restore_newest_design_output(session: Session, violations: Sequence[Violation]) -> int:
    """Append the newest record again at one past the highest revision.

    Content is copied verbatim from the row the design stage last wrote; only
    `revision` moves. Artifacts are append-only, so the shadowed rows stay.

    Returns how many it repaired, which can be fewer than ``violations``.
    `detect` and `repair` are two calls with `run_invariant` holding the list
    between them, so a violation its re-read of `_shadowed` no longer
    recognises is skipped rather than raised on: raising part-way through would
    leave the earlier violations' repair rows on the session, under a finding
    the pass had already written (lg-carry-product-3228).
    """
    shadowed = _shadowed(session)
    repaired = 0
    for violation in violations:
        shadow = shadowed.get(violation.subject_id)
        ticket = session.get(Ticket, violation.subject_id)
        if shadow is None or ticket is None:
            continue
        content = shadow.newest_body | {"revision": shadow.highest_revision + 1}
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
