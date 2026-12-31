"""The one place `approvals.status` moves, and the table it moves by.

Fifteen writers resolved a card by assigning `Approval.status` themselves, each
remembering (or not: the human-action run route never stamped it) to set
`resolved_at` beside it. Each guarded its own write with a read of
``PENDING``, through a query filter or an explicit check, but nothing said
that was the rule, so a writer that forgot the guard would have re-answered a
card a person already answered. This module is the `worktree_state` /
`merge_queue_state` shape applied to approval rows (inbox cards, gates,
questions, and the publish, queue, conflict and canary cards that share the
table): a table, one function that checks a move against it and stamps the
fields that move with it, a typed refusal, and
`test_approval_state.py::test_no_module_writes_approval_status_directly`
forbidding a write anywhere else.

**The table, and the evidence for each entry** (read off origin/main at
d97992778, and the live database read-only on 2026-12-11: 9 ``pending`` rows,
all with `resolved_at` null; 1713 ``approved``, 62 ``rejected`` and 89
``ignored``, every one with `resolved_at` set; no other value):

============  ============  ===========================================================
from          to            writer (evidence)
============  ============  ===========================================================
(insert)      ``pending``   Every constructor passes ``ApprovalStatus.PENDING`` or takes
                            the column default (gates, CLI permission and question cards,
                            operator questions, publish/queue/conflict/canary/survey
                            cards, block and rework cards, the monitor's cards).
``pending``   ``approved``  `ApprovalService.resolve` (inbox approve, autopilot and
                            criteria sign-off, operator relay); the human-action run
                            route (`api/inbox.run_human_action`);
                            `ExitActionApprovalMixin._clear_gate`; the sweeps that close
                            a card whose cause went away: `tree_publish_scheduler._resolve`
                            (publish cards), `tree_ux_section.close_missing_ux_answers`,
                            `merge_queue_cards.close_card`,
                            `integration_conflict_card.clear_integration_conflict`,
                            `waiting_tree_check.clear_card`,
                            `tree_merge_sweep._settle`,
                            `unpublished_work_sweep._settle` (these five through
                            `root_cards.close_cards`),
                            `canary_findings.close_failure_card`.
``pending``   ``rejected``  `ApprovalService.resolve` (inbox reject);
                            `run_approvals.close_waiting_approvals` (the run that would
                            read the answer ended); `run_cancellation._reject_pending_approvals`.
``pending``   ``ignored``   `approval_ignore.ignore_approval` (a person's Ignore);
                            `stale_stage_cards.close_card` (its stage moved on);
                            `closed_workflow_guard.close_stale_card` (its ticket closed);
                            `reference_survey.inbox.close_cards`.
============  ============  ===========================================================

What the table refuses:

- **Anything out of a resolved status**, including a self-edge. An answer has
  been read: by a polling agent (`approval_resolution`), by the ticket
  resolution `resolve` ran, or by a person reading the inbox's history.
  Re-answering a card would describe a decision as one that was not made, and
  ``approved -> approved`` would restamp `resolved_at`, moving when it was
  decided. Every writer already refused these with its own ``PENDING`` read;
  this makes the refusal one rule, and loud.
- **``pending -> pending``.** No writer assigns it: a card that stays open
  (`_rewrite_gate`) edits its payload, not its status.

So ``pending`` is the only non-terminal status, and ``approved``,
``rejected`` and ``ignored`` are terminal.

**Dependent fields.** Leaving ``pending`` stamps `resolved_at`, which the inbox
history, `intervention_metric` and the stale-card sweeps read as when it was
answered. `resolved_by` (who answered) and `response_json` (what they said)
stay with each writer: several record them before the status moves
(`criteria_sign_off`, `autopilot_sign_off`), and an empty `resolved_by` means
a person, so a default here would overwrite an attribution.

**Prior art.** django-fsm (`django-commons/django-fsm-2`,
`django_fsm/__init__.py` at ddb3385f) checks ``source -> target`` in
`change_state` and raises `TransitionNotAllowed`; that is this check. Its
``protected`` descriptor, which refuses a direct assignment at runtime, is
replaced by the source scan, as for tickets, worktrees and merge-queue entries,
because a descriptor would still miss `update(Approval)` and raw SQL, which
the scan covers.
"""

from __future__ import annotations

import logging
from datetime import datetime

from loregarden.models.domain import Approval, ApprovalStatus
from loregarden.models.domain.enums import utcnow

logger = logging.getLogger(__name__)

_S = ApprovalStatus

#: Every legal move. See the module docstring for the writer behind each.
APPROVAL_TRANSITIONS: dict[ApprovalStatus, frozenset[ApprovalStatus]] = {
    _S.PENDING: frozenset({_S.APPROVED, _S.REJECTED, _S.IGNORED}),
    _S.APPROVED: frozenset(),
    _S.REJECTED: frozenset(),
    _S.IGNORED: frozenset(),
}

#: The status a row is inserted in, and the only one.
INITIAL_APPROVAL_STATUS = ApprovalStatus.PENDING

#: How a status is named in a refusal; a non-member is named by its repr.
_LABELS = {status: status.value for status in ApprovalStatus}


class IllegalApprovalTransition(ValueError):
    """A move `APPROVAL_TRANSITIONS` does not allow. Nothing was written.

    A `ValueError`, so every route that already answers "Approval already
    resolved" with a 400 answers this the same way.
    """

    def __init__(
        self,
        *,
        approval_id: str,
        ticket_id: str | None,
        current: ApprovalStatus,
        target: ApprovalStatus,
        caller: str,
    ) -> None:
        self.approval_id = approval_id
        self.ticket_id = ticket_id
        self.current = current
        self.target = target
        self.caller = caller
        legal = sorted(status.value for status in APPROVAL_TRANSITIONS.get(current, frozenset()))
        super().__init__(
            f"approval {approval_id} (ticket {ticket_id}): {_label(current)} -> "
            f"{_label(target)} is not a legal transition, refused for {caller}; "
            f"legal from {_label(current)}: {', '.join(legal) or 'nothing'}"
        )


def _label(status: ApprovalStatus) -> str:
    return _LABELS.get(status, repr(status))


def can_transition(current: ApprovalStatus, target: ApprovalStatus) -> bool:
    """True when ``current -> target`` is in the table; nothing leaves a non-member."""
    return target in APPROVAL_TRANSITIONS.get(current, frozenset())


def transition(
    approval: Approval,
    target: ApprovalStatus,
    *,
    caller: str,
    at: datetime | None = None,
) -> None:
    """Move ``approval`` to ``target``, stamping `resolved_at` with it.

    Raises `IllegalApprovalTransition`, naming the row, the edge and
    ``caller``, and writes nothing, when the table does not allow the move.
    ``at`` lets a writer closing several cards in one unit of work stamp them
    alike. Mutates only: committing is the caller's transaction, exactly as
    each writer committed before it was routed here.
    """
    current = approval.status
    if not can_transition(current, target):
        raise IllegalApprovalTransition(
            approval_id=approval.id,
            ticket_id=approval.ticket_id,
            current=current,
            target=target,
            caller=caller,
        )
    approval.status = target
    approval.resolved_at = at or utcnow()
    logger.info("Approval %s: %s -> %s (%s)", approval.id, _label(current), target.value, caller)
