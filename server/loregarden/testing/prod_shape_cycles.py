"""Attempt history for the scenario's finished pieces, at production's proportions.

`lg-cycles-one-2852` AC1, and CLAUDE.md's "a new kind of data gets a place in
the scenario".

Cycles are computed from `agent_runs` against the piece's own pinned
`WorkflowInstance`. The scenario carried neither at the volume that unit needs:
measured on the built scenario before this module, 1040 tickets and 366 DONE,
but **33 agent runs on 1 ticket** and 5 workflow instances — so every finished
piece reported 0.0 (no runs) or None (no instance), and
`test_prod_shape_finished_pieces_cluster_at_one` could not distinguish a
correct unit from a broken one. A scenario that disagrees with production is
worse than none.

What is reproduced, from the plan's read-only measurement of the live database
(see `CYCLE_CALIBRATION`): nearly every finished piece is pinned to a workflow
instance; a small share have no runs at all and so honestly cost 0.0; and
**64% of the rest come out at exactly 1.0 cycle**, the remainder landing on 1/9
increments because the default template has nine attemptable stages of ten.

One run per attemptable stage is what makes a clean trip exactly 1.0, so the
stages are read back through `resolve_ticket_stages` after the instance is
pinned rather than assumed — a hardcoded stage list here would silently stop
matching the seeded template and take the calibration with it.

Rows are inserted in one flush per piece's worth of runs and committed once at
the end: ~3,000 runs through a committing factory is minutes, and this builds
inside a session-scoped fixture every suite waits on.
"""

from __future__ import annotations

import json
import random
from datetime import timedelta
from typing import Any

from pydantic import BaseModel
from sqlmodel import Session, col, select

from loregarden.models.domain import (
    AgentRun,
    RunStatus,
    RunUsageStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services.cycle_accounting import names_an_agent
from loregarden.services.workflow_service import resolve_ticket_stages


class CycleShape(BaseModel):
    """The attempt-history proportions the scenario reproduces.

    Re-measure and re-date when production drifts. Its own date because the
    rest of `CALIBRATION` is older, and re-measuring one shape must not
    silently re-date another.
    """

    measured: str
    #: Finished tickets that resolve a workflow instance, live: 624 of 624
    #: measured had one, so a finished piece without one is not a shape worth
    #: reproducing — the pieces that report None live are the ones whose
    #: workflow is disabled, which the scenario carries separately.
    instance_share: float
    #: Finished pieces with a workflow instance and no runs at all: they really
    #: cost 0.0, and the figure exists in the data rather than being invented.
    no_runs_share: float
    #: Of the pieces that have runs, those at exactly 1.0 cycle.
    straight_through_share: float
    #: Stages a bouncing piece re-runs, and how often each count occurs. Live,
    #: the common non-1.0 values are 1.222 (two stages), 1.333 (three) and
    #: 1.111 (one) over a nine-stage divisor.
    bounce_weights: dict[int, int]
    #: Tokens one run reports. A share report none, which is the live common
    #: case: 235 of 742 pieces with runs have at least one unmeasured run, so
    #: tokens-per-cycle is None for about a third of them.
    unmeasured_run_share: float


#: Measured read-only on the live database 2026-12-03 over the 624 finished
#: tickets that resolve a workflow instance: 400 at exactly 1.0 (64%), 18 at
#: 0.0 (no runs), then 1.222 (64), 1.333 (19), 1.889 (16), 1.556 (13), 1.111
#: (11), 2.0 (11). 235 of the 742 pieces with runs have an unmeasured run.
CYCLE_CALIBRATION = CycleShape(
    measured="2026-12-03",
    instance_share=1.0,
    no_runs_share=18 / 624,
    straight_through_share=400 / 624,
    bounce_weights={1: 11, 2: 64, 3: 19},
    unmeasured_run_share=235 / 742,
)

_EPOCH_OFFSET_DAYS = 30


class CycleSummary(BaseModel):
    """What this module added, so the scenario can report it."""

    pieces_with_instances: int
    pieces_with_runs: int
    runs: int


def _templates(session: Session) -> dict[str, WorkflowTemplate]:
    """Each workspace's template, falling back to any seeded one.

    The scenario's workspaces are created by `make_workspace`, which does not
    point them at a template, so most of them resolve through the fallback. A
    piece with no template at all would report None cycles, which is the one
    shape this module exists to stop being the whole scenario.
    """
    by_slug: dict[str, WorkflowTemplate] = {}
    templates = {template.id: template for template in session.exec(select(WorkflowTemplate)).all()}
    default = next(iter(templates.values()), None)
    for workspace in session.exec(select(Workspace)).all():
        chosen = templates.get(workspace.workflow_template_id or "") or default
        if chosen is not None:
            by_slug[workspace.id] = chosen
    return by_slug


def _stage_map(stages: list[Any]) -> str:
    return json.dumps([{"key": stage.key, "status": StageStatus.DONE.value} for stage in stages])


def _bounced(rng: random.Random, keys: list[str]) -> list[str]:
    """The stages a bouncing piece re-ran, one extra attempt each."""
    counts = list(CYCLE_CALIBRATION.bounce_weights)
    weights = [CYCLE_CALIBRATION.bounce_weights[count] for count in counts]
    how_many = min(rng.choices(counts, weights=weights, k=1)[0], len(keys))
    return rng.sample(keys, how_many)


def _add_runs(
    session: Session,
    ticket: Ticket,
    attemptable: list[Any],
    rng: random.Random,
    prod_shape_id: Any,
    index: int,
) -> int:
    """One run per attemptable stage, plus a bounce for the minority that bounced.

    One run per attemptable stage is what makes a clean trip exactly 1.0, so
    the number of rows here is the calibration — not a detail of it.
    """
    keys = [stage.key for stage in attemptable]
    trips = list(keys)
    if rng.random() >= CYCLE_CALIBRATION.straight_through_share:
        trips += _bounced(rng, keys)
    by_stage = {stage.key: stage for stage in attemptable}
    written = 0
    for attempt, key in enumerate(trips):
        # Every draw happens before the existence check, never inside the
        # branch that skips an existing row: the rng sequence is what makes the
        # second build write the same figures as the first, and a conditional
        # draw desyncs it for every piece after this one.
        measured = rng.random() >= CYCLE_CALIBRATION.unmeasured_run_share
        input_tokens = rng.randint(8_000, 90_000)
        output_tokens = rng.randint(500, 9_000)
        written += 1
        run_id = prod_shape_id("cycles/run", f"{index}/{attempt}")
        if session.get(AgentRun, run_id) is not None:
            continue
        stage = by_stage[key]
        session.add(
            AgentRun(
                id=run_id,
                run_code=f"{ticket.external_id}-{key}-{attempt}",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id or "",
                agent_id=stage.agent_id or stage.parallel_agents[0].agent_id,
                stage_key=key,
                status=RunStatus.SUCCEEDED,
                usage_status=(RunUsageStatus.MEASURED if measured else RunUsageStatus.UNAVAILABLE),
                input_tokens=input_tokens if measured else None,
                output_tokens=output_tokens if measured else None,
                created_at=ticket.created_at + timedelta(days=_EPOCH_OFFSET_DAYS),
            )
        )
    return written


def add_cycle_history(
    session: Session,
    tickets: list[tuple[str, str, str, TicketState, str | None]],
    rng: random.Random,
    prod_shape_id: Any,
) -> CycleSummary:
    """Pin every finished piece to a workflow instance and give it attempt history.

    Idempotent by id, and the summary is the shape this module *holds* rather
    than the rows this call inserted — a second build over the same database
    must report the same counts, and a row already present is not a row the
    scenario is missing. The rng is drawn for every piece either way, so the
    second build draws the same sequence and writes the same figures.

    A piece that already had an instance from another shape (the one worked
    ticket's history) is left out entirely and counted nowhere, which is stable
    across builds because that shape is built first every time.
    """
    templates = _templates(session)
    finished = [entry for entry in tickets if entry[3] == TicketState.DONE]
    mine = {prod_shape_id("cycles/instance", index) for index in range(len(finished))}
    elsewhere = {
        ticket_id
        for ticket_id, instance_id in session.exec(
            select(WorkflowInstance.ticket_id, WorkflowInstance.id).where(
                col(WorkflowInstance.ticket_id).in_([entry[1] for entry in finished])
            )
        ).all()
        if instance_id not in mine
    }

    pieces: list[tuple[int, Ticket]] = []
    for index, (_slug, ticket_id, _external_id, _state, _parent) in enumerate(finished):
        ticket = session.get(Ticket, ticket_id)
        if ticket is None or ticket_id in elsewhere:
            continue
        template = templates.get(ticket.workspace_id or "")
        if template is None:
            continue
        instance_id = prod_shape_id("cycles/instance", index)
        if session.get(WorkflowInstance, instance_id) is None:
            session.add(
                WorkflowInstance(
                    id=instance_id,
                    ticket_id=ticket_id,
                    template_id=template.id,
                    template_version=template.version,
                    current_stage_key="done",
                    stages_json="[]",
                )
            )
        pieces.append((index, ticket))
    # One commit for every instance: the stage resolution below reads them
    # back per piece, and a commit each turns a 3,000-row build into minutes
    # inside a fixture every suite waits on.
    session.commit()

    with_runs = 0
    runs = 0
    for index, ticket in pieces:
        _, stages = resolve_ticket_stages(session, ticket)
        attemptable = [stage for stage in stages if names_an_agent(stage)]
        if not attemptable:
            continue
        instance = session.get(WorkflowInstance, prod_shape_id("cycles/instance", index))
        if instance is not None:
            instance.stages_json = _stage_map(stages)
            instance.current_stage_key = stages[-1].key
            session.add(instance)
        # A finished piece's workflow is closed, and so is its cursor. The
        # factory leaves both at their defaults, which was invisible while
        # these tickets had no instance to disagree with — pinning one makes
        # `closed_tickets_have_closed_workflows` read every one of them as a
        # violation, which is the invariant working.
        ticket.workflow_stage_key = stages[-1].key
        ticket.workflow_stage_status = StageStatus.DONE
        session.add(ticket)

        if rng.random() < CYCLE_CALIBRATION.no_runs_share:
            # No runs at all: the piece really cost 0.0, which is a value 18 of
            # the 624 live finished tickets already hold.
            continue

        runs += _add_runs(session, ticket, attemptable, rng, prod_shape_id, index)
        with_runs += 1

    session.commit()
    return CycleSummary(pieces_with_instances=len(pieces), pieces_with_runs=with_runs, runs=runs)


__all__ = ["CYCLE_CALIBRATION", "CycleShape", "CycleSummary", "add_cycle_history"]
