"""The scenario's recent activity, and its agents' observed run history.

Two shapes, both of them things the scenario simply did not have:

1. **Recent activity.** The workspace dashboard's "since you were away" digests
   `domain_events`, and the scenario had none, so every render of it was the
   empty state. Calibrated from the live log (read-only) over the 14 days to
   2026-10-17, per workspace: how many tickets something happened to, and how
   many of each digested kind. Stamped relative to build time, so a "last 14
   days" read always finds them.
2. **Agents, and how their runs ended.** Agent Studio's index ranks every agent
   by the observed four-rung ladder, and the scenario created no studio `Agent`
   rows and almost no runs — so `/api/studio/agents` over it listed only the
   built-in registry and `/api/studio/agent-run-stats` had nothing to rank
   (lg-verdict-outcome-137, S3 and U4). Two of the four rungs were unreachable
   from anything the scenario recorded: it emitted `GATE_EVALUATED` only with
   `outcome=failed` and no fix tier, and no `ORCHESTRATOR_DECISION` at all, so
   `passed_after_autofix` and `blocked` could not be observed however the pass
   was written. Every grade here comes from a recorded signal the settle pass
   reads for itself; nothing writes `observed_outcome` directly.

Split from `prod_shape` (near its size cap); `build_prod_shape` calls both.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel
from sqlmodel import Session, col, select

from loregarden.agents.registry import list_agents as list_builtin_agents
from loregarden.models.domain import (
    ActivityHighlightKind,
    AgentRun,
    Artifact,
    DomainEvent,
    EventType,
    GateFixTier,
    GateOutcome,
    OrchestratorDecision,
    OutcomeRung,
    RunStatus,
    StageCompletionOutcome,
    StudioAgent,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.rework_feedback import (
    REWORK_FEEDBACK_KIND,
    rework_feedback_artifact_title,
)

#: Run codes this history writes. The worked history uses `run_w`.
_RUN_CODE_PREFIX = "run_o"
#: Where the added run history sits: after the worked history the scenario
#: already holds, so neither closes the other's stage windows.
_RUN_EPOCH = datetime(2026, 11, 1, tzinfo=timezone.utc)


class ActivityShape(BaseModel):
    #: Tickets with at least one digested event in the window.
    tickets: int
    kinds: dict[ActivityHighlightKind, int]


#: Measured 2026-10-17 from `domain_events`, the 14 days before (read-only).
ACTIVITY_CALIBRATION: dict[str, ActivityShape] = {
    "loregarden": ActivityShape(
        tickets=405,
        kinds={
            ActivityHighlightKind.CREATED: 361,
            ActivityHighlightKind.MOVED: 168,
            ActivityHighlightKind.LANDED: 50,
            ActivityHighlightKind.LANDING_FAILED: 10,
            ActivityHighlightKind.RUN_FAILED: 54,
            ActivityHighlightKind.GATE_FAILED: 6,
            ActivityHighlightKind.APPROVAL_REQUESTED: 147,
        },
    ),
    "blobert": ActivityShape(
        tickets=13,
        kinds={
            ActivityHighlightKind.CREATED: 5,
            ActivityHighlightKind.MOVED: 4,
            ActivityHighlightKind.LANDING_FAILED: 2,
            ActivityHighlightKind.RUN_FAILED: 7,
            ActivityHighlightKind.APPROVAL_REQUESTED: 16,
        },
    ),
}
WINDOW = timedelta(days=14)
_STAGES = ["review", "implement", "spec", "plan", "script_review"]


def _event(kind: ActivityHighlightKind, rng: random.Random) -> tuple[EventType, dict]:
    stage = rng.choice(_STAGES)
    match kind:
        case ActivityHighlightKind.CREATED:
            return EventType.TICKET_CREATED, {}
        case ActivityHighlightKind.MOVED:
            state = rng.choice([TicketState.IN_PROGRESS, TicketState.DONE, TicketState.BLOCKED])
            return EventType.TICKET_STATE_CHANGED, {"state": state.value}
        case ActivityHighlightKind.LANDED:
            return EventType.TICKET_LANDED, {"ok": True, "target": "main"}
        case ActivityHighlightKind.LANDING_FAILED:
            return EventType.TICKET_LANDED, {"ok": False, "target": "main"}
        case ActivityHighlightKind.STAGE_REJECTED:
            return EventType.STAGE_COMPLETED, {
                "outcome": StageCompletionOutcome.REJECT.value,
                "stage_key": stage,
            }
        case ActivityHighlightKind.RUN_FAILED:
            return EventType.AGENT_RUN_COMPLETED, {"status": RunStatus.FAILED.value}
        case ActivityHighlightKind.GATE_FAILED:
            return EventType.GATE_EVALUATED, {
                "outcome": GateOutcome.FAILED.value,
                "stage_key": stage,
            }
        case ActivityHighlightKind.APPROVAL_REQUESTED:
            return EventType.APPROVAL_REQUESTED, {"stage_key": stage}


def add_activity(session: Session, rng: random.Random, event_id: Callable[[str, int], str]) -> int:
    """Write the calibrated events and return how many the scenario holds.

    Idempotent by id (`event_id`, the scenario's `prod_shape_id`), so a second
    build writes nothing and still reports the same total.
    """
    now = utcnow()
    total = 0
    for slug, shape in ACTIVITY_CALIBRATION.items():
        workspace = session.exec(select(Workspace).where(Workspace.slug == slug)).one()
        total += sum(shape.kinds.values())
        if session.get(DomainEvent, event_id(f"{slug}/activity", 0)) is not None:
            continue
        ids = sorted(
            session.exec(select(Ticket.id).where(Ticket.workspace_id == workspace.id)).all()
        )
        chosen = rng.sample(ids, min(shape.tickets, len(ids)))
        # Distinct, spread offsets: the digest orders tickets by their newest event.
        step = WINDOW / (len(chosen) + 1)
        latest = {ticket_id: now - step * (n + 1) for n, ticket_id in enumerate(chosen)}
        slot = 0
        for kind, count in shape.kinds.items():
            for _ in range(count):
                ticket_id = chosen[slot % len(chosen)]
                slot += 1
                event_type, payload = _event(kind, rng)
                session.add(
                    DomainEvent(
                        id=event_id(f"{slug}/activity", slot - 1),
                        type=event_type,
                        workspace_id=workspace.id,
                        ticket_id=ticket_id,
                        payload_json=json.dumps(payload),
                        created_at=latest[ticket_id] - timedelta(seconds=slot),
                    )
                )
    session.commit()
    return total


class AgentRunShape(BaseModel):
    """What the Agents index is rendered over, measured rather than invented."""

    #: Agents the index lists, and how many of them have ever run.
    agents: int
    agents_with_runs: int
    #: Finished runs across all of them.
    finished_runs: int
    #: Share of graded runs on each rung, and the share carrying no rung at all.
    rung_shares: dict[OutcomeRung, float]
    ungraded_share: float


#: Measured live, read-only, 2026-12-06. The agent and run counts come from
#: `studio_agents` + the registry and from `agent_runs`; the rung shares come
#: from the 15,713 graded `learning_applications` rows the ladder has settled
#: (11,781 clean_pass, 1,282 blocked, 1,260 rerouted, 30 passed_after_autofix,
#: and 1,180 carrying no rung).
#:
#: `passed_after_autofix` really is two tenths of one percent. That is why the
#: index has one dominant-rung column rather than four per-rung ones: three of
#: them would print 0 on nearly every row.
AGENT_RUN_CALIBRATION = AgentRunShape(
    agents=34,
    agents_with_runs=30,
    finished_runs=7334,
    rung_shares={
        OutcomeRung.CLEAN_PASS: 0.7498,
        OutcomeRung.PASSED_AFTER_AUTOFIX: 0.0019,
        OutcomeRung.REROUTED: 0.0802,
        OutcomeRung.BLOCKED: 0.0816,
    },
    ungraded_share=0.0751,
)
#: Custom (non-registry) agents, so the index lists the measured 34 rather than
#: only the built-ins. Named for the ones live: the index is a table of agents,
#: and a table whose rows all come from one source is not its real shape.
#: Never a registry slug: the built-ins already list it, and its runs would repeat.
CUSTOM_AGENTS = ["godot-ddd-migrator", "lore-writer"]
#: Stage keys the added runs are spread across. Enough of them that no ticket
#: carries two runs of the same stage, which would read as a retry to the
#: workflow monitor and change a figure this ticket is not about.
_RUN_STAGES = [
    "triage",
    "plan",
    "plan-synthesis",
    "ui-design",
    "spec",
    "test-design",
    "test-break",
    "implement",
    "verify",
    "review",
    "integration-merge",
    "gate",
    "land",
    "learning",
    "retrospective",
]
#: How much of an agent's non-clean history lands on its dominant rung. Agents
#: alternate which rung that is, because an index column that printed one label
#: on every row would answer nothing — and a scenario cannot show that it does
#: not unless its agents genuinely differ.
_DOMINANT_SHARE = 0.6


def _run_budgets(agents: int, total: int) -> list[int]:
    """Finished runs per agent, heaviest first, summing to `total`.

    A decaying spread rather than an even one: live, the busiest agent has 347
    finished runs and the two quietest have exactly one, and it is those two
    the credible interval exists for. The last agent is pinned to one run so
    that case is always in the scenario.
    """
    weights = [1.0 / (index + 1) ** 0.35 for index in range(agents)]
    scale = (total - 1) / sum(weights[:-1])
    budgets = [max(1, round(weight * scale)) for weight in weights[:-1]] + [1]
    budgets[0] += total - sum(budgets)
    return budgets


def _autofix_per_agent(agents: int) -> list[int]:
    """One `passed_after_autofix` run each to as many agents as the share allows.

    Two tenths of one percent is 14 runs in 7,334, so spreading them is the only
    way more than one agent has ever seen the rung at all.
    """
    total = round(AGENT_RUN_CALIBRATION.finished_runs * 0.0019)
    return [1 if index < total else 0 for index in range(agents)]


def _outcome_plan(budget: int, blocked_dominant: bool, autofix: int) -> list[OutcomeRung | None]:
    """One agent's runs as a list of what each should be graded, `None` = ungraded."""
    shares = AGENT_RUN_CALIBRATION.rung_shares
    ungraded = round(budget * AGENT_RUN_CALIBRATION.ungraded_share)
    non_clean = round(budget * (shares[OutcomeRung.REROUTED] + shares[OutcomeRung.BLOCKED]))
    heavy = round(non_clean * _DOMINANT_SHARE)
    blocked = heavy if blocked_dominant else non_clean - heavy
    rerouted = non_clean - blocked
    planned = (
        [OutcomeRung.BLOCKED] * blocked
        + [OutcomeRung.REROUTED] * rerouted
        + [OutcomeRung.PASSED_AFTER_AUTOFIX] * autofix
        + [None] * ungraded
    )[:budget]
    return planned + [OutcomeRung.CLEAN_PASS] * (budget - len(planned))


def _agent_slugs() -> list[str]:
    """Every agent the index lists: the built-in registry, then the custom rows."""
    return sorted(agent["id"] for agent in list_builtin_agents()) + CUSTOM_AGENTS


def _add_studio_agents(session: Session, agent_id: Callable[[str, int], str]) -> None:
    """The custom agents, so the index is not a table of one source's rows."""
    for index, slug in enumerate(CUSTOM_AGENTS):
        row_id = agent_id("studio-agent", index)
        if session.get(StudioAgent, row_id) is not None:
            continue
        session.add(
            StudioAgent(
                id=row_id,
                slug=slug,
                name=slug.replace("-", " ").title(),
                description=f"Scenario agent: {slug}",
                role_body=f"# {slug}\n\nScenario role body.\n",
                created_at=_RUN_EPOCH,
                updated_at=_RUN_EPOCH,
            )
        )


def _ticket_pools(session: Session) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(finished, unfinished) tickets as (id, workspace_id), deterministically ordered.

    Finished tickets are what makes a run gradable with its window still open —
    the settle pass grades a run whose ticket has finished even when its stage
    never re-ran. Unfinished ones are where the ungraded population lives.
    """
    # The worked history is the one ticket calibrated to the live p90 — 33 runs
    # and 172 artifact rows on one ticket — and adding runs to it would make
    # that figure something else. Any ticket that already carries a run is left
    # alone for the same reason.
    # Tickets some OTHER history already placed runs on, identified by run code
    # rather than by "carries any run": on a rebuild this function's own runs
    # are already there, and excluding their tickets too would empty the pool.
    # A workspace-scoped run carries no ticket, and `NOT IN (NULL, …)` is NULL
    # for every row, so one would empty it as well.
    worked = {
        ticket_id
        for ticket_id, run_code in session.exec(select(AgentRun.ticket_id, AgentRun.run_code)).all()
        if ticket_id is not None and not run_code.startswith(_RUN_CODE_PREFIX)
    }
    rows = sorted(
        session.exec(
            # An initiative carries no workspace by construction, and a run must,
            # so initiatives are not somewhere a run can be placed.
            select(Ticket.id, Ticket.workspace_id, Ticket.state).where(
                col(Ticket.workspace_id).is_not(None), col(Ticket.id).not_in(worked)
            )
        ).all(),
        key=lambda row: row[0],
    )
    finished = [(id_, ws) for id_, ws, state in rows if ws and state in CLOSED_TICKET_STATES]
    unfinished = [(id_, ws) for id_, ws, state in rows if ws and state not in CLOSED_TICKET_STATES]
    return finished, unfinished


def _slot(pool: list[tuple[str, str]], index: int) -> tuple[str, str, str, int]:
    """Place run `index` on a (ticket, stage, attempt) nothing else uses.

    At most two runs share one (ticket, stage), which keeps every ticket below
    the workflow monitor's repeat floor of three — the scenario must not grow a
    thrash finding to show an outcome ladder.
    """
    ticket_id, workspace_id = pool[index % len(pool)]
    rest = index // len(pool)
    return ticket_id, workspace_id, _RUN_STAGES[rest % len(_RUN_STAGES)], rest // len(_RUN_STAGES)


def _signal(session: Session, run, rung: OutcomeRung, event_id: Callable[[str, int], str], n: int):
    """Record what makes `run` observable as `rung`, as the control plane would.

    Nothing here writes `observed_outcome`: the settle pass reads these back and
    derives the rung itself, which is what makes the scenario evidence that the
    ladder works rather than a copy of its answer.
    """
    at = run.started_at + timedelta(minutes=1)
    if rung is OutcomeRung.BLOCKED:
        payload = {
            "stage_key": run.stage_key,
            "decision": OrchestratorDecision.CLASSIFIED_BLOCK.value,
        }
        session.add(
            DomainEvent(
                id=event_id("outcome-block", n),
                type=EventType.ORCHESTRATOR_DECISION,
                workspace_id=run.workspace_id,
                ticket_id=run.ticket_id,
                payload_json=json.dumps(payload),
                created_at=at,
            )
        )
    elif rung is OutcomeRung.PASSED_AFTER_AUTOFIX:
        # Both tiers, because both are a fix before the pass: 39 live gate
        # events are AGENT against 40 MECHANICAL, and grading the AGENT ones a
        # clean pass is the defect this ticket's lift fixes.
        tier = GateFixTier.AGENT if n % 2 else GateFixTier.MECHANICAL
        session.add(
            DomainEvent(
                id=event_id("outcome-autofix", n),
                type=EventType.GATE_EVALUATED,
                workspace_id=run.workspace_id,
                ticket_id=run.ticket_id,
                payload_json=json.dumps(
                    {
                        "stage_key": run.stage_key,
                        "outcome": GateOutcome.PASSED.value,
                        "fix_tier": tier.value,
                    }
                ),
                created_at=at,
            )
        )
    elif rung is OutcomeRung.REROUTED:
        session.add(
            Artifact(
                id=event_id("outcome-reroute", n),
                ticket_id=run.ticket_id,
                kind=REWORK_FEEDBACK_KIND,
                title=rework_feedback_artifact_title(run.stage_key),
                created_at=at,
            )
        )


def add_agent_outcomes(session: Session, event_id: Callable[[str, int], str]) -> AgentRunShape:
    """Give the scenario's agents a run history the index can rank, and return its shape.

    Idempotent by id, like the rest of the scenario: a second build writes
    nothing and reports the same shape.
    """
    _add_studio_agents(session, event_id)
    slugs = _agent_slugs()
    # The custom agents are among those with runs, and four built-ins have
    # none: live, 30 of the 34 have ever run, and an index whose every row
    # carries runs cannot show the "never" cell U4 specifies.
    with_runs = slugs[: AGENT_RUN_CALIBRATION.agents_with_runs - len(CUSTOM_AGENTS)]
    with_runs += CUSTOM_AGENTS
    budgets = _run_budgets(len(with_runs), AGENT_RUN_CALIBRATION.finished_runs)
    autofix = _autofix_per_agent(len(with_runs))
    finished, unfinished = _ticket_pools(session)
    # Read once rather than `session.get` per run: each get autoflushed the run
    # before it and issued its own SELECT, about half of the whole build.
    existing = set(session.exec(select(AgentRun.id)).all())
    graded_n, ungraded_n = 0, 0
    for index, (slug, budget) in enumerate(zip(with_runs, budgets, strict=True)):
        for position, rung in enumerate(_outcome_plan(budget, index % 2 == 0, autofix[index])):
            pool, n = (finished, graded_n) if rung is not None else (unfinished, ungraded_n)
            ticket_id, workspace_id, stage, attempt = _slot(pool, n)
            run_id = event_id("outcome-run", f"{slug}-{position}")
            if run_id not in existing:
                run = AgentRun(
                    id=run_id,
                    run_code=f"{_RUN_CODE_PREFIX}{n:05d}",
                    ticket_id=ticket_id,
                    workspace_id=workspace_id,
                    agent_id=slug,
                    stage_key=stage,
                    status=RunStatus.SUCCEEDED,
                    created_at=_RUN_EPOCH + timedelta(days=attempt * 30, hours=attempt),
                    started_at=_RUN_EPOCH + timedelta(days=attempt * 30, hours=attempt),
                    finished_at=_RUN_EPOCH + timedelta(days=attempt * 30, hours=attempt, minutes=9),
                )
                session.add(run)
                if rung is not None:
                    _signal(session, run, rung, event_id, n)
            if rung is None:
                ungraded_n += 1
            else:
                graded_n += 1
    session.commit()
    return AGENT_RUN_CALIBRATION
