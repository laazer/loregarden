"""`land_verification_ran`: every recorded landing has a passing land-verification receipt.

Its own module for its bound (`LAND_VERIFICATION_SINCE`) and the detector's
readings of what counts as verified; `invariant_registry` lists it in `INVARIANTS`.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date, datetime, time

from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    DomainEvent,
    EventType,
    GateOutcome,
    InvariantReentry,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services.git.git_automation_config import parse_override, resolve_git_automation
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.land_ticket import LandSkip
from loregarden.services.landing_state import RECEIPT_ALREADY_CONTAINED, RECEIPT_PASSED
from loregarden.services.recorded_paths import tickets_that_recorded_writing_nothing
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import Session, col, select

#: The first whole day every landing could carry a receipt: the line between
#: backlog and re-entry, shared by the registration and the detector's bound.
#: The writer merged at 2026-10-30 18:23 UTC (#662) and the server filed its
#: first receipt at 20:53; this read 2026-10-24, the day after the change was
#: WRITTEN, so 71 landings made in the week before it reached main were reported
#: as re-entries (measured read-only 2026-12-17). `Invariant.since` is read as
#: that day's midnight.
LAND_VERIFICATION_SINCE = date(2026, 10, 31)


def _landed_without_a_verified_suite(session: Session) -> list[Violation]:
    """Done tickets whose recorded landing has no passing land-verification receipt.

    Pure database reads (plus the workspace's own orchestration profile): `state
    == DONE`, a non-empty `landed_sha`, no `ArtifactKind.LAND_VERIFICATION`
    artifact whose `content_json.status` is `passed`, and a `resolved_at` at or
    after `LAND_VERIFICATION_SINCE`. It runs no suite and shells out to nothing,
    deliberately: the reconcile tick is 30s, the suite is 901s, collection alone
    is 21s, and `test_invariants.py` runs every detector inside pytest. R3's
    receipt is the record this reads instead.

    Read with care:

    - No `landed_sha` is no landing to judge, never a violation.
    - An UNDATED landing (`resolved_at is None`) is left alone, inverting
      `invariants._entered_after`'s default on purpose: `resolved_at` is stamped
      when a ticket resolves, so an undated landing predates the writer.
    - A workspace that verifies NOTHING is one violation, not one per landing
      (`_workspace_verifies_no_landing`): no writer could have verified them,
      and emptying `land_verify_commands` still cannot make this silent.
    - "No PASSING receipt" is not "no receipt": a verified landing re-landed
      later files a `disabled` row beside the passing one. `_covers` holds the
      readings.

    `entered_at` is the ticket's `resolved_at` — `Ticket` carries no landing
    timestamp, and `_landed_with_uncommitted_work` makes the same choice for the
    same reason.
    """
    landed = session.exec(
        select(Ticket).where(
            col(Ticket.state) == TicketState.DONE,
            col(Ticket.landed_sha) != "",
            col(Ticket.resolved_at) >= datetime.combine(LAND_VERIFICATION_SINCE, time.min),
        )
    ).all()
    by_workspace: dict[str | None, list[Ticket]] = {}
    for ticket in landed:
        by_workspace.setdefault(ticket.workspace_id, []).append(ticket)
    violations: list[Violation] = []
    judged: list[Ticket] = []
    for tickets in by_workspace.values():
        workspace = workspace_for_ticket(session, tickets[0])
        if workspace is not None and not resolve_git_automation(workspace).land_verify_commands:
            violations.append(_workspace_verifies_no_landing(workspace, tickets))
            continue
        # A landing with no workspace row to resolve a profile from is judged
        # per-landing: its arming cannot be read either way, and the framework's
        # default for what a detector cannot determine is to report it.
        judged.extend(tickets)
    if not judged:
        return violations
    covered = covered_landings(session, judged) | landed_before_any_receipt(session, judged)
    violations.extend(
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.resolved_at,
            detail=(
                f"{ticket.external_id} landed on {ticket.landed_branch} at "
                f"{ticket.landed_sha[:12]} with no passing land_verification receipt"
            ),
        )
        for ticket in judged
        if ticket.id not in covered
    )
    return violations


def _workspace_verifies_no_landing(workspace: Workspace, landings: Sequence[Ticket]) -> Violation:
    """One violation for a workspace that verifies no landing at all.

    Workspace-scoped by `subject_id` (one finding, one Bug), hung on its most
    recent landing because a finding needs a ticket.
    """
    # SQLite hands back naive UTC; a row written in this process is aware.
    most_recent = max(landings, key=lambda t: (t.resolved_at.replace(tzinfo=None), t.id))
    return Violation(
        subject_id=workspace.id,
        ticket_id=most_recent.id,
        entered_at=most_recent.resolved_at,
        detail=(
            f"workspace {workspace.slug} verifies no landing: land_verify_commands is empty "
            f"in its orchestration profile, so each of its {len(landings)} landing(s) since "
            f"{LAND_VERIFICATION_SINCE.isoformat()} wrote a 'disabled' receipt and none can "
            f"ever pass (most recent: {most_recent.external_id} on "
            f"{most_recent.landed_branch} at {most_recent.landed_sha[:12]})"
        ),
    )


class _ReceiptVerdict(BaseModel):
    """The two fields of a receipt body the detector reads."""

    model_config = ConfigDict(extra="ignore")

    status: str = ""
    outcome: str = ""


def _verdict(body: str | None) -> _ReceiptVerdict | None:
    """A receipt body's verdict, or None when it cannot be read: `content_json` is
    a text column any hand repair can write, and a detector that raises reports
    nothing for any ticket while the surface says "no violations"."""
    try:
        return _ReceiptVerdict.model_validate(json.loads(body or ""))
    # silent-ok: an unreadable body is no verdict; the writer invariant reports the row
    except (ValueError, ValidationError):
        return None


def _covers(verdicts: Sequence[_ReceiptVerdict], *, wrote_nothing: bool, overridden: bool) -> bool:
    """Whether these receipts cover the landing:

    - a passing receipt;
    - a `disabled` outcome no override of the ticket's own wrote: its workspace
      verified nothing then, reported once per workspace while it lasts (six
      loremaker and blobert landings before #983 armed both, 2026-11-26);
    - a contained landing from a ticket whose runs all recorded writing nothing.

    A contained landing whose runs wrote code, or did not record, stays
    uncovered: a person has to find out how the work reached the target.
    """
    off = not overridden and any(v.outcome == GateOutcome.DISABLED for v in verdicts)
    if off or any(v.status == RECEIPT_PASSED for v in verdicts):
        return True
    return wrote_nothing and any(v.outcome == RECEIPT_ALREADY_CONTAINED for v in verdicts)


def covered_landings(session: Session, tickets: Sequence[Ticket]) -> set[str]:
    """The ids of these tickets whose recorded landing a receipt covers."""
    verdicts: dict[str, list[_ReceiptVerdict]] = {}
    for ticket_id, body in session.exec(
        select(col(Artifact.ticket_id), col(Artifact.content_json)).where(
            col(Artifact.kind) == ArtifactKind.LAND_VERIFICATION,
            col(Artifact.ticket_id).in_([ticket.id for ticket in tickets]),
        )
    ).all():
        verdict = _verdict(body)
        if verdict is not None:
            verdicts.setdefault(ticket_id, []).append(verdict)
    wrote_nothing = tickets_that_recorded_writing_nothing(session, list(verdicts))
    overridden = {
        ticket.id
        for ticket in tickets
        if "land_verify_commands" in parse_override(ticket.git_automation_json)
    }
    return {
        ticket_id
        for ticket_id, found in verdicts.items()
        if _covers(
            found, wrote_nothing=ticket_id in wrote_nothing, overridden=ticket_id in overridden
        )
    }


def landed_before_any_receipt(session: Session, tickets: Sequence[Ticket]) -> set[str]:
    """The ids of these tickets whose recorded landing predates the receipt writer.

    `resolved_at` dates the RESOLUTION, and a requeue re-stamps it: a landing
    from before `LAND_VERIFICATION_SINCE`, re-landed at an unchanged sha, writes
    nothing (`landing_state.land` keeps the landing on record) and reads as new.
    blob-core-absorption-133 landed 2026-10-02 and re-entered on 2026-12-05.

    The read: no receipt at all, and the ticket's FIRST `TicketLanded` for its
    `landed_sha` skipped as `already_landed`. A landing recorded by any event
    since writes its receipt in the same commit, so a first event that found the
    sha already on record means it was recorded before events were. A ticket
    with no such event stays reported: nothing dates it.
    """
    ids = [ticket.id for ticket in tickets]
    with_receipt = set(
        session.exec(
            select(col(Artifact.ticket_id)).where(
                col(Artifact.kind) == ArtifactKind.LAND_VERIFICATION,
                col(Artifact.ticket_id).in_(ids),
            )
        ).all()
    )
    sha_of = {ticket.id: ticket.landed_sha for ticket in tickets if ticket.id not in with_receipt}
    if not sha_of:
        return set()
    first_skip: dict[str, str] = {}
    for ticket_id, body in session.exec(
        select(col(DomainEvent.ticket_id), col(DomainEvent.payload_json))
        .where(
            col(DomainEvent.type) == EventType.TICKET_LANDED,
            col(DomainEvent.ticket_id).in_(list(sha_of)),
        )
        .order_by(col(DomainEvent.created_at))
    ).all():
        payload = _landed_event(body)
        if payload is None or payload.landed_sha != sha_of[ticket_id]:
            continue
        first_skip.setdefault(ticket_id, payload.skipped)
    return {
        ticket_id for ticket_id, skipped in first_skip.items() if skipped == LandSkip.ALREADY_LANDED
    }


class _LandedEvent(BaseModel):
    """The two fields of a `TicketLanded` payload this reads."""

    model_config = ConfigDict(extra="ignore")

    landed_sha: str = ""
    skipped: str = ""


def _landed_event(body: str | None) -> _LandedEvent | None:
    try:
        return _LandedEvent.model_validate(json.loads(body or ""))
    # silent-ok: an unreadable payload dates nothing, so its landing stays reported
    except (ValueError, ValidationError):
        return None


LAND_VERIFICATION_RAN = Invariant(
    name="land_verification_ran",
    ticket="lg-milestone-that-1419",
    statement=(
        "every recorded landing has a passing land-verification receipt, or merged "
        "nothing from a ticket whose runs wrote nothing"
    ),
    detect=_landed_without_a_verified_suite,
    # Report-only: only a person can run a suite and judge what it says. A
    # repair here would be the control plane deciding its own landing passed.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=LAND_VERIFICATION_SINCE,
    prevented_by=(
        "server/tests/test_land_verification_receipt.py"
        "::test_every_landing_that_records_a_landed_sha_writes_a_receipt"
    ),
    unrepaired_action=(
        "Run `uv run --directory server pytest -q -n auto` against the ticket's landed "
        "branch. If it is red, reopen the ticket with the failing test named; if it is "
        "green, record the verdict on the ticket."
    ),
    clears_resolved=True,
)
