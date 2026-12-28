"""What a canary's prompts lost, kept on its row so the purge does not erase it.

A run whose prompt was cut, or quoted a threshold nothing resolved, says so as
an artifact on its ticket (`agents.executors.prompt_reports`). A canary that
passes deletes its tickets with every row under them, so those artifacts went
with it: on 2026-12-15 seven canaries passed in workspaces where `visual_qa`'s
role rendered past its cap, and nothing but an untimestamped log line was left.
The canary is the run whose job is to notice that, so a pass now carries it.
"""

from __future__ import annotations

import json
import logging
from collections import Counter

from loregarden.models.domain import Artifact, ArtifactKind, Ticket
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: The title each prompt-loss artifact starts with, before ` — <stage>`.
TRUNCATED_TITLE = "Prompt truncated"
UNRESOLVED_TITLE = "Unresolved threshold"
UNCONSUMED_TITLE = "Unconsumed prompt context"
_TITLE_SEPARATOR = " — "

#: Each loss is one ` - ` line in the artifact's message, as `describe()` wrote it.
_DETAIL_PREFIX = " - "


def _losses(artifact: Artifact) -> list[tuple[str, str]]:
    """``(stage, detail)`` for each loss one artifact reports."""
    prefix, _, stage = artifact.title.partition(_TITLE_SEPARATOR)
    if prefix not in (TRUNCATED_TITLE, UNRESOLVED_TITLE, UNCONSUMED_TITLE):
        return []
    try:
        message = str(json.loads(artifact.content_json).get("message", ""))
    except (ValueError, AttributeError) as exc:
        logger.warning("Canary artifact %s has unreadable content: %s", artifact.id, exc)
        return [(stage, f"{prefix} (its detail could not be read)")]
    details = [
        line[len(_DETAIL_PREFIX) :]
        for line in message.splitlines()
        if line.startswith(_DETAIL_PREFIX)
    ]
    return [(stage, detail) for detail in details] or [(stage, prefix)]


def prompt_losses_note(session: Session, tickets: list[Ticket]) -> str:
    """One line naming each distinct loss across ``tickets``' runs, or "" when none.

    One line because the Canary section renders a night's cause as a single
    paragraph. The same cut repeats on every run of a stage, so losses are
    counted rather than listed per run.
    """
    ids = [ticket.id for ticket in tickets]
    if not ids:
        return ""
    artifacts = session.exec(
        select(Artifact).where(
            col(Artifact.ticket_id).in_(ids), Artifact.kind == ArtifactKind.ERROR
        )
    ).all()
    counted: Counter[tuple[str, str]] = Counter()
    runs: set[str] = set()
    for artifact in artifacts:
        found = _losses(artifact)
        counted.update(found)
        if found:
            runs.add(artifact.run_id or artifact.id)
    if not counted:
        return ""
    listed = "; ".join(
        f"{stage or 'a run'} ×{count}: {detail}"
        for (stage, detail), count in sorted(counted.items())
    )
    return f"Its prompts lost content in {len(runs)} run(s) — {listed}."
