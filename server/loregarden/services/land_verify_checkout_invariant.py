"""`abandoned_land_verify_checkouts_are_reclaimed`, over `land_verify_checkouts`.

Its own module so `land_verification`, which cuts the checkouts, does not import
the invariant framework (and through it the ticket services) to do so.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timezone

from loregarden.models.domain import InvariantReentry
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.land_verify_checkouts import abandoned_checkouts, reclaim
from sqlmodel import Session


def _detect(session: Session) -> list[Violation]:
    """`entered_at` is the holder's mtime when it still exists (when it was made);
    unknown once only the registration is left."""
    violations: list[Violation] = []
    for abandoned in abandoned_checkouts(session):
        try:
            made = datetime.fromtimestamp(abandoned.holder.stat().st_mtime, tz=timezone.utc)
        except FileNotFoundError:
            made = None
        violations.append(
            Violation(
                subject_id=str(abandoned.holder),
                ticket_id=None,
                entered_at=made,
                detail=(
                    f"land-verify checkout {abandoned.tree} outlived the process that cut it: "
                    f"{abandoned.why}"
                    + (f" (registered in {abandoned.repo_root})" if abandoned.repo_root else "")
                ),
            )
        )
    return violations


def _repair(session: Session, violations: Sequence[Violation]) -> int:
    """Reclaim each violation that is still abandoned when re-read."""
    wanted = {violation.subject_id for violation in violations}
    return sum(
        1
        for abandoned in abandoned_checkouts(session)
        if str(abandoned.holder) in wanted and reclaim(abandoned)
    )


ABANDONED_LAND_VERIFY_CHECKOUTS_ARE_RECLAIMED = Invariant(
    name="abandoned_land_verify_checkouts_are_reclaimed",
    ticket="lg-workflow-integrity-3252",
    statement=(
        "no land-verification scratch checkout outlives the process that cut it, on disk or "
        "registered in a workspace repository"
    ),
    detect=_detect,
    repair=_repair,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 12),
    expected_because=(
        "a process killed mid verification (a crash, a SIGKILL, a reload) runs no `finally`, "
        "so the checkout it cut stays behind; no writer can prevent that, and the holder lock "
        "(`temp_holders.held_holder`) is what lets this repair tell it from a live one"
    ),
)
