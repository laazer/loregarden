"""What happens to a landing's result when a workflow finishes (lg-milestone-that-768).

`land_ticket` decides whether the merge happened; this module decides what
the workflow does about it. It runs at the moment the workflow is about to
derive `done` — the terminal stage completing with no route onward — and
*before* it does: done → blocked is not a transition the state machine
allows, so a failed landing has to block from in progress.

That moment is in `OrchestrationService`, not in `complete_orchestration`:
the first version hooked the latter and guarded on "not already done", and
the terminal stage's own completion had already written `done` a second
earlier. 717 finished its whole pipeline, reported done, and landed nothing
(lg-milestone-that-777).

Outcomes:

- Landed, or nothing to land: a `TicketLanded` event; the caller derives done.
  A root has nothing to land locally, so its completion publishes instead: a
  tree's root its integration branch (771), a ticket with no tree its own.
- Anything else — a conflict, a ref that moved underneath, git refusing: the
  terminal stage goes BLOCKED and the ticket blocks with the reason, from the
  control plane's own words. The orchestration that drove the stage sees a
  blocked ticket and finishes blocked, as it does for any other block.

Before the merge, the ticket branch is brought up to its target, by merging
the target *into* the branch with the same no-checkout plumbing the land uses
(801). A target that moved after the terminal gate passed is then met on the
ticket branch, which is where a resolver is told to work, and the tree that
lands is the tree the ticket's own gate ran against. A refresh conflict
reaches this module as a `LandResult` with conflicted files, exactly as a land
conflict does, and takes the same resolver path bounded by the same cap. Any
other refresh failure carries git's reason with no conflicted files, so it
blocks on the leg below and spends no resolution attempt.

`auto_resolve_conflicts` is honoured as of 801. A conflict on a ticket whose
every stage passed arms a resolution turn on the terminal stage — the same
pin the repair turn uses — and the workflow comes back through here to retry
the land when it passes. The earlier note said the resolver had to go on the
implement stage, because a run finishing the terminal stage would derive
`done` behind the landing's back; `run_completion` now leaves a terminal stage
PENDING, so the only path to `done` still runs through this module. With the
flag off, or `max_conflict_resolve_attempts` spent, a conflict blocks and the
message says so.

An armed turn is consumed only by a live orchestration's loop, and a landing
also runs where there is none: the terminal stage sweep, the land tool. A turn
armed there sat PENDING with nothing to run it, and the next sweep landed,
conflicted and armed again, every ~90s, never spending an attempt; six
tickets looped that way on 2026-11-27. `stranded_resolver_pins` now starts an
orchestration for such a pin (the sweep right after landing, the reconciler
for any other path), or blocks when one cannot be started.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum

from loregarden.agents.registry import REPAIR_AGENT_ID, get_agent
from loregarden.core.event_bus import event_bus
from loregarden.core.workflow_terminal import find_terminal_stage
from loregarden.models.domain import (
    EventType,
    OrchestratorDecision,
    StageStatus,
    Ticket,
    WorkflowInstance,
    WorkflowStageDef,
    Workspace,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services import tree_delivery
from loregarden.services.artifact_service import block_ticket_for_unresolved_blocker
from loregarden.services.block_repair import repair_turns_spent
from loregarden.services.canary_guard import canary_refusal
from loregarden.services.git.git_automation_config import resolve_git_automation
from loregarden.services.land_ticket import LandResult, LandSkip, land_ticket
from loregarden.services.land_verification import LAND_BLOCK_LEAD, VerifyOutcome
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.repair_brief import arm_repair_turn
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tree_publish_scheduler import publish_and_settle
from loregarden.services.workflow_service import (
    resolve_ticket_stages,
    resolve_ticket_transitions,
    workflow_instance_for,
)
from loregarden.services.workflow_state import parse_stage_map, set_stage_status
from sqlmodel import Session

logger = logging.getLogger(__name__)


class ResolverRefusal(Enum):
    """Why a failed landing got no repair turn: each blocks with its own words."""

    DISABLED = "auto_resolve_conflicts is off"
    SPENT = "auto_resolve_conflicts is set; its resolution attempts are spent"
    NO_AGENT = "the repair agent is not registered"


def land_before_done(
    session: Session,
    ticket: Ticket,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    *,
    stage_key: str,
) -> bool:
    """Land the ticket's work. True when the caller may go on to derive done.

    False means this function blocked the ticket at ``stage_key`` and the
    workflow must not be reconciled to done.

    A nightly canary lands nothing: reaching its terminal stage is the pass it
    ran to show, so it goes on to done with its work left on its own branch.
    """
    refused = canary_refusal(session, ticket, writer="land_before_done")
    if refused is not None:
        logger.info("%s", refused)
        return True
    return _land_unless_blocked(session, ticket, instance, stages, stage_key=stage_key)


def _land_unless_blocked(
    session: Session,
    ticket: Ticket,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    *,
    stage_key: str,
) -> bool:
    """`land_before_done` for a ticket that may land."""
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        # Nothing ran without a workspace; there is no repository to land in.
        return True

    result = land_ticket(session, ticket, workspace)
    _publish(session, ticket, result)
    if result.ok:
        # A root lands nothing locally — its target is the base — but it
        # publishes: a tree's root its integration branch (771), a ticket
        # with no tree its own branch. `publish_tree` is a no-op for anything
        # that is not a root.
        if result.skipped is LandSkip.NO_REPOSITORY:
            return True
        if result.skipped in (LandSkip.NO_BRANCH, LandSkip.BASE_TARGET):
            outcome = publish_and_settle(session, ticket, workspace)
            if outcome.ok:
                return True
            _block(session, ticket, instance, stages, stage_key, _publish_message(outcome))
            return False
        if result.skipped is None:
            # Work just landed on the tree's integration branch: publish the tree
            # now rather than when its root completes (958).
            tree_delivery.landed(session, ticket, workspace)
        return True

    _note_a_concurrent_landing(ticket, result)
    _arm_record_owners(session, ticket, workspace, result)
    refusal = None
    offer = _repair_offer(result)
    if offer is not None:
        refusal = _offer_landing_repair(
            session,
            ticket,
            instance,
            stages,
            stage_key=stage_key,
            workspace=workspace,
            offer=offer,
        )
        if refusal is None:
            return False
        if not result.conflicted:
            # A refused verification's block message is already built to the
            # inline budget, so the reason it got no turn is said here instead.
            logger.warning(
                "%s: land verification failed and no repair turn was armed (%s)",
                ticket.external_id,
                refusal.value,
            )
    _block(session, ticket, instance, stages, stage_key, _block_message(result, refusal))
    return False


def _note_a_concurrent_landing(ticket: Ticket, result: LandResult) -> None:
    """Log who is landing this ticket, for a refusal that another landing caused.

    Said in the log as well as on the card: a person watching the server while
    two landings of one ticket are in flight should not have to open the ticket
    to learn which process is holding it (lg-carry-product-3534).
    """
    if result.landing_held is None:
        return
    logger.warning("%s did not land: %s", ticket.external_id or ticket.id, result.detail)


def _arm_record_owners(
    session: Session, ticket: Ticket, workspace: Workspace, result: LandResult
) -> list[str]:
    """Route a landing refused by ANOTHER done ticket's stale record to that ticket.

    `_offer_landing_repair` below arms the ticket in front of us — the one whose
    candidate BROKE the reference — and that is right for a suite it can fix.
    It is not right here: re-pointing another ticket's record is what this
    ticket's own scope rules out, so the armed agent has no sanctioned fix and
    every retry meets the same record until the turns are spent and the ticket
    blocks. That is the 2026-12-24 publish loop wearing the landing's hat.

    So the same seam the publish uses (`publish_refusal.arm_record_turns`) is
    called with the landing ticket as the root, which is exactly what makes it
    skip the landing ticket's own records: those stay the landing repair turn's.

    Imported inside: `publish_refusal` reaches `stranded_resolver_pins`, which
    imports this module back.
    """
    refused = result.verification_refusal
    if refused is None or not refused.deterministic:
        # Only the proof this verifier built itself names records; a suite's red
        # output is the landing ticket's own to fix.
        return []
    from loregarden.services.fix_coverage_proof import stale_records
    from loregarden.services.publish_refusal import arm_record_turns

    refusal = stale_records(refused.output)
    if not refusal.named:
        return []
    armed = arm_record_turns(session, ticket, workspace, refusal, branch=result.branch)
    if armed:
        logger.warning(
            "%s's landing was refused by %s's stale fix-coverage record; a repair turn was "
            "armed on the ticket that owes it",
            ticket.external_id,
            ", ".join(armed),
        )
    return armed


def parked_on_failed_landing(session: Session, ticket: Ticket) -> bool:
    """Whether `ticket` is waiting at its terminal stage on a landing that failed.

    Every stage before it passed; the block is the landing's (or the resolver's
    that followed it). A landing that succeeds by any other route clears exactly
    this, so the caller can finish the workflow instead of leaving a landed
    ticket blocked until someone requeues it (lg-milestone-that-928).
    """
    if ticket.state in CLOSED_TICKET_STATES:
        return False
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    terminal = find_terminal_stage(stages)
    if instance is None or terminal is None or ticket.workflow_stage_key != terminal.key:
        return False
    return parse_stage_map(instance, stages).get(terminal.key) is StageStatus.BLOCKED


@dataclass(frozen=True)
class _RepairOffer:
    """What a landing repair turn is told, and what the decision row records."""

    brief: str
    reason: str
    evidence: dict[str, object]


def _repair_offer(result: LandResult) -> _RepairOffer | None:
    """The repair turn a failed landing earns, or None when it is a person's.

    Two failures are the code's to fix, and both get one: a conflict (801),
    and a land verification whose verdict is `agent_fixable`
    (lg-milestone-that-2831). Before the second, a FAILED verification blocked
    for a person while a conflict at the same moment got a turn, so a branch one
    `ruff --fix` away from landing sat at done until someone noticed
    (blob-sprite-studio-201, -185). Everything else (a missing tool, a
    timeout, git refusing, a ref that moved) is not code an agent can change.
    """
    if result.conflicted:
        files = ", ".join(result.conflicted_files)
        return _RepairOffer(
            brief=_resolution_brief(result),
            reason=(
                f"Landing {result.branch} on {result.target} conflicted in {files}; armed a "
                f"resolution turn under the '{REPAIR_AGENT_ID}' agent instead of blocking a "
                "ticket whose every stage passed."
            ),
            evidence={
                "branch": result.branch,
                "target": result.target,
                "conflicted_files": list(result.conflicted_files),
            },
        )
    refused = result.verification_refusal
    if refused is not None and refused.agent_fixable:
        return _RepairOffer(
            brief=_verification_brief(result, refused),
            reason=(
                f"Land verification of {result.branch} on {result.target} failed "
                f"(`{refused.command}` exited {refused.exit_code}); armed a repair turn under "
                f"the '{REPAIR_AGENT_ID}' agent instead of blocking a ticket whose every stage "
                "passed."
            ),
            evidence={
                "branch": result.branch,
                "target": result.target,
                "command": refused.command,
                "exit_code": refused.exit_code,
            },
        )
    return None


def _offer_landing_repair(
    session: Session,
    ticket: Ticket,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    *,
    stage_key: str,
    workspace: Workspace,
    offer: _RepairOffer,
) -> ResolverRefusal | None:
    """Arm the terminal stage for a landing repair turn. None when it was
    armed, otherwise why not.

    The ticket passed every stage; the only thing between it and done is a
    merge, or a fix the land's own suite asked for. So the repair agent is
    dispatched on the stage the ticket is already parked on, under the same pin
    the block repair uses, and the workflow comes back here to retry the land
    when it passes.

    Three things make this safe rather than a loop:

    - `auto_resolve_conflicts` must be on (the default). A profile or ticket
      that turns it off gets the block, which says the conflict is a person's.
    - `max_conflict_resolve_attempts` bounds the turns. The operator already
      sets it in the git automation panel, where it governed nothing until
      now; spending it blocks for a person, who requeues to grant more.
    - The run cannot finish the ticket behind the landing's back —
      `run_completion` leaves a terminal stage PENDING, so the only path to
      `done` still runs through `land_before_done`.
    - Only an orchestration's loop consumes the pin. Armed where none is
      live, `stranded_resolver_pins` starts one or blocks.
    """
    automation = resolve_git_automation(workspace, ticket)
    if not automation.auto_resolve_conflicts:
        return ResolverRefusal.DISABLED
    if repair_turns_spent(session, ticket, stage_key) >= automation.max_conflict_resolve_attempts:
        return ResolverRefusal.SPENT
    if get_agent(REPAIR_AGENT_ID) is None:
        # Pinning an agent that cannot resolve would re-arm the stage forever.
        logger.warning(
            "repair agent %r is not registered; landing conflict left for a person",
            REPAIR_AGENT_ID,
        )
        return ResolverRefusal.NO_AGENT

    arm_repair_turn(
        session,
        ticket,
        instance,
        stages,
        _transitions(session, ticket),
        stage_key=stage_key,
        brief=offer.brief,
    )
    session.add(ticket)
    session.add(instance)
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.DISPATCHED_LANDING_RESOLVER,
        stage_key=stage_key,
        reason=offer.reason,
        evidence=offer.evidence,
    )
    session.commit()
    logger.warning("%s: %s", ticket.external_id, offer.reason)
    return None


def block_stranded_resolver(
    session: Session,
    ticket: Ticket,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    stage_key: str,
    why: str,
) -> None:
    """Block a terminal stage armed for a resolver that no orchestration will run.

    The pin is cleared with it: left set, the next orchestration started would
    dispatch a resolver for a conflict the block already handed to a person.
    """
    ticket.next_agent = ""
    session.add(ticket)
    _block(
        session,
        ticket,
        instance,
        stages,
        stage_key,
        f"A landing resolver was armed on '{stage_key}' but never ran: {why}. "
        "Start an orchestration (loregarden_start_orchestration) to resolve and land it.",
    )


def _transitions(session: Session, ticket: Ticket) -> list[dict[str, str]]:
    return resolve_ticket_transitions(session, ticket)


def _resolution_brief(result: LandResult) -> str:
    return (
        f"Every stage passed, but landing '{result.branch}' on '{result.target}' conflicts in "
        f"{', '.join(result.conflicted_files)}. You are its one resolution turn: merge "
        f"'{result.target}' into '{result.branch}' and resolve the conflicts on the ticket "
        "branch, keeping both sides' intent — the other side is another ticket's finished "
        "work, not noise. Commit the resolution and report `pass`; the landing is retried "
        "automatically. If the conflict needs a decision only a person can make, report "
        "`blocked` with that reason instead — there will be no second turn."
    )


#: How much of a refused suite's output the repair brief carries: its tail,
#: where a runner prints what failed.
_BRIEF_OUTPUT_LINES = 60


def _verification_brief(result: LandResult, refused: VerifyOutcome) -> str:
    tail = "\n".join(refused.output.rstrip().splitlines()[-_BRIEF_OUTPUT_LINES:])
    return (
        f"Every stage passed, but the land verification of '{result.branch}' merged onto "
        f"'{result.target}' failed: `{refused.command}` exited {refused.exit_code}. You are "
        "its repair turn. Reproduce it on the ticket branch, fix the cause there (a lint or "
        "format failure: run the project's own fixer), commit, and report `pass`; the landing "
        "is retried automatically on the new tip. If the failure is not this ticket's to fix "
        f"(it fails on '{result.target}' alone), report `blocked` with that reason.\n\n"
        f"Last {_BRIEF_OUTPUT_LINES} lines of its output:\n{tail}"
    )


def _block(
    session: Session,
    ticket: Ticket,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    stage_key: str,
    message: str,
) -> None:
    set_stage_status(ticket, instance, stages, stage_key, StageStatus.BLOCKED)
    session.add(instance)
    block_ticket_for_unresolved_blocker(session, ticket, entry=message, stage_key=stage_key)
    logger.warning("Ticket %s did not land: %s", ticket.external_id, message)


def _block_message(result: LandResult, refusal: ResolverRefusal | None) -> str:
    """What the attention row and the reader show for a landing that did not happen.

    The lead comes from `land_verification` rather than being spelled here: it
    is spent out of the same `BLOCKING_ISSUE_INLINE_LIMIT` and the same
    `TEASER_CHARS` as whatever follows it, and a refused verification sizes its
    own words against it. Two copies of the lead would be two answers to "how
    much of the budget is already gone?".
    """
    lead = LAND_BLOCK_LEAD.format(branch=result.branch, target=result.target)
    if result.conflicted:
        files = ", ".join(result.conflicted_files)
        note = f" ({refusal.value})" if refusal is not None else ""
        return (
            f"{lead}merge conflicts in {files}. "
            f"Resolve them on the ticket branch and requeue.{note}"
        )
    return f"{lead}{result.detail}"


def _publish_message(outcome) -> str:
    return f"Could not publish {outcome.branch}: {outcome.detail}"


def _publish(session: Session, ticket: Ticket, result: LandResult) -> None:
    event_bus.publish(
        session,
        EventType.TICKET_LANDED,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        payload=result.payload(),
    )
