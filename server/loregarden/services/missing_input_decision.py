"""The answers a stage that lacks its diff offers, each carried out rather than requeued.

`readiness_gate` blocks a stage whose declared input is missing as a decision.
Answering a decision requeues the blocked stage by default, which for a missing
diff is a loop: the stage is refused again, by the same check, at zero tokens,
and the operator is asked again. lg-carry-product-887 sat there: its work was a
new repository elsewhere, its spec forbade any change on its own branch, and
neither the repair agent (a decision is not its kind) nor the triage assistant
had an answer it could act on. A person closed it by hand, criterion by
criterion.

So a missing diff now offers answers the control plane carries out:

- re-run the stage before it that should have changed the branch, not the
  stage that found nothing to read;
- continue without a diff: record why on the ticket (`no_diff_reason`) and run
  the refused stage, so verify and review still judge the criteria (the stage
  check passes once the reason is set). There are two reasons an empty branch
  is correct, and the picks name both: the deliverable is control-plane state
  in this repository (an artifact revision, a ticket edit, a workflow-template
  change), or it lands in another repository. lg-code-knowledge-2647 was the
  first case, every string on this route described only the second, and a
  person hand-closed it;
- close the ticket as done, when the work needed no change on this branch;
- park it (`PARK_OPTION`), as every decision may.

A missing acceptance criterion keeps the default: once a person writes them,
requeueing the blocked stage is the right move.
"""

from __future__ import annotations

import re

from loregarden.models.domain import (
    Approval,
    OrchestratorDecision,
    StageInput,
    StageStatus,
    Ticket,
    TicketState,
    UpdateTicketRequest,
    WorkflowStageDef,
)
from loregarden.services.requeue import requeue_stage
from loregarden.services.tickets.ticket_stage_control import StageControl
from sqlmodel import Session

#: Both picks are matched by string equality below, so each has exactly one
#: spelling: a second accepted one would be the only thing keeping the
#: "another repository" framing on an operator's screen.
CONTINUE_OPTION = (
    "Continue without a diff: this ticket's deliverable is not the tree — "
    "control-plane state, or another repository (record which as the ticket's "
    "no_diff_reason, then run the refused stage)"
)
CLOSE_DONE_OPTION = (
    "Close it as done: the work needed no change on this branch (its deliverable is "
    "control-plane state, it lives in another repository, or nothing here needed "
    "changing) and its criteria are met"
)
_RERUN_OPTION = "Re-run '{stage}': it should have changed this branch"
_RERUN_PATTERN = re.compile(r"^Re-run '(?P<stage>[^']+)': it should have changed this branch$")


def _producer(
    stages: list[WorkflowStageDef], statuses: dict[str, StageStatus], blocked_key: str
) -> str:
    """The nearest stage before `blocked_key` that ran, or "" when none did."""
    ordered = sorted(stages, key=lambda stage: stage.order)
    keys = [stage.key for stage in ordered]
    if blocked_key not in keys:
        return ""
    earlier = reversed(keys[: keys.index(blocked_key)])
    return next((key for key in earlier if statuses.get(key) is StageStatus.DONE), "")


def options_for_missing(
    missing: list[StageInput],
    stages: list[WorkflowStageDef],
    statuses: dict[str, StageStatus],
    blocked_key: str,
) -> list[str]:
    """What the decision on a missing input offers; [] keeps the default requeue."""
    if StageInput.DIFF not in missing:
        return []
    producer = _producer(stages, statuses, blocked_key)
    options = [_RERUN_OPTION.format(stage=producer)] if producer else []
    return [*options, CONTINUE_OPTION, CLOSE_DONE_OPTION]


def is_missing_input_answer(choice: str) -> bool:
    return (
        choice in (CONTINUE_OPTION, CLOSE_DONE_OPTION) or _RERUN_PATTERN.match(choice) is not None
    )


def outcome_of(choice: str) -> OrchestratorDecision:
    """How the history names what `carry_out` does with `choice`."""
    if choice == CLOSE_DONE_OPTION:
        return OrchestratorDecision.CLOSED_AFTER_DECISION
    return OrchestratorDecision.REQUEUED_AFTER_DECISION


def _no_diff_reason(approval: Approval, words: str) -> str:
    """Why the branch is empty: the decision taken, and the operator's words when given.

    The pick offers two cases and does not say which, so neither may this: it
    records that the deliverable is not the tree, naming both. Their words ("it
    is the tinkercg repo") are what say which, and a bare "yes" relayed from a
    chat is not a reason on its own.
    """
    reason = (
        f"The operator answered the missing-diff decision on '{approval.stage_key}': "
        "this ticket's deliverable is not the tree — control-plane state in this "
        "repository, or another repository."
    )
    said = words.strip()
    return f"{reason} In their words: {said}" if said else reason


def carry_out(
    session: Session,
    orch: StageControl,
    ticket: Ticket,
    approval: Approval,
    *,
    choice: str,
    words: str,
) -> bool:
    """Act on a missing-input answer. True when a stage was requeued and the run resumes.

    `words` is what the operator typed beside the pick; it becomes the
    `no_diff_reason` when they continue without a diff.
    """
    if choice == CLOSE_DONE_OPTION:
        orch.update_ticket_manual(
            ticket,
            UpdateTicketRequest(state=TicketState.DONE),
            delivered_elsewhere="closed by the operator's pick at the missing-input "
            f"question: {words.strip() or CLOSE_DONE_OPTION}",
        )
        return False
    rerun = _RERUN_PATTERN.match(choice)
    if rerun is None:
        orch.update_ticket_manual(
            ticket, UpdateTicketRequest(no_diff_reason=_no_diff_reason(approval, words))
        )
    requeue_stage(
        session,
        orch,
        ticket,
        stage_key=approval.stage_key if rerun is None else rerun.group("stage"),
        reason=f"Decision answered: {choice} ('{approval.stage_key}' found no change)",
        actor="workflow",
        state=TicketState.IN_PROGRESS,
    )
    return True
