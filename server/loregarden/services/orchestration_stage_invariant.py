"""Invariant: a builtin orchestration names the stage it is on.

lg-workflow-integrity-3072. The builtin driver dispatched every agent stage
through `OrchestrationService.start_run`, which never wrote the parent's
`current_stage_key`, so a run read as sitting on the stage it began on for its
whole life (`orch_8168ae` said `spec` while implement ran). Baxter's snapshot,
the queue history and the landing check all read that field.

The stage it is on is the stage of its latest agent run (or one of a group
run's covered steps), unless the driver has since moved to an agentless stage
(a human gate or the terminal landing), or stopped on its next stage before
dispatching it (`block_ticket`): a stage none of its runs started on is one the
driver stamped itself, never one it was left behind on. Scoped
to the builtin driver: an external harness may skip a stage, which names a
stage no run started on.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    AgentRun,
    InvariantReentry,
    OrchestrationDriver,
    OrchestrationRun,
    Ticket,
)
from loregarden.services.agent_group_runs import run_covered_keys
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.studio_routing import is_agentless_stage
from loregarden.services.workflow_service import resolve_ticket_stages
from sqlmodel import Session, col, func, select

#: The day after the guard was written: the live server keeps the old cursor
#: until it reloads on the merged build.
_GUARDED_SINCE = date(2026, 12, 8)


def _latest_runs(session: Session) -> list[tuple[OrchestrationRun, AgentRun]]:
    latest = (
        select(
            col(AgentRun.orchestration_run_id).label("orch_id"),
            func.max(AgentRun.started_at).label("started_at"),
        )
        .where(col(AgentRun.orchestration_run_id).is_not(None))
        .group_by(col(AgentRun.orchestration_run_id))
        .subquery()
    )
    rows = session.exec(
        select(OrchestrationRun, AgentRun)
        .join(latest, latest.c.orch_id == OrchestrationRun.id)
        .join(
            AgentRun,
            (col(AgentRun.orchestration_run_id) == OrchestrationRun.id)
            & (col(AgentRun.started_at) == latest.c.started_at),
        )
        .where(OrchestrationRun.driver == OrchestrationDriver.BUILTIN_AUTOPILOT)
        .where(col(OrchestrationRun.current_stage_key) != col(AgentRun.stage_key))
    ).all()
    return [(orch, run) for orch, run in rows]


def _agentless_keys(session: Session, ticket_id: str) -> frozenset[str]:
    ticket = session.get(Ticket, ticket_id)
    if ticket is None:
        return frozenset()
    _, stages = resolve_ticket_stages(session, ticket)
    return frozenset(stage.key for stage in stages if is_agentless_stage(stage))


def _never_ran_there(session: Session, orch: OrchestrationRun) -> bool:
    """The orchestration names a stage none of its runs started on.

    The defect this invariant exists for is a cursor left *behind*, on a stage
    the driver already ran (`orch_8168ae` said `spec` while implement ran). A
    stage no run of it ever started on is one the driver stamped itself:
    `block_ticket` stamps the stage a readiness or missing-input hold stopped
    before dispatching, and the orchestration stays there when that stage is
    requeued. Pointing it back at the previous stage's run rewound a held
    orchestration (lg-workflow-integrity-3267, found by
    `test_stage_machine_properties.py`).
    """
    ran_there = session.exec(
        select(AgentRun.id)
        .where(AgentRun.orchestration_run_id == orch.id)
        .where(AgentRun.stage_key == orch.current_stage_key)
        .limit(1)
    ).first()
    return ran_there is None


def _behind(session: Session) -> list[tuple[OrchestrationRun, AgentRun]]:
    behind = []
    for orch, run in _latest_runs(session):
        if orch.current_stage_key in run_covered_keys(run):
            continue
        if orch.current_stage_key in _agentless_keys(session, orch.ticket_id):
            continue
        if _never_ran_there(session, orch):
            continue
        behind.append((orch, run))
    return behind


def orchestrations_behind_their_runs(session: Session) -> list[Violation]:
    """Builtin orchestrations whose stage is not the one their latest run is on."""
    return [
        Violation(
            subject_id=orch.id,
            ticket_id=orch.ticket_id,
            entered_at=run.started_at,
            detail=(
                f"orchestration {orch.run_code} names '{orch.current_stage_key}' "
                f"but its latest run is on '{run.stage_key}'"
            ),
        )
        for orch, run in _behind(session)
    ]


def follow_the_latest_run(session: Session, violations: Sequence[Violation]) -> int:
    """Point each at its latest run's stage; re-read, since one may have moved."""
    wanted = {violation.subject_id for violation in violations}
    repaired = 0
    for orch, run in _behind(session):
        if orch.id not in wanted:
            continue
        orch.current_stage_key = run.stage_key
        session.add(orch)
        repaired += 1
    session.commit()
    return repaired


ORCHESTRATIONS_NAME_THEIR_STAGE = Invariant(
    name="orchestrations_name_their_stage",
    ticket="lg-workflow-integrity-3072",
    statement=(
        "a builtin orchestration's current_stage_key is its latest run's stage, "
        "or a stage it moved to without running there (agentless, or held before dispatch)"
    ),
    detect=orchestrations_behind_their_runs,
    repair=follow_the_latest_run,
    reentry=InvariantReentry.DEFECT,
    since=_GUARDED_SINCE,
    prevented_by=(
        "server/tests/test_orchestration_stage_cursor.py"
        "::test_the_builtin_driver_names_each_stage_it_dispatches"
    ),
)
