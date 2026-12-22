"""Whether land verification already refused this landing at these tips (2284).

`land_ticket` verifies a candidate merge before it moves the target, and a
refusal blocks the ticket. The terminal-stage sweep then asked
`landing_would_succeed`, which previewed only the merge: a refused tree merges
cleanly, so the sweep re-landed it on the next pass, the suite refused it
again, and the ticket re-blocked. Of 114 refusals on the live database
(2026-11-06), 107 were re-runs on tips that had not moved, each holding a heavy
capacity lease for up to the 30-minute limit.

A landing is refused *at its tips*: the receipt's candidate merge has the
target's tip as its first parent and the branch's as its second. A new commit
on either side is a different landing and earns another attempt. A failing
suite does not change on its own, so `FAILED` stands until a tip moves.
`UNAVAILABLE` (a timeout, a command that could not start) is a fact about the
machine at the time, so it stands only for `UNAVAILABLE_RETRY_AFTER` — once.
The same tips refused twice running is not the machine: lg-code-knowledge-1055
reported "could not run" every two hours for ten hours because a test module
failed to import, which no wait changes. A refusal that repeats the one before
it at the same tips stands until a tip moves, whatever its outcome.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from loregarden.core.timestamps import as_utc
from loregarden.models.domain import Artifact, ArtifactKind, Ticket, TicketState
from loregarden.models.domain.enums import GateOutcome, utcnow
from loregarden.services.git.git_merge_noco import rev
from loregarden.services.land_verification import VerifyOutcome
from loregarden.services.landing_state import RECEIPT_FAILED
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workspace_paths import resolve_workspace_root
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: How long a "could not run" refusal stands before the same tips may be tried
#: again: long enough that the load which timed it out has usually moved on.
UNAVAILABLE_RETRY_AFTER = timedelta(hours=2)


class _Receipt(BaseModel):
    """The fields of a land verification receipt this reads."""

    model_config = ConfigDict(extra="ignore")

    status: str
    outcome: str = ""
    candidate_sha: str = ""
    #: The (target, source) tips the candidate merged, recorded by
    #: `record_land_verification` while the candidate still existed. Absent on
    #: every receipt written before 2026-12-22, which falls back to the commit.
    target_sha: str = ""
    source_sha: str = ""
    command: str = ""
    exit_code: int | None = None
    output: str = ""

    def recorded_tips(self) -> tuple[str, str] | None:
        """The tips this receipt recorded, or None when it recorded none."""
        if self.target_sha and self.source_sha:
            return self.target_sha, self.source_sha
        return None


@dataclass(frozen=True)
class Refusal:
    """One refused land verification and the tips its candidate merged."""

    at: datetime
    outcome: GateOutcome
    target_sha: str
    source_sha: str
    #: What the refused command said, so a landing that meets this refusal again
    #: can brief a repair turn without re-running the suite.
    command: str = ""
    exit_code: int | None = None
    output: str = ""

    def stands_at(self, now: datetime) -> bool:
        """Whether this refusal still answers for its tips at `now`."""
        if self.outcome == GateOutcome.UNAVAILABLE:
            return as_utc(now) - self.at < UNAVAILABLE_RETRY_AFTER
        return True


def candidate_tips(repo_root: Path, candidate: str) -> tuple[str, str] | None:
    """The (target, source) tips a candidate merge was made from, or None.

    None when the candidate is gone (nothing references a refused candidate,
    so `git gc` may prune it): logged, and read as "unknown", which lets the
    landing be tried again rather than blocking it on a commit nobody can
    inspect.

    Pruning is the common case rather than the rare one — 13,774 of these
    warnings on the live server on 2026-12-22, each one a landing retried at
    tips its suite had already refused, which is defect 2284 over again. So
    `record_land_verification` now files the pair on the receipt itself and
    `_refusal` prefers it; this read is the fallback for receipts written
    before that, and for the `land()` path, which has no repository to read.
    """
    if not candidate:
        return None
    target, source = rev(repo_root, f"{candidate}^1"), rev(repo_root, f"{candidate}^2")
    if not target or not source:
        logger.warning(
            "land verification candidate %s has no two parents in %s; its refusal "
            "cannot be tied to tips, so the landing may be retried",
            candidate,
            repo_root,
        )
        return None
    return target, source


def recent_refusals(
    session: Session, ticket: Ticket, repo_root: Path, *, limit: int
) -> list[Refusal]:
    """The ticket's latest refused receipts, newest first, stopping at the first
    receipt that is not a refusal (or that cannot be read or tied to tips)."""
    rows = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.LAND_VERIFICATION)
        .order_by(col(Artifact.created_at).desc())
        .limit(limit)
    ).all()
    refusals: list[Refusal] = []
    for row in rows:
        refusal = _refusal(row, repo_root)
        if refusal is None:
            break
        refusals.append(refusal)
    return refusals


def _refusal(row: Artifact, repo_root: Path) -> Refusal | None:
    try:
        receipt = _Receipt.model_validate(json.loads(row.content_json))
    except (ValueError, ValidationError):
        logger.warning(
            "land verification receipt %s cannot be read; it is not counted as a refusal",
            row.id,
        )
        return None
    if receipt.status != RECEIPT_FAILED:
        return None
    try:
        outcome = GateOutcome(receipt.outcome)
    except ValueError:
        logger.warning(
            "land verification receipt %s has outcome %r; it is not counted as a refusal",
            row.id,
            receipt.outcome,
        )
        return None
    tips = receipt.recorded_tips() or candidate_tips(repo_root, receipt.candidate_sha)
    if tips is None:
        return None
    return Refusal(
        at=as_utc(row.created_at),
        outcome=outcome,
        target_sha=tips[0],
        source_sha=tips[1],
        command=receipt.command,
        exit_code=receipt.exit_code,
        output=receipt.output,
    )


def latest_receipt_verdict(session: Session, ticket: Ticket) -> VerifyOutcome | None:
    """The ticket's newest land verification receipt as the verdict it recorded,
    or None when it has no receipt, or its newest one cannot be read (logged)."""
    row = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.LAND_VERIFICATION)
        .order_by(col(Artifact.created_at).desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    try:
        receipt = _Receipt.model_validate(json.loads(row.content_json))
        outcome = GateOutcome(receipt.outcome)
    except (ValueError, ValidationError):
        logger.warning("land verification receipt %s cannot be read as a verdict", row.id)
        return None
    return VerifyOutcome(
        ok=receipt.status != RECEIPT_FAILED,
        outcome=outcome,
        command=receipt.command,
        exit_code=receipt.exit_code,
        output=receipt.output,
    )


def refusal_at_tips(
    session: Session,
    ticket: Ticket,
    repo_root: Path,
    *,
    target_sha: str,
    source_sha: str,
    now: datetime | None = None,
) -> Refusal | None:
    """The latest land verification's refusal, when it refused exactly these
    tips and still stands (see the module docstring); otherwise None."""
    refusals = recent_refusals(session, ticket, repo_root, limit=2)
    if not refusals:
        return None
    latest = refusals[0]
    if (latest.target_sha, latest.source_sha) != (target_sha, source_sha):
        return None
    if _control_plane_input_rewritten_since(session, ticket, latest.at):
        return None
    return latest if _stands(refusals, 0, now or utcnow()) else None


#: Artifact kinds land verification reads *out of the database* to build a
#: check's input, rather than out of the candidate tree.
_CONTROL_PLANE_INPUTS = (ArtifactKind.FIX_COVERAGE,)


def _control_plane_input_rewritten_since(
    session: Session, ticket: Ticket, receipt_at: datetime
) -> bool:
    """Whether a record the refused verification read has been rewritten since.

    The tips are not the whole input. "PR fix coverage" (`fix_coverage_proof`)
    runs the candidate tree's own copy of the script against a body built from
    the ticket's fix-coverage record, so a refusal naming a prevention test that
    "does not exist in this checkout" is answered by correcting the *record* —
    no commit, no tip moving. Keyed on tips alone the refusal then stood
    forever, and `land_ticket` told the operator to commit a fix to a branch
    that was already right (lg-carry-product-831). A rewritten input is a
    different landing, so it earns another attempt, exactly as a new commit does.
    """
    newest = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id)
        .where(col(Artifact.kind).in_(_CONTROL_PLANE_INPUTS))
        .order_by(col(Artifact.created_at).desc())
        .limit(1)
    ).first()
    return newest is not None and as_utc(newest.created_at) > as_utc(receipt_at)


def _stands(refusals: Sequence[Refusal], index: int, now: datetime) -> bool:
    """Whether ``refusals[index]`` still answers for its tips at ``now``.

    ``refusals`` is newest first. A refusal stands on its own terms
    (`Refusal.stands_at`), or because the one before it refused the same tips:
    the wait an `UNAVAILABLE` earns is spent on the first retry, not renewed.
    """
    refusal = refusals[index]
    if refusal.stands_at(now):
        return True
    if index + 1 >= len(refusals):
        return False
    earlier = refusals[index + 1]
    return (earlier.target_sha, earlier.source_sha) == (refusal.target_sha, refusal.source_sha)


@dataclass(frozen=True)
class RetriedRefusal:
    """A landing verified again at the tips an earlier, still-standing refusal named."""

    ticket: Ticket
    retry: Refusal
    first: Refusal


def landings_retried_on_refused_tips(session: Session) -> Sequence[RetriedRefusal]:
    """Blocked tickets whose last two land verifications refused the same tips,
    the second while the first still stood.

    That is a landing retried with nothing changed, which the guard in
    `landing_would_succeed` exists to prevent.
    """
    blocked = session.exec(
        select(Ticket)
        .where(Ticket.state == TicketState.BLOCKED)
        .where(
            col(Ticket.id).in_(
                select(Artifact.ticket_id).where(Artifact.kind == ArtifactKind.LAND_VERIFICATION)
            )
        )
    ).all()
    retried: list[RetriedRefusal] = []
    for ticket in blocked:
        workspace = workspace_for_ticket(session, ticket)
        if workspace is None:
            continue
        refusals = recent_refusals(session, ticket, resolve_workspace_root(workspace), limit=3)
        if len(refusals) < 2:
            continue
        retry, first = refusals[0], refusals[1]
        same_tips = (retry.target_sha, retry.source_sha) == (first.target_sha, first.source_sha)
        if same_tips and _stands(refusals, 1, retry.at):
            retried.append(RetriedRefusal(ticket=ticket, retry=retry, first=first))
    return retried
