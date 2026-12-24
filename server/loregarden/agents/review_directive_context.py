"""The review directive, gated to a lane and made safe for a prompt.

Thin on purpose, the way `verified_locations_context` is. Everything that
decides *what* the directive says lives in `services/review_directive/`; this
module decides three things:

1. **Who gets it.** The four review lanes, as a `frozenset` of agent ids rather
   than a `stage_key` test (the precedent is `finding_bar.JUDGING_AGENTS`).
   Several agents run on the `review` stage, and handing an implementer a block
   telling it what not to report is the opposite of the intent.
2. **What the diff was.** `review_dispatch.changed_paths_outside_stage` is the
   one derivation of the changed paths, and it returns `None` for *unknown* and
   `set()` for *genuinely empty*. Both are passed through untouched; collapsing
   them with `or set()` is one character and makes "nothing was known" render as
   "everything was filtered out".
3. **What a failure looks like.** This function never raises, and never returns
   `""` on failure. `""` means one thing only: this prompt is not a lane's. A
   failure returns a short block saying it could not be built, logged at
   `warning` — because a caught exception returning `""` would silently remove
   the negative list, the budget and the severity table at once, and the prompt
   would still read as complete.
"""

from __future__ import annotations

import logging
from pathlib import Path

from loregarden.models.domain import AgentRun, Ticket, Workspace
from loregarden.services.review_directive import review_directive_block
from loregarden.services.review_dispatch import changed_paths_outside_stage
from sqlmodel import Session

logger = logging.getLogger(__name__)

HEADING = "## Review directive (what a gate already asserts, and what it does not)"

#: The review lanes, every one of them in `finding_bar.JUDGING_AGENTS`. Gated on
#: the agent id, never the stage key.
REVIEW_LANES = frozenset({"architecture_reviewer", "security_reviewer", "static_qa", "visual_qa"})


def build_review_directive_context(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    repo_root: Path,
    run: AgentRun,
) -> str:
    """The directive's body for this run, or "" when this prompt is not a lane's."""
    if run.agent_id not in REVIEW_LANES:
        return ""
    try:
        changed = changed_paths_outside_stage(session, ticket, run.stage_key or "")
        return review_directive_block(
            run.agent_id, changed, repo_root, workspace_slug=workspace.slug
        )
    except Exception as exc:  # noqa: BLE001 - degrades to a block that says so
        logger.warning(
            "Review directive could not be built for %s (%s): %s",
            ticket.external_id,
            run.agent_id,
            exc,
            exc_info=True,
        )
        return (
            "This block could not be built for this run, so treat nothing below as "
            f"covered by a gate: {exc.__class__.__name__}: {exc}. Report what you find, "
            "and say in your report that the directive was unavailable."
        )


__all__ = ["HEADING", "REVIEW_LANES", "build_review_directive_context"]
