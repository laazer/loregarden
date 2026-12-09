"""Stop a source serving a workspace: the other half of attaching one.

What the source already gave that workspace stays: its tickets, findings and
learnings are records of reads that happened. What changes is what it reads for
next: the link goes, the source's project areas in that workspace go (an area
makes its source serve the area's workspace, so keeping one would contradict the
unlink), and a queued pass narrowed to that workspace drops it. A queued pass
narrowed to it alone is refused, since nobody asked for it to read for the rest.
A pass already dispatched finishes as it was briefed; its agent has started.

A source always serves one workspace at least: unlinking the last is refused, and
deleting the source is the way to drop it. Unlinking its home makes the oldest
remaining workspace its home, so turn-taking (`turns.py`) and the carrier parent
follow a workspace it still serves.
"""

from __future__ import annotations

import json

from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.survey_area_tables import SurveyArea, SurveySourceArea
from loregarden.models.domain.survey_enums import SurveyPassStatus, SurveySourceStatus
from loregarden.models.domain.survey_tables import SurveyPass, SurveySource, SurveySourceWorkspace
from loregarden.services.reference_survey.errors import SurveyError, SurveyNotFound
from loregarden.services.reference_survey.queue import (
    OPEN_PASS_STATUSES as _OPEN_PASS,
)
from loregarden.services.reference_survey.queue import (
    resolve_workspaces,
    target_workspaces,
)
from pydantic import BaseModel
from sqlmodel import Session, col, select


class UnserveResult(BaseModel):
    source_id: str
    #: Workspaces the source no longer serves, as asked.
    detached: list[str]
    #: Its home afterwards (changed when the home was unlinked).
    home: str
    #: Queued passes refused because they read only for an unlinked workspace, by ordinal.
    refused_passes: list[int]


def unserve_workspaces(session: Session, source_id: str, slugs: list[str]) -> UnserveResult:
    """Unlink `slugs` from the source; every name is checked before anything is written."""
    source = session.get(SurveySource, source_id)
    if source is None:
        raise SurveyNotFound(f"No survey source {source_id!r}")
    if not slugs:
        raise SurveyError("Name at least one workspace to unlink.")
    name = source.name or source.url
    workspaces = resolve_workspaces(session, slugs)
    served = [w for w, _ in target_workspaces(session, source.id)]
    served_ids = {w.id for w in served}
    not_served = [w.slug for w in workspaces if w.id not in served_ids]
    if not_served:
        raise SurveyError(f"{name} does not serve {', '.join(not_served)}.")
    gone = {w.id for w in workspaces}
    remaining = [w for w in served if w.id not in gone]
    if not remaining:
        raise SurveyError(
            f"{name} must serve at least one workspace; delete the source to drop it entirely."
        )
    for link in session.exec(
        select(SurveySourceWorkspace).where(
            SurveySourceWorkspace.source_id == source.id,
            col(SurveySourceWorkspace.workspace_id).in_(gone),
        )
    ).all():
        session.delete(link)
    for area_link in session.exec(
        select(SurveySourceArea)
        .join(SurveyArea, col(SurveyArea.id) == SurveySourceArea.area_id)
        .where(SurveySourceArea.source_id == source.id, col(SurveyArea.workspace_id).in_(gone))
    ).all():
        session.delete(area_link)
    refused = _narrow_queued(session, source, {w.slug for w in workspaces})
    if refused and source.status is SurveySourceStatus.ACTIVE and not _still_open(session, source):
        source.status = SurveySourceStatus.DONE
    if source.workspace_id in gone:
        # `target_workspaces` lists the home first, then by when each was added.
        source.workspace_id = remaining[0].id
    source.updated_at = utcnow()
    session.add(source)
    session.commit()
    return UnserveResult(
        source_id=source.id,
        detached=[w.slug for w in workspaces],
        home=next(w.slug for w in remaining if w.id == source.workspace_id),
        refused_passes=refused,
    )


def _still_open(session: Session, source: SurveySource) -> bool:
    session.flush()
    return (
        session.exec(
            select(SurveyPass.id).where(
                SurveyPass.source_id == source.id, col(SurveyPass.status).in_(_OPEN_PASS)
            )
        ).first()
        is not None
    )


def _narrow_queued(session: Session, source: SurveySource, slugs: set[str]) -> list[int]:
    refused: list[int] = []
    for survey_pass in session.exec(
        select(SurveyPass).where(
            SurveyPass.source_id == source.id, SurveyPass.status == SurveyPassStatus.QUEUED
        )
    ).all():
        narrowed: list[str] = json.loads(survey_pass.workspaces_json)
        if not narrowed or not slugs.intersection(narrowed):
            continue
        kept = [slug for slug in narrowed if slug not in slugs]
        if kept:
            survey_pass.workspaces_json = json.dumps(kept)
        else:
            survey_pass.status = SurveyPassStatus.REFUSED
            survey_pass.refused_reason = (
                f"Withdrawn: it read only for {', '.join(narrowed)}, which {source.name or source.url} "
                "no longer serves."
            )
            survey_pass.finished_at = utcnow()
            refused.append(survey_pass.ordinal)
        session.add(survey_pass)
    return refused
