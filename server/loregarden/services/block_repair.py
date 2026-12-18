"""One repair turn for a block an agent can clear, then never another.

A `harness` or `work` block (749) used to stop the ticket until a person asked
what happened, asked for a fix, and requeued by hand. The orchestrator now
spends one visible turn on it: the blocked stage is re-armed with the `repair`
agent pinned and the block in its brief, and the loop re-runs it inline —
the same move `gate_recovery` makes for a failing gate. `fixed` is that rerun
passing; `reroute` and `escalate` are its ordinary `needs_rework` / `blocked`
reports, and a `blocked` from the repair agent hands the block to a person
with the kind it named (750).

Caps, each a fact rather than a counter: the rerun is a dispatch of the stage,
so the retry budget charges it; a block raised by the repair agent itself is
never repaired again; a stage that already had its repair since the last
human requeue does not get another. Every step is an `OrchestratorDecision`.

The monitor keeps its rule — it never dispatches an agent. This runs inside
an orchestration, on the run's own `auto_repair` dial.

`offer_repair` has exactly one caller, `block_settlement.settle_block`, and
`test_block_settlement` fails any other (802): a block writer that classified
without offering the repair turn is the defect that module exists to close, so
the pair must not come apart. This module decides whether the turn can be armed
and *says why not*; recording that answer is the settlement's job, so there is
exactly one decision per block.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from loregarden.agents.registry import REPAIR_AGENT_ID, get_agent
from loregarden.core.workflow_terminal import find_terminal_stage
from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ArtifactKind,
    BlockKind,
    OrchestrationRun,
    OrchestratorDecision,
    StageReportStatus,
    StageStatus,
    Ticket,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.repair_brief import arm_repair_turn
from loregarden.services.studio_routing import repair_pin_applies
from loregarden.services.workflow_service import resolve_ticket_stages
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: The kinds an agent can clear. A decision or a person's hands are not.
REPAIRABLE_KINDS = frozenset({BlockKind.HARNESS, BlockKind.WORK})


@dataclass(frozen=True)
class RepairOffer:
    """Whether the stage was re-armed for its repair turn, and why when it was not.

    `reason` is never empty on a refusal: it is the sentence a person reads on
    the history rail, and the whole point of 802 is that a block which got no
    repair says so out loud instead of looking handled.
    """

    armed: bool
    reason: str = ""


def _latest_repair_run(session: Session, ticket: Ticket, stage_key: str) -> AgentRun | None:
    return session.exec(
        select(AgentRun)
        .where(
            AgentRun.ticket_id == ticket.id,
            AgentRun.stage_key == stage_key,
            AgentRun.agent_id == REPAIR_AGENT_ID,
        )
        .order_by(AgentRun.created_at.desc())
    ).first()


def _latest_human_requeue(session: Session, ticket: Ticket, stage_key: str) -> Artifact | None:
    return session.exec(
        select(Artifact)
        .where(
            Artifact.ticket_id == ticket.id,
            Artifact.kind == ArtifactKind.CONTEXT,
            Artifact.title == f"Requeued — {stage_key}",
        )
        .order_by(Artifact.created_at.desc())
    ).first()


def repair_already_spent(session: Session, ticket: Ticket, stage_key: str) -> bool:
    """One repair per block: a stage keeps its repair until a person requeues it."""
    last = _latest_repair_run(session, ticket, stage_key)
    if last is None:
        return False
    requeue = _latest_human_requeue(session, ticket, stage_key)
    return requeue is None or requeue.created_at <= last.created_at


def repair_turns_spent(session: Session, ticket: Ticket, stage_key: str) -> int:
    """How many repair turns this stage has had since a person last requeued it.

    `repair_already_spent` is this capped at one, which is the block repair's
    own rule. The landing resolver counts instead, because the operator sets
    its cap (`max_conflict_resolve_attempts`) in the git automation panel.
    """
    requeue = _latest_human_requeue(session, ticket, stage_key)
    query = select(AgentRun.id).where(
        AgentRun.ticket_id == ticket.id,
        AgentRun.stage_key == stage_key,
        AgentRun.agent_id == REPAIR_AGENT_ID,
    )
    if requeue is not None:
        query = query.where(AgentRun.created_at > requeue.created_at)
    return len(session.exec(query).all())


def repair_pinned(ticket: Ticket, stage_key: str) -> bool:
    """The loop's question after a dispatch: is a repair rerun of this stage
    waiting? True only until the dispatch consumes the pin."""
    return (
        ticket.workflow_stage_key == stage_key
        and ticket.workflow_stage_status is StageStatus.PENDING
        and (ticket.next_agent or "") == REPAIR_AGENT_ID
    )


def conflict_refusal(stage_key: str) -> str:
    """Why a checkout conflict gets no repair turn, in the words the history shows."""
    return (
        f"'{stage_key}' could not start: the ticket's branch conflicts with the work it "
        "must take first. A repair turn would re-run the stage into the same checkout, so "
        "none was spent; the merge turn resolves it on a later dispatch while its attempts "
        "last, and a person after that."
    )


def is_terminal_stage_key(stages: list[WorkflowStageDef] | None, stage_key: str) -> bool:
    """Whether `stage_key` is the stage that ends the workflow, where no agent runs.

    A block there is a landing that did not happen. Running the stage again
    lands the same tree and is refused the same way, and a repair pin has
    nothing to dispatch: the orchestrator finalizes that stage, it never runs
    an agent on it.
    """
    terminal = find_terminal_stage(stages or [])
    return terminal is not None and terminal.key == stage_key


def blocked_on_terminal_stage(session: Session, ticket: Ticket) -> bool:
    """`is_terminal_stage_key` for the stage the ticket's cursor is blocked on."""
    _, stages = resolve_ticket_stages(session, ticket)
    return is_terminal_stage_key(stages, ticket.workflow_stage_key)


def _terminal_refusal(stage_key: str) -> str:
    return (
        f"'{stage_key}' is the terminal stage: no agent runs there, and running it again "
        "lands the same tree. Fix what refused the landing on the branch, then requeue; "
        "blocked for a person."
    )


def _not_repairable(stage_key: str, kind: BlockKind) -> str:
    """Why a kind no agent turn clears gets none, naming what clears it instead."""
    if kind is BlockKind.CONFLICT:
        return conflict_refusal(stage_key)
    return (
        f"A {kind.value} block on '{stage_key}' is not one an agent can clear; it waits "
        "for a person."
    )


def repair_brief(stage_key: str, kind: BlockKind, message: str) -> str:
    return (
        f"The '{stage_key}' stage blocked and the orchestrator classified the block as "
        f"'{kind.value}' — one an agent can clear. You are its one repair turn: reproduce the "
        f"block, fix its cause, then finish this stage's own work and report `pass`. If what "
        f"you find is a decision or needs a person's hands, report `blocked` with that "
        f"`blocked_kind` instead — there will be no second repair.\n\n{message}"
    )


def _run_refusal(
    orch_run: OrchestrationRun | None, stages: list[WorkflowStageDef], stage_key: str
) -> str:
    """Why no repair turn can run for this block at all, before its kind is read; "" if one can."""
    # First: a landing is refused from `finalize_workflow`, which has no run to
    # pass, and "recorded outside an orchestration run" was the wrong reason.
    if is_terminal_stage_key(stages, stage_key):
        return _terminal_refusal(stage_key)
    if orch_run is None:
        return (
            f"The block on '{stage_key}' was recorded outside an orchestration run, so there "
            "is no orchestrator to spend a repair turn; it waits for a person."
        )
    if not orch_run.auto_repair:
        return (
            f"Auto-repair is off for this run, so the block on '{stage_key}' goes to a person "
            "rather than taking a repair turn."
        )
    return ""


def offer_repair(
    session: Session,
    ticket: Ticket,
    orch_run: OrchestrationRun | None,
    *,
    instance: WorkflowInstance | None,
    stages: list[WorkflowStageDef] | None,
    transitions: list[dict[str, str]],
    stage_key: str,
    kind: BlockKind,
    message: str,
    failed_agent: str,
) -> RepairOffer:
    """Re-arm the stage for its repair turn, or say why not.

    Reached through `block_settlement.settle_block`, which pairs it with the
    classification and records the refusal this returns. Every exit carries a
    sentence, because a silent `False` here was how a block that nothing
    handled came to look handled (802).
    """
    known = stages if stages is not None else resolve_ticket_stages(session, ticket)[1]
    run_refusal = _run_refusal(orch_run, known, stage_key)
    if run_refusal:
        return RepairOffer(False, run_refusal)
    if failed_agent == REPAIR_AGENT_ID:
        return RepairOffer(
            False,
            f"The repair turn on '{stage_key}' blocked too ({kind.value}); no second repair — "
            "a person reads it from here.",
        )
    if kind not in REPAIRABLE_KINDS:
        return RepairOffer(False, _not_repairable(stage_key, kind))
    if (ticket.next_agent or "") == REPAIR_AGENT_ID:
        # The pin from the last offer was never consumed — the dispatch resolved
        # to someone else. Re-arming would repeat that until the budget ran out.
        return RepairOffer(
            False,
            f"A repair pin on '{stage_key}' was not honoured by the dispatch; not re-armed. "
            "Blocked for a person.",
        )
    if instance is None or stages is None:
        return RepairOffer(
            False,
            f"The workflow behind '{stage_key}' could not be resolved, so the stage cannot be "
            "re-armed for a repair turn; blocked for a person.",
        )
    stage = next((s for s in stages if s.key == stage_key), None)
    if stage is None or not repair_pin_applies(stage):
        # `repair_pin_applies` now admits a parallel stage — the dispatch runs
        # its repair turn as one sequential run under the pin (802) — so what
        # is left here is a gate stage, which runs its own checker, and a stage
        # key no template knows.
        return RepairOffer(
            False,
            f"'{stage_key}' is a {stage.stage_type if stage else 'unknown'} stage, which the "
            "repair turn cannot take over; blocked for a person.",
        )
    if get_agent(REPAIR_AGENT_ID) is None:
        # Pinning an agent that cannot resolve would re-arm the stage for the
        # worker again, forever. Say so once and leave the block for a person.
        return RepairOffer(
            False,
            f"The '{REPAIR_AGENT_ID}' agent is not registered, so the block on '{stage_key}' "
            "cannot take a repair turn; blocked for a person.",
        )
    if repair_already_spent(session, ticket, stage_key):
        return RepairOffer(
            False,
            f"'{stage_key}' already had its repair turn since the last requeue; blocked for a "
            "person rather than repaired again.",
        )

    arm_repair_turn(
        session,
        ticket,
        instance,
        stages,
        transitions,
        stage_key=stage_key,
        brief=repair_brief(stage_key, kind, message),
        orch_run=orch_run,
    )
    session.add(ticket)
    session.add(instance)
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.DISPATCHED_REPAIR,
        stage_key=stage_key,
        reason=(
            f"Block on '{stage_key}' is {kind.value}; re-armed the stage for one repair turn "
            f"under the '{REPAIR_AGENT_ID}' agent instead of waiting for a person."
        ),
        evidence={
            "block_kind": kind.value,
            "failed_agent": failed_agent,
            "block_message": message,
        },
    )
    session.commit()
    return RepairOffer(True)


def is_clean_repair_pass(run: AgentRun, report, *, answered_a_block: bool) -> bool:
    """Whether ``report`` is this stage's repair turn saying the block is gone.

    The control plane armed the turn, so its clean pass is the control plane's
    own evidence — but only a *clean* pass answering a block that was really
    asked is. Four of the five readings are of the answer:

    Until lg-carry-product-3308 the gate read the agent id and that a report
    existed at all, so a repair run that reported `pass` while naming unmet
    criteria, or `pass` carrying a `blocked_kind`, settled a block nobody
    repaired. Both shapes reach here: `unmet_criteria` is parsed apart from the
    verdict, and `_block_fields_of` keeps `blocked_kind` whatever the status
    says. `kind_as_written` is read alongside `blocked_kind`: an agent that
    misspelt its kind named one, and an unreadable kind is an unclassified block
    rather than no block (`stage_report._BlockPayload`).

    The fifth is of the condition. `block_repair.offer_repair` is not the only
    armer of a repair turn: `landing._offer_landing_repair` and
    `ci_autofix_dispatch.dispatch_ci_fix` pin the same agent through the same
    `arm_repair_turn`, behind no classified block, and their turns are
    dispatched as ordinary stage runs that reach here. A gate asking only who
    answered never asks whether anything was asked — over the live database 31
    of 118 `repaired` decisions follow no classified block at all. So the caller
    reads `stage_block_decisions.stage_has_an_outstanding_block` for the stage,
    *before* `_advance_clean_exit` clears `blocking_issues` and
    `set_stage_status` clears `block_kind`, and hands the answer in here.
    """
    if not answered_a_block:
        return False
    if run.agent_id != REPAIR_AGENT_ID or report is None:
        return False
    if report.status != StageReportStatus.PASS:
        return False
    if report.unmet_criteria:
        return False
    return report.blocked_kind is None and not report.kind_as_written


def record_repair_outcome(
    session: Session, ticket: Ticket, run: AgentRun, report, *, answered_a_block: bool
) -> bool:
    """The repair turn passed: the block is gone, in every place it was recorded.

    Returns whether the pass was accepted, so the caller can finish clearing
    what the block left behind (`repair_pass_blocks.clear_what_the_block_left`)
    only when a block was really settled. The gate lives here rather than in the
    caller so a second acceptor of a repair pass cannot be written without it;
    `test_repair_pass_blocks.test_every_settlement_site_is_proven` enumerates
    the callers so a second one must still prove it leaves no block behind.

    `answered_a_block` is the condition half of the gate, captured by the caller
    before the fields that recorded the block are cleared; a second acceptor
    must read it the same way or settle nothing.

    The repair agent's own account (cause, evidence, fix) goes on the decision
    as its summary. Without it the history said only that a repair worked, never
    what it was.
    """
    if not is_clean_repair_pass(run, report, answered_a_block=answered_a_block):
        return False
    ticket.block_kind = None
    session.add(ticket)
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.REPAIRED,
        stage_key=run.stage_key,
        reason=f"The repair turn cleared the block on '{run.stage_key}' and the stage passed.",
        run_id=run.id,
        evidence={"run_code": run.run_code, "repair_summary": report.reroute_context},
    )
    session.commit()
    return True
