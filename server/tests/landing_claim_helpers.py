"""Shared ground for the landing claim's tests: the strings, the pids, the fixtures.

One ticket, one landing. `tree_publish_claims` locks the *publish*; nothing
locked the *landing* above it, so on 2026-12-25 a background `land_ticket`
(pid 75188) was still 35 minutes into its land-verify when its launcher reported
"exited with code 144 - no .rc file", and the retry queued a second land-verify
of the same ticket at "place 3 in line" behind nine starved publish cuts
(lg-carry-product-3534).

The wording here is not this file's invention: it is D1-D5 of artifact
402ed0f1-ec77-4d68-91b9-e0a523a7b03b, restated verbatim in the spec artifact
6c328d4e-f4bf-4a78-a6a2-b7c78ee05518 section 4. A test that builds the sentence
from the same pieces as the implementation would pass any rewording, so the
templates are written out once, here, as literal text.
"""

from __future__ import annotations

import os
from datetime import datetime

from loregarden.models.domain import Ticket, TicketLandingClaim, Workspace
from sqlmodel import Session, select

#: A pid no process of this test run has: the landing whose process is gone.
#: Above `kern.maxproc` on this host and above Linux's default `pid_max`, so it
#: can never be handed to a live process mid-test.
DEAD_PID = 2**22 + 17

#: A pid that is alive and is NOT this process's. A fabricated row carrying our
#: own pid is the wedged row the registry STEALS — this process knows it is
#: landing nothing — so a test that means "another live process holds it" has
#: to say so with a pid that really is another process's.
LIVE_OTHER_PID = os.getppid()


def d1_refusal(pid: int, started_at: datetime) -> str:
    """D1: the one line a second landing gets, naming who holds it and since when.

    Literal, to seconds. `isoformat(timespec="seconds")` is the contract: a
    refusal rendered at microsecond resolution is a different string, and a
    refusal that omits the instant leaves an operator unable to tell a landing
    that began two seconds ago from one that has been verifying for half an hour
    — which is the whole reason AC1 asks for it.
    """
    return (
        f"a landing of this ticket is already running under pid {pid}, started "
        f"{started_at.isoformat(timespec='seconds')}; this landing queued for nothing "
        "and started no tests"
    )


#: D2: the unknown-holder arm. Names NO pid — pid 0 is not a holder, it is the
#: absence of one, and printing it would send a person to `ps 0`.
D2_REFUSAL = (
    "a landing of this ticket is running, and which process holds it could not be settled: "
    "the claim was taken and dropped again under every read. This landing queued for "
    "nothing; retry once the other landing reports"
)


def d3_takeover(key: str, pid: int, started_at: datetime) -> str:
    """D3: the WARNING a takeover logs. A steal is never silent and never a payload key."""
    return (
        f"Stealing the landing claim on {key} from pid {pid}, which is gone: it was taken "
        f"{started_at.isoformat(timespec='seconds')} and its landing ended without dropping it"
    )


def foreign_claim(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    *,
    pid: int,
    label: str = "",
) -> tuple[TicketLandingClaim, datetime]:
    """A claim row on ``ticket`` held by ``pid``, written as another process wrote it.

    Committed on a session of its own and re-read on ``session``, because AC2 is
    that the ROW refuses a second landing, not a map in one process's memory. A
    row added to the landing's own session would pass even if the registry never
    read the table at all.
    """
    with Session(session.get_bind()) as writer:
        row = TicketLandingClaim(
            ticket_id=ticket.id,
            workspace_id=workspace.id,
            holder_pid=pid,
            holder_label=label,
        )
        writer.add(row)
        writer.commit()
        writer.refresh(row)
        started_at = row.started_at
    session.expire_all()
    reread = session.get(TicketLandingClaim, ticket.id)
    assert reread is not None, "the fabricated claim row was not committed"
    return reread, started_at


def claim_rows(session: Session) -> list[TicketLandingClaim]:
    """Every landing claim row, read fresh."""
    session.expire_all()
    return list(session.exec(select(TicketLandingClaim)).all())
