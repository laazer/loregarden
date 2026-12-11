"""A ticket's newest surface record must still read back, or four readers stop.

`latest_ux_answers` validates the row it returns, and raises naming it when it
no longer validates (R9 of lg-carry-product-2709). Since
lg-carry-product-3026 that raise reaches only the row actually returned, so an
older row written under a looser model is read past and harms nobody. The one
shape that still holds a reader is a ticket whose LATEST row is the unreadable
one, and this module finds it.

Report-only on purpose. Artifacts are append-only, so no act an agent has can
remove or repair the row; only the design agent re-recording clears it, and the
remedy both of the visual lane's held messages name now works
(`next_ux_revision` validates nothing). A repair returning a count nobody could
act on is the sweep shape `services/invariants` exists to replace.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date

from loregarden.models.domain import Artifact, ArtifactKind, InvariantReentry
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.ux_answers import latest_stored_row, unreadable_reason
from loregarden.services.ux_answers_revisions import unrepairable_newest_row
from sqlmodel import Session, select


def unreadable_latest_records(session: Session) -> list[Violation]:
    """Tickets whose newest `ux_answers` row cannot be read back.

    Two shapes, one owner. The row `latest_ux_answers` RETURNS, when it no
    longer validates: that is the only shape still holding a reader once the
    read went lazy. And the row the ticket last WROTE, when it is not a
    readable JSON object: `newest_design_output_is_read` hands those over
    because its repair cannot copy such a body forward, and without this half
    the row would be reported by nobody, which is the raise it replaced minus
    the traceback (lg-carry-product-3228). The two are asked under different
    sort keys on purpose, so one ticket can be in either and only one violation
    is reported for it.

    `entered_at` is the row's own `created_at`: the state began when that row
    became the latest, which is when it was written.
    """
    rows: dict[str, list[Artifact]] = defaultdict(list)
    for artifact in session.exec(
        select(Artifact).where(Artifact.kind == ArtifactKind.UX_ANSWERS)
    ).all():
        rows[artifact.ticket_id].append(artifact)
    violations: list[Violation] = []
    for ticket_id, artifacts in rows.items():
        newest = latest_stored_row(artifacts)
        reason = unreadable_reason(newest)
        if reason:
            violations.append(
                _held(
                    ticket_id,
                    newest,
                    f"newest UX record {newest.id} no longer validates, so every reader of "
                    f"this ticket's surface record is held: {reason}",
                )
            )
            continue
        handed_over = unrepairable_newest_row(artifacts)
        if handed_over is not None:
            violations.append(
                _held(
                    ticket_id,
                    handed_over,
                    f"UX record {handed_over.id} is this ticket's last-written row and is not a "
                    "readable JSON object, so `newest_design_output_is_read` cannot copy it "
                    "forward past the higher revision it shadows: "
                    f"{unreadable_reason(handed_over)}",
                )
            )
    return violations


def _held(ticket_id: str, row: Artifact, detail: str) -> Violation:
    return Violation(
        subject_id=ticket_id,
        ticket_id=ticket_id,
        entered_at=row.created_at,
        detail=detail,
    )


LATEST_UX_ANSWERS_IS_READABLE = Invariant(
    name="latest_ux_answers_is_readable",
    ticket="lg-carry-product-3026",
    statement=(
        "every ticket's newest UX answers record reads back: the row its readers rank first "
        "passes the model, and the row it last wrote is a readable JSON object the shadow "
        "invariant's repair can copy forward"
    ),
    detect=unreadable_latest_records,
    repair=None,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 10),
    expected_because=(
        "a validator tightening the way lg-carry-product-885 did enters this state "
        "legitimately, over rows written before the rule existed; no writer skipped a guard"
    ),
    unrepaired_action=(
        "Artifacts are append-only, so nothing can repair the row: re-run the ticket's "
        "ui-design stage so the design agent re-records the answers, which supersedes the "
        "unreadable row at one past its revision."
    ),
)
