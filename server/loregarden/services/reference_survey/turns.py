"""The order queued passes dispatch in: workspaces take turns.

Within one workspace a pass goes by its source's priority, then the oldest pass.
Across workspaces the one served longest ago goes first, so one workspace's
backlog cannot hold the single pass slot while another's sources wait. Ordering
by priority alone did exactly that: "Review now" leaves its source at priority 0,
so every continuation of a loregarden source reviewed that way jumped blobert's
queued initial passes, tick after tick.

A pass belongs to its source's home workspace (`SurveySource.workspace_id`), the
one it was added from.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from itertools import zip_longest

from loregarden.models.domain.survey_enums import SurveyPassStatus, SurveySourceStatus
from loregarden.models.domain.survey_tables import SurveyPass, SurveySource
from sqlalchemy import func
from sqlmodel import Session, col, select


def _last_served(session: Session) -> dict[str, datetime]:
    """Each workspace's most recent dispatch; a workspace never served is absent."""
    rows = session.exec(
        select(SurveySource.workspace_id, func.max(SurveyPass.dispatched_at))
        .join(SurveySource, col(SurveySource.id) == SurveyPass.source_id)
        .where(col(SurveyPass.dispatched_at).is_not(None))
        .group_by(col(SurveySource.workspace_id))
    ).all()
    return {workspace_id: at for workspace_id, at in rows if at is not None}


def queued_in_dispatch_order(session: Session) -> list[tuple[SurveyPass, SurveySource]]:
    """Every queued pass on an admitted source, in the order the feeder takes them.

    The head is what the next tick dispatches. The rest assumes each dispatch
    sends its workspace to the back of the turn order, which is what happens
    when nothing new is queued in between.
    """
    rows = session.exec(
        select(SurveyPass, SurveySource)
        .join(SurveySource, col(SurveySource.id) == SurveyPass.source_id)
        .where(
            SurveyPass.status == SurveyPassStatus.QUEUED,
            SurveySource.status == SurveySourceStatus.ACTIVE,
        )
        .order_by(col(SurveySource.priority), col(SurveyPass.queued_at), col(SurveyPass.ordinal))
    ).all()
    by_workspace: dict[str, list[tuple[SurveyPass, SurveySource]]] = defaultdict(list)
    for survey_pass, source in rows:
        by_workspace[source.workspace_id].append((survey_pass, source))
    served = _last_served(session)
    # Never served first; then served longest ago. Ties keep the order of each
    # workspace's own head, which is the priority-then-age order above.
    turn_order = sorted(
        by_workspace,
        key=lambda ws: (ws in served, served.get(ws, datetime.min)),
    )
    return [
        row
        for round_ in zip_longest(*(by_workspace[ws] for ws in turn_order))
        for row in round_
        if row is not None
    ]
