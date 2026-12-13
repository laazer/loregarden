"""`land_verification_ran`: every recorded landing has a passing land-verification receipt.

Its own module for its bound (`LAND_VERIFICATION_SINCE`) and the detector's
readings of what counts as verified; `invariant_registry` lists it in `INVARIANTS`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timezone

from loregarden.models.domain import (
    InvariantReentry,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services.git.git_automation_config import resolve_git_automation
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.land_verification_coverage import covered_landings
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from sqlmodel import Session, col, select

#: When the land-verification receipt's writer landed, and so the line between
#: backlog and re-entry for `LAND_VERIFICATION_RAN`. One constant, shared by the
#: registration and by the detector's own bound: two copies is two answers to
#: "what is backlog?", and the one that drifts is the detector's — which is the
#: one that decides whether eighty old landings are reported.
#:
#: Measured on the live database read-only 2026-10-23: 1,844 tickets, 474
#: `done`, 80 `done` with a `landed_sha`, and 0 land-verification receipts of any
#: kind, because no landing had ever written one. Unbounded, the first reconcile
#: tick after boot would upsert 80 `invariant_unrepaired` findings and
#: auto-create one escalation Bug listing all 80 by external id — and
#: `run_invariant` re-reports the pre-`since` backlog on EVERY pass for a
#: report-only invariant, so it is not self-limiting.
#:
#: The date is the day AFTER this change lands, not the day of it. A landing
#: earlier on the SAME day predates the writer by hours and has no receipt, so a
#: bound of the landing day reports it as re-entry: measured against a copy of
#: the live database, six loregarden landings from 00:29 to 07:28 on 2026-10-23
#: fell at or after a 2026-10-23 bound, which is six findings and an escalation
#: Bug on the first pass where AC10 requires zero. `Invariant.since` is a date
#: and `invariants._since` reads it as that day's midnight, so the first whole
#: day every landing can carry a receipt is the first day in range.
LAND_VERIFICATION_SINCE = date(2026, 10, 24)


def _landed_without_a_verified_suite(session: Session) -> list[Violation]:
    """Done tickets whose recorded landing has no passing land-verification receipt.

    Pure database reads (plus the workspace's own orchestration profile): `state
    == DONE`, a non-empty `landed_sha`, no `ArtifactKind.LAND_VERIFICATION`
    artifact whose `content_json.status` is `passed`, and a `resolved_at` at or
    after `LAND_VERIFICATION_SINCE`. It runs no suite and shells out to nothing,
    deliberately: the reconcile tick is 30s, the suite is 901s, collection alone
    is 21s, and `test_invariants.py` runs every detector inside pytest. R3's
    receipt is the record this reads instead.

    Three conditions are easy to misread, so all three are stated:

    - A ticket with no `landed_sha` is never a violation. There is no landing to
      judge; the Outputs tab shows its "No outputs yet" empty state, and a
      detector that read that as a failure would report every done ticket closed
      without landing.
    - An UNDATED landing (`resolved_at is None`) is left alone. That INVERTS
      `invariants._entered_after`'s documented "unknown entry time counts as
      re-entry" default, on purpose: `resolved_at` is stamped when a ticket
      resolves, so a landing this detector cannot date is by construction one
      that predates the receipt writer and `since`. Erring towards silence is
      the opposite of the framework's default, which is why it says so here
      rather than leaving a reader to meet it as a bug.
    - A landing in a workspace that verifies NOTHING is not a per-landing
      violation, because the invariant's `DEFECT` re-entry says "a writer is
      supposed to make this unreachable" and in that workspace no writer is.
      `land_verifier` returns `GateOutcome.DISABLED` when `land_verify_commands`
      is empty and `record_land_verification` writes that verdict as `disabled`,
      never `passed` — so every landing in a workspace on `default.yaml`'s empty
      list would be a permanent violation that report-only never clears, one
      finding per landing and one escalation Bug per workspace, for a workspace
      sitting in its documented off state.

      That off state is still reported, once: `_workspace_verifies_no_landing`
      is ONE workspace-scoped violation naming the workspace and how many
      landings it covers. One finding, not N, and emptying
      `land_verify_commands` therefore cannot make this detector silent — which
      is the blindness the plan stage warned the substitute detector had.

    Condition "no PASSING receipt" is not "no receipt": a verified landing
    re-landed later writes a `disabled`/`already_contained` row beside the
    passing one, and reading "the latest receipt" would turn that into a
    violation. A contained landing from a ticket whose runs all recorded writing
    nothing is covered too: no candidate existed, and none of the ticket's code
    moved. `land_verification_coverage` holds both readings.

    `entered_at` is the ticket's `resolved_at` — `Ticket` carries no landing
    timestamp, and `_landed_with_uncommitted_work` makes the same choice for the
    same reason.
    """
    since = datetime(
        LAND_VERIFICATION_SINCE.year,
        LAND_VERIFICATION_SINCE.month,
        LAND_VERIFICATION_SINCE.day,
        tzinfo=timezone.utc,
    )
    landed = [
        ticket
        for ticket in session.exec(
            select(Ticket).where(
                col(Ticket.state) == TicketState.DONE,
                col(Ticket.landed_sha) != "",
            )
        ).all()
        if _resolved_at_or_after(ticket, since)
    ]
    if not landed:
        return []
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
    covered = covered_landings(session, judged)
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
    """The one violation for a workspace whose profile verifies no landing at all.

    Workspace-scoped by `subject_id`, so `record_findings` upserts one finding
    and `escalate_invariant_reentries` files one Bug however many landings the
    workspace has. It still has to hang on a ticket (`artifacts.ticket_id` is
    NOT NULL, and `invariants._report` only logs a ticketless violation), so it
    hangs on the most recent landing it covers, named in the detail beside the
    count — the landing an operator would open first.
    """
    most_recent = max(landings, key=lambda ticket: (_at_utc(ticket.resolved_at), ticket.id))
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


def _resolved_at_or_after(ticket: Ticket, since: datetime) -> bool:
    """Whether the ticket resolved at or after `since`; False when undated."""
    if ticket.resolved_at is None:
        return False
    return _at_utc(ticket.resolved_at) >= since


def _at_utc(value: datetime | None) -> datetime:
    """One timestamp comparable with another: SQLite hands back naive UTC, and a
    row written in the same process is aware, so ordering two landings without
    this raises rather than answering."""
    if value is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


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
)
