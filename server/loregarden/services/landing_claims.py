"""The landing lock: one landing of one ticket at a time, across processes.

`tree_publish_claims` locks the publish a landing ends with. The expensive half
is spent one step ABOVE it — a heavy capacity slot and a ~30-minute pytest run,
joined at `land_verification._holding`'s `acquire_gate_capacity` — and that step
was unlocked, so on 2026-12-25 two land-verifies of `lg-carry-product-3423` ran
on one tree: the first was 35 minutes in when its launcher reported "exited with
code 144 - no .rc file", and the retry queued a second slot at place 3 in line
(lg-carry-product-3534).

So the claim is taken at the top of `land_ticket`, which is the highest step
whose entry commits the cost, and it is keyed on `ticket.id` rather than the
tree's root: siblings of one milestone land independently and must not
serialise behind each other.

The algorithm is `process_claims.ProcessClaims`, shared with the publish claim
rather than copied. Its held/taking maps are per instance, which for this pair
is the whole ballgame: for a ROOT ticket `root_id` and `ticket.id` are the same
string, so one shared map would have a root's landing mark itself as holding the
tree's publish and its exit clear the marker `record_cut` and `drop_claim` test
ownership with (lg-findings-triage-3591).

Nothing here is called `landing_in_progress`: `tree_publish_owner` already uses
that name for "this git move is inside a landing", which is a different question.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from loregarden.models.domain import Ticket, TicketLandingClaim, Workspace
from loregarden.services.process_claims import (
    ClaimHeld,
    ClaimTable,
    ClaimWording,
    ProcessClaims,
)
from sqlmodel import Session, col

__all__ = ["ClaimHeld", "held_here", "holding_the_landing", "reset_process_state"]

#: D1/D2/D3 of artifact 402ed0f1-ec77-4d68-91b9-e0a523a7b03b, as the registry's
#: templates render them. "queued for nothing and started no tests" is the
#: consequence this claim exists to make true, and it is deliberately not the
#: publish's "cut nothing": one registry renders both, and a shared clause would
#: tell a refused publish it started no tests.
_WORDING = ClaimWording(
    what="landing of this ticket",
    consequence="this landing queued for nothing and started no tests",
    unknown_consequence=("This landing queued for nothing; retry once the other landing reports"),
    kind="landing",
    subject="ticket",
    verb="land",
    no_holder_tail="Retry once the other landing reports",
)

#: No `ClaimSeams`: nothing here re-exports a step for a test to hold open, so
#: the registry uses its own — including `process_claims.pid_alive`, resolved
#: there at call time, which is where the unknown-holder test patches it.
_CLAIMS = ProcessClaims(
    ClaimTable(
        table=TicketLandingClaim,
        key_col=col(TicketLandingClaim.ticket_id),
        pid_col=col(TicketLandingClaim.holder_pid),
        started_col=col(TicketLandingClaim.started_at),
        key_of=lambda row: row.ticket_id,
        pid_of=lambda row: row.holder_pid,
        started_of=lambda row: row.started_at,
        new_row=lambda key, **fields: TicketLandingClaim(ticket_id=key, **fields),
    ),
    wording=_WORDING,
)


def held_here(ticket_id: str) -> bool:
    """Whether a landing of ``ticket_id`` is running in THIS process, holding the claim."""
    return _CLAIMS.held_here(ticket_id)


def reset_process_state() -> None:
    """Drop this registry's in-process record. For test helpers only."""
    _CLAIMS.reset_process_state()


@contextmanager
def holding_the_landing(
    session: Session, ticket: Ticket, workspace: Workspace
) -> Iterator[ClaimHeld | None]:
    """Hold ``ticket``'s landing claim for the body. Yields the holder that refused it.

    None means the body may land: either this call took the claim, or the actor
    running here already holds it (a re-land through `finalize_workflow` is
    sequential, but the re-entrant arm covers a nested one too).

    The claim is taken on the CALLER's session, which is what the publish claim
    already does on this same path. A session of its own was measured and
    refused: `land_ticket` is handed the session a stage is using, and the first
    read below (`canary_refusal`) autoflushes anything pending on it, so the
    caller holds SQLite's one write lock before the take runs — a second
    connection then waits out the 30 s busy timeout and fails the landing with
    `database is locked`, and its drop waits again. Committing a caller's pending
    work early in the narrow window between the take and the landing's own first
    commit is the smaller failure, and neither caller has pending work there
    (`mcp.ticket_ops_tools._land_ticket` and `services.landing._land_unless_blocked`
    both only read).
    """
    label = f"land_ticket · {ticket.external_id or ticket.id[:8]}"
    with _CLAIMS.holding(
        session,
        ticket.id,
        workspace_id=workspace.id,
        holder_pid=os.getpid(),
        holder_label=label,
    ) as held:
        yield held
