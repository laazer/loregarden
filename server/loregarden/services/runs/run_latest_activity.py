"""What a running agent last said, and how long it has been quiet.

The Home "Running now" cards and the sidebar's Running rows said only "running ·
9m 7s". A run making progress and a run hung for nine minutes look the same
there. blob-sprite-studio-190's generate stage looked stuck while it was
producing a sheet every few minutes, and the only way to tell was to open its
log.

So a slot card carries the run's latest line worth reading, and the seconds
since the run wrote *anything* (reasoning included). Over 14 days of live runs,
112 of 920 had a gap of more than five minutes between log lines, and 73 had one
of more than ten minutes. Long image generations and test suites write nothing
while they run, so silence alone is not a hang. The client decides when quiet
becomes worth flagging; this module only measures it.
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.dot_line import ERR, OUT, SYS, TOOL, clip
from loregarden.models.domain import RunLogLine
from loregarden.models.domain.enums import comparable_utc, utcnow
from sqlmodel import Session, col, select

#: Lines a person reads as what the agent is doing. Reasoning is left out: it is
#: long and written to itself, and the answer that follows says the same thing
#: plainly. It still counts as activity for the quiet clock.
_SAID_TAGS = (OUT.name, TOOL.name, ERR.name, SYS.name)

#: Room for a sentence on a card. The card clips it further with an ellipsis.
ACTIVITY_CHARS = 160


@dataclass(frozen=True)
class RunActivity:
    """The run's latest readable line, and the seconds since it last wrote one."""

    text: str
    quiet_seconds: int


def latest_activity(session: Session, run_id: str) -> RunActivity | None:
    """The run's activity, or None when it has written no log line yet."""
    last = session.exec(
        select(RunLogLine)
        .where(RunLogLine.run_id == run_id)
        .order_by(col(RunLogLine.seq).desc())
        .limit(1)
    ).first()
    if last is None:
        return None
    said = session.exec(
        select(RunLogLine)
        .where(RunLogLine.run_id == run_id)
        .where(col(RunLogLine.tag).in_(_SAID_TAGS))
        .order_by(col(RunLogLine.seq).desc())
        .limit(1)
    ).first()
    text = said.text.strip().splitlines()[0] if said and said.text.strip() else ""
    quiet = (utcnow() - comparable_utc(last.created_at)).total_seconds()
    return RunActivity(text=clip(text, ACTIVITY_CHARS), quiet_seconds=max(0, int(quiet)))
