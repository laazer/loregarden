"""Which way a workflow stage's status may move, and the one place it is written.

A stage's status lives in `WorkflowInstance.stages_json`, a list of
``{key, status, note?}`` rows; `tickets.workflow_stage_status` is a cache of the
cursor's row that `reconcile_workflow_state` keeps in step. Every write to
`stages_json` goes through `rewrite_stages` here, which compares the stored map
with the new one key by key and refuses the whole write if any stage makes an
edge `STAGE_TRANSITIONS` does not hold: `IllegalStageTransition` names the
instance, the stage, the edge, the caller and the legal exits, and nothing is
assigned. `workflow_state.set_stage_status`, the single-stage writer with 68 call
sites in 33 files, routes through it, so those call sites did not change.
`test_stage_state.py::test_no_module_writes_stages_json_directly` fails on an
assignment anywhere else.

The table, and the evidence for it
----------------------------------
Recorded 2026-12-11 by listening on `WorkflowInstance.stages_json` across the
217 test files that import a stage writer, attributing each edge to the first
production frame that made it (test-fixture writes excluded):

=========  =====================================================  =========
from       production writers seen making the edge                to
=========  =====================================================  =========
PENDING    start_run; block_ticket; _finish_workflow;             every other
           bridge_cards; prune/skip (2,918 to WONT_DO)
RUNNING    advance_stage_after_run; settle_stranded_stages;       every other
           block_ticket; apply_stage_route; prune
AWAITING   advance_stage_after_run; apply_park_resolution;        every other
           _reopen_stage_for_continuation; apply_gate_resolution
BLOCKED    requeue (manual edit); apply_gate_resolution;          every other
           _reopen_at_gate; start_run (force)
DONE       start_run (re-run, 14); block_ticket (42);             every other
           apply_stage_route (rework, 85 to PENDING); bridge_cards
WONT_DO    settle_closed_workflow (121); set_ticket_workflow_      PENDING,
           template (40); _repair_emptied_group (7); a late       BLOCKED
           run blocking its stage after the ticket closed
=========  =====================================================  =========

Twenty-five of the thirty edges between distinct statuses are made by
production, so the honest table is close to complete: rework reopens DONE
stages, an operator re-runs a finished stage, a block lands on whatever stage
the cursor is on. The edge production never makes is out of WONT_DO except by
reopening it: a pruned or skipped stage is not run, parked or passed until
something puts it back to PENDING. The one exception is BLOCKED: a run that
outlives its ticket's close still reports its stage blocked
(`test_closed_workflow_guard.py`, "a late run blocks a stage"), and
`closed_workflow_guard`'s before-flush hook settles the closed workflow again in
the same flush. Refusing that write would raise inside the late run's
completion instead. The only WONT_DO -> DONE write seen was a test fixture. Live database, 2026-12-11 (read-only):
pending 26,279, wont_do 6,621, done 4,580, blocked 22, awaiting 8, running 2
stage rows; no instance with two RUNNING stages.

A same-status write is not an edge: it is accepted (it rewrites notes).

The rest of the stage machine's rules (one run per stage, the cursor agreeing
with its stage, an open ticket always having a next action) are not edges of one
row; `tests/test_stage_machine_properties.py` generates event sequences and
checks them after every step.

Prior art: django-fsm's `TransitionNotAllowed`
(django-commons/django-fsm-2, django_fsm/__init__.py, ddb3385f), as
`run_state`, `merge_queue_state` and `worktree_state` cite.
"""

from __future__ import annotations

import json
import sys

from loregarden.models.domain import StageStatus, WorkflowInstance

_EVERY = frozenset(StageStatus)

STAGE_TRANSITIONS: dict[StageStatus, frozenset[StageStatus]] = {
    StageStatus.PENDING: _EVERY - {StageStatus.PENDING},
    StageStatus.RUNNING: _EVERY - {StageStatus.RUNNING},
    StageStatus.AWAITING: _EVERY - {StageStatus.AWAITING},
    StageStatus.BLOCKED: _EVERY - {StageStatus.BLOCKED},
    StageStatus.DONE: _EVERY - {StageStatus.DONE},
    StageStatus.WONT_DO: frozenset({StageStatus.PENDING, StageStatus.BLOCKED}),
}


class IllegalStageTransition(ValueError):
    """A write would move a stage along an edge `STAGE_TRANSITIONS` does not hold."""

    def __init__(
        self,
        *,
        instance_id: str,
        ticket_id: str,
        stage_key: str,
        current: StageStatus,
        target: StageStatus,
        caller: str,
    ) -> None:
        self.instance_id = instance_id
        self.ticket_id = ticket_id
        self.stage_key = stage_key
        self.current = current
        self.target = target
        self.caller = caller
        legal = sorted(status.value for status in STAGE_TRANSITIONS[current])
        super().__init__(
            f"workflow {instance_id} (ticket {ticket_id}) stage '{stage_key}': "
            f"{current.value} -> {target.value} is not a legal transition, refused for "
            f"{caller}; legal from {current.value}: {', '.join(legal) or 'nothing'}"
        )


def can_transition(current: StageStatus, target: StageStatus) -> bool:
    return current is target or target in STAGE_TRANSITIONS[current]


def _statuses(stages_json: str | None) -> dict[str, StageStatus]:
    return {row["key"]: StageStatus(row["status"]) for row in json.loads(stages_json or "[]")}


def _stack_callers() -> str:
    """The writer that called `rewrite_stages` and the two frames above it.

    Read only when a write is refused: `set_stage_status` and
    `reconcile_workflow_state` have dozens of callers, and their own name
    would not say who made the edge.
    """
    frame = sys._getframe(2)  # noqa: SLF001 — 0 is this, 1 is rewrite_stages
    names: list[str] = []
    while frame is not None and len(names) < 3:
        names.append(frame.f_code.co_qualname)
        frame = frame.f_back
    return " <- ".join(names)


def rewrite_stages(
    instance: WorkflowInstance, stages_json: str, *, caller: str | None = None
) -> None:
    """Assign `stages_json`, refusing it whole if any stage makes an illegal edge.

    `caller` names the writer; the two shared writers in `workflow_state` pass
    none, and a refusal reads the stack instead. Stages present only on one
    side (a template switch adding or dropping one) are not edges. Nothing is
    assigned when the write is refused.
    """
    before = _statuses(instance.stages_json)
    for key, target in _statuses(stages_json).items():
        current = before.get(key)
        if current is not None and not can_transition(current, target):
            raise IllegalStageTransition(
                instance_id=instance.id,
                ticket_id=instance.ticket_id,
                stage_key=key,
                current=current,
                target=target,
                caller=caller or _stack_callers(),
            )
    instance.stages_json = stages_json
