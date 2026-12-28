"""Finish settling a repair turn's pass: the budget, the cards, the parent.

The control plane arms the repair turn itself (`block_repair.offer_repair`), so
a clean pass from that turn is its own evidence that the block is gone. Four
things follow from it and three did not (lg-carry-product-3308):

* **the dispatch budget.** `orchestration_run_start.refresh_stage_retry_budget`
  was the only caller of `clear_stage_dispatches` + `clear_stage_retry_block`,
  and all five of its callers are requeue or manual-edit paths. So the stage
  that spent its budget, blocked on the circuit breaker, took its repair turn
  and passed kept the breaker's markers — one attempt from blocking again on a
  budget the pass was supposed to hand back.
* **the stale cards.** `requeue.requeue_stage` ends by closing the stale stage
  cards and the decided block cards; the repair-pass path closed neither, so a
  "Decision needed" card raised by the block the repair just cleared stayed
  pending in the inbox, asking about a block no longer on the ticket.
* **the parent rollup.** `reconcile_ancestors` had nine production call sites
  and none under `services/runs/`: `advance_stage_after_run` resolves stages
  through `_resolve_stages` and never enters `_reconcile_workflow`, where the
  rollup call lives. A parent held open only by this child waited for the
  periodic `reconcile_all_parents` sweep.

The fourth — `blocking_issues`, `block_kind` and `ticket.state` — already
happened, at `run_completion._advance_clean_exit`, `workflow_state.set_stage_status`
and `block_repair.record_repair_outcome`. Nothing here writes `blocking_issues`:
`test_blocking_issues_writer_census` counts its writers, and this change adds none.

Separate from `repair_pass_blocks`, which holds the invariant that catches the
state this prevents: that module imports `services.invariants`, which reaches
`OrchestrationService`, and `run_completion` cannot import that back.
"""

from __future__ import annotations

from loregarden.models.domain import AgentRun, Ticket
from loregarden.services.stages.stage_retry_budget import (
    clear_stage_dispatches,
    clear_stage_retry_block,
)
from loregarden.services.stale_stage_cards import close_decided_block_cards, close_stale_stage_cards
from loregarden.services.tickets.ticket_rollup import reconcile_ancestors
from sqlmodel import Session

_CLOSED_BECAUSE = (
    "Closed by the repair turn on '{stage}': it passed, which cleared the block this asks about"
)


def clear_what_the_block_left(session: Session, ticket: Ticket, run: AgentRun) -> None:
    """Finish settling a repair pass: the budget, the cards, the parent.

    Called from `run_completion._note_repair_if_it_was_one` once
    `block_repair.record_repair_outcome` has accepted the pass, and only then:
    the caller is the party that knows the block is gone, and the fields that
    recorded it are already cleared by the time anything here reads the ticket.

    Not `requeue.requeue_stage`, which does all of this and two things more: it
    sets the stage PENDING — re-running the stage that just passed — and writes
    the `Requeued — <stage>` artifact that is `block_repair.repair_already_spent`'s
    only cutoff, which would hand the stage a second repair turn.

    Nor `refund_stage_dispatch_budget`: the repair turn was itself a dispatch of
    the stage and charged to it, so refunding one would leave the stage a single
    attempt from the breaker again, which is the state this exists to end.
    """
    clear_stage_dispatches(session, ticket.id, run.stage_key)
    clear_stage_retry_block(session, ticket.id, run.stage_key)
    why = _CLOSED_BECAUSE.format(stage=run.stage_key)
    # The stage has already left BLOCKED (`_advance_clean_exit` set its new
    # status before this runs), so the pause standing on it is stale by the
    # time it is read. The decision card is not stale — a BLOCK_DECISION
    # outlives its stage's status on purpose — and is closed on what only this
    # caller knows: the block it asks about is gone.
    close_stale_stage_cards(session, ticket, run.stage_key, why=why)
    close_decided_block_cards(session, ticket, run.stage_key, why=why)
    reconcile_ancestors(session, ticket)
