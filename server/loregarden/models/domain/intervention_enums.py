"""Vocabulary for operator interventions (`services.intervention_metric`) and the
guard tickets they end in (`services.intervention_guard`).

Here rather than beside the metric so the guard-link table can store a cause:
models do not import services.
"""

from __future__ import annotations

from enum import StrEnum


class InterventionCause(StrEnum):
    """Why a person had to act. One per intervention."""

    #: A workflow gate waited for a person's sign-off.
    GATE = "gate"
    #: A choice only a person should make (a block decision, a decision block).
    DECISION = "decision"
    #: An agent's question, or a gate held for the questions agents asked.
    QUESTION = "question"
    #: Permission to use a tool or admit an outside source.
    PERMISSION = "permission"
    #: Landing: the merge queue stopped, a tree could not take main, a publish failed.
    LANDING = "landing"
    #: Two siblings would touch the same files.
    OVERLAP = "overlap"
    #: The rework loop paused, or a pre-dispatch check parked a stage.
    ROUTING = "routing"
    #: The control plane or the environment failed, not the work.
    HARNESS = "harness"
    #: The agent stopped on work it could not finish.
    WORK = "work"
    #: Work only a person's hands can do (credentials, hardware, a command).
    HUMAN_WORK = "human_work"
    #: A block whose kind was never recorded: it cleared before event payloads
    #: carried the kind, so nothing can say who it waited on.
    UNRECORDED_BLOCK = "unrecorded_block"
    #: Recorded, but no rule here maps it. Listed in the report so a rule can be added.
    UNCLASSIFIED = "unclassified"


class InterventionSource(StrEnum):
    """Which record an intervention was read from."""

    APPROVAL = "approval"
    BLOCK = "block"


#: The causes a resolved intervention files, or attaches to, a guard ticket for:
#: the control plane's own failures, which a change in code can stop recurring.
#: A decision or a question is the operator's job, and no guard is filed for it.
GUARDED_CAUSES: frozenset[InterventionCause] = frozenset(
    {InterventionCause.HARNESS, InterventionCause.LANDING, InterventionCause.ROUTING}
)


class GuardLinkOutcome(StrEnum):
    """What resolving one intervention did about its root-cause guard."""

    #: Its cause is not one a guard ticket is filed for (`GUARDED_CAUSES`).
    NOT_GUARDED = "not_guarded"
    #: This intervention was linked before; nothing new was written.
    ALREADY_LINKED = "already_linked"
    #: Attached to the open guard ticket for its cause.
    ATTACHED = "attached"
    #: No open guard ticket existed for its cause, so a bug was filed for it.
    FILED = "filed"
    #: The bug could not be filed; the reason is on the result and in the log.
    FAILED = "failed"


class ReviewOutcome(StrEnum):
    """What one weekly intervention review (`services.intervention_review`) did."""

    #: No open ticket covered its largest recurring cause, so one was filed.
    FILED = "filed"
    #: An open ticket already covered that cause; its counts were brought up to date.
    UPDATED = "updated"
    #: No cause recurred above the threshold; nothing was filed.
    NOTHING_RECURRING = "nothing_recurring"
    #: The ticket could not be filed or updated; the reason is on the run.
    FAILED = "failed"


__all__ = [
    "GUARDED_CAUSES",
    "GuardLinkOutcome",
    "InterventionCause",
    "InterventionSource",
    "ReviewOutcome",
]
