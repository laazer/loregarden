"""What a check would have caught among past runs, before anybody turns it on."""

from __future__ import annotations

from loregarden.models.domain import AgentRun, StudioAgent
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from loregarden.services.agent_rules.check_match import broken_by
from loregarden.services.agent_rules.check_spec import CheckSpec
from loregarden.services.agent_rules.check_view import told
from loregarden.services.agent_rules.matcher import MatchRead
from loregarden.services.agent_rules.past_runs import PastRuns
from loregarden.services.agent_rules.view import (
    AgentRuleBreakRun,
    break_row,
    known_agent,
)
from pydantic import BaseModel
from sqlmodel import Session, col, func, select

#: Runs one try reads, newest first. The person waits on it with the form open,
#: and judging a run can mean following every command it gave.
TRY_RUNS = 1000


class CheckTried(BaseModel):
    #: The runs it would have caught, newest first.
    runs: list[AgentRuleBreakRun]
    #: Runs that left a record to judge it by. 0 is "not measured", not "never".
    measured_count: int
    #: Ended runs there are, and how many of the newest were read.
    ended_count: int
    read_count: int
    #: Of those read, how many no answer covers: what they did is not recorded yet.
    unmeasured_runs: int = 0


def try_check(session: Session, slug: str, spec: CheckSpec, *, every_agent: bool) -> CheckTried:
    known_agent(session, slug)
    slugs = list(session.exec(select(StudioAgent.slug)).all()) if every_agent else [slug]
    ended = session.exec(
        select(func.count())
        .select_from(AgentRun)
        .where(col(AgentRun.agent_id).in_(slugs))
        .where(col(AgentRun.status).in_(tuple(TERMINAL_RUN_STATUSES)))
    ).one()
    caught: list[AgentRuleBreakRun] = []
    measured = 0
    past = PastRuns(session, slugs, newest=TRY_RUNS)
    read = MatchRead(past)
    for run in past:
        broken = broken_by(spec, run, read)
        if broken is None:
            continue
        measured += 1
        if broken:
            caught.append(break_row(session, run, told(spec, run, broken, read)))
    return CheckTried(
        runs=caught,
        measured_count=measured,
        ended_count=ended,
        read_count=min(ended, TRY_RUNS),
        unmeasured_runs=len(past.unmeasured),
    )
