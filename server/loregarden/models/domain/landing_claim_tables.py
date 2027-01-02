"""The record that a landing is running, so a second landing of one ticket is refused.

`TreePublishClaim` locks the *publish*; the cost is spent one step ABOVE it. On
2026-12-25 the control plane's background `land_ticket` (pid 75188) was 35
minutes into its land-verify when its launcher wrapper reported "exited with
code 144 - no .rc file", and the retry was not refused: it queued a SECOND heavy
capacity slot for a ~30-minute pytest run on the same tree, "at place 3 in line"
behind nine starved publish cuts (lg-carry-product-3534).

A row here lives from the top of `land_ticket` until it returns, however it
returns — which is above `ensure_integration_branch`, above `land_verifier`, and
a long way above `land_verification._holding`'s `acquire_gate_capacity`, the
instant the queue is joined and the cost committed. It carries the holder's pid
and the instant it started because those are the two facts a refusal must name
(`services.landing_claims`).
"""

from __future__ import annotations

from datetime import datetime

from loregarden.models.domain.enums import utcnow
from sqlmodel import Field, SQLModel

__all__ = ["TicketLandingClaim"]


class TicketLandingClaim(SQLModel, table=True):
    """A landing of ``ticket_id`` is running in process ``holder_pid``."""

    __tablename__ = "ticket_landing_claims"

    #: One landing per ticket at a time. Per TICKET, not per root: siblings of
    #: one tree land independently and must not serialise behind each other.
    ticket_id: str = Field(foreign_key="tickets.id", primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id")
    #: The process running the landing — `holder_pid`, not `server_pid`: the
    #: holder is as often a `loregarden-cli.sh mcp call` as it is the server.
    holder_pid: int
    started_at: datetime = Field(default_factory=utcnow)
    #: Free text naming what is landing, for a person reading the row. The
    #: legibility affordance only: the pid and `started_at` are the contract,
    #: and the refusal never quotes this (D4 — one wording for every case).
    holder_label: str = Field(default="")
