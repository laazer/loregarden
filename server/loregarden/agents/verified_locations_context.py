"""The verified-locations brief, gated and made safe for a prompt.

Thin on purpose. Everything that decides *what* the brief says lives in
`services/verified_locations/`; this module decides only three things:

1. **Who gets it.** The four implementer agent ids, as a `frozenset` of ids
   rather than a `stage_key` test (the precedent is `services/finding_bar.py`'s
   `JUDGING_AGENTS`). A verifier runs on the `implement` stage of a reworked
   ticket, and `cli.py` deliberately starves a verifier of inherited context —
   handing it the harness's own localization would make it a reader of that
   work rather than an independent check.
2. **Whether it is on at all.** `verified_locations_enabled` exists so a
   before/after measurement can produce a reproducible "before" on the same
   ticket and the same tree.
3. **What a failure looks like.** This function never raises, and never returns
   `""` on failure. `""` means one thing only: this prompt is not getting a
   brief. A failure returns a short block saying it could not be built and why,
   logged at `warning` with its traceback — because `""` on failure would be
   indistinguishable from "nothing to pin", which is the collapse the whole
   milestone exists to stop.
"""

from __future__ import annotations

import logging

from loregarden.config import settings
from loregarden.models.domain import AgentRun, Ticket, Workspace
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.verified_locations import build_brief, failure, render
from sqlmodel import Session

logger = logging.getLogger(__name__)

HEADING = "## Verified locations (computed, not asserted)"

#: The implementer agent ids with measured implement runs in this workspace.
#: Gated on the id, never on the stage key: a prompt built for any other agent
#: gets no block, whatever stage it is standing on.
IMPLEMENTER_AGENTS = frozenset(
    {
        "backend_implementer",
        "frontend_implementer",
        "fullstack_implementer",
        "implementation_backend",
        "implementation_frontend",
    }
)


def build_verified_locations_context(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    repo_root,
    run: AgentRun,
) -> str:
    """The brief's body for this run, or "" when this prompt gets no brief.

    "" means the gate refused it or the switch is off. It never means the
    computation failed.
    """
    if run.agent_id not in IMPLEMENTER_AGENTS:
        return ""
    if not settings.verified_locations_enabled:
        return ""
    try:
        brief = build_brief(
            session,
            workspace.id,
            repo_root,
            title=ticket.title or "",
            description=ticket.description or "",
            criteria=load_criteria(ticket.acceptance_criteria_json),
            total_chars=settings.verified_locations_excerpt_total_chars,
            per_file_chars=settings.verified_locations_excerpt_per_file_chars,
        )
    except Exception as exc:  # noqa: BLE001 - degrades to a block that says so
        logger.warning(
            "Verified-locations brief could not be built for %s: %s",
            ticket.external_id,
            exc,
            exc_info=True,
        )
        return failure(f"{type(exc).__name__}: {exc}")
    return render(brief, block_chars=settings.verified_locations_block_chars)
