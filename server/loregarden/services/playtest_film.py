"""A playtester's pass comes with the video of the win.

The stage exists to hand the person who signs the playtest something to watch
(`agents/misc_agents/playtester_v1.md`). A pass without it reads on the gate as
a game that was played and won, so it is held until a video is attached at the
commit being judged. Asked of the evidence rather than of the report: an agent
that says it attached one and one that did look the same in its own words.

Held as a harness block, not sent back: the reject route leads to the
implementer, and only another playthrough can produce the video.
"""

from __future__ import annotations

from loregarden.agents.registry import PLAYTESTER_AGENT_ID
from loregarden.models.domain import EvidenceKind, Ticket
from loregarden.services.evidence import evidence_for_commit, resolve_head_sha
from loregarden.services.review_kit import has_video
from sqlmodel import Session


def missing_win_film(session: Session, ticket: Ticket, *, agent_id: str) -> str:
    """Why a passing run of ``agent_id`` cannot pass ``ticket`` yet, or ""."""
    if agent_id != PLAYTESTER_AGENT_ID:
        return ""
    head = resolve_head_sha(session, ticket)
    if not head:
        return (
            f"{ticket.external_id}'s commit (HEAD) could not be resolved, so no video can be "
            "matched to the build that was played."
        )
    attached = evidence_for_commit(
        session, ticket, commit_sha=head, evidence_kind=EvidenceKind.REAL_SURFACE
    )
    if any(has_video(artifact) for artifact in attached):
        return ""
    return (
        f"No video of a won run is attached to {ticket.external_id} at {head[:12]}. Attach the "
        "MP4 with `loregarden_attach_evidence` (evidence_kind real_surface, "
        "content_json.review.screenshots), then report pass again. If no run was won, that is "
        "not a pass: report what happened instead."
    )


__all__ = ["missing_win_film"]
