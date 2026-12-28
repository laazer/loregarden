"""What the workflow monitor can notice, and how much it may do about it."""

from enum import StrEnum


class MonitorCondition(StrEnum):
    """Closed set of shapes the workflow monitor knows how to notice."""

    #: (orchestration_run, stage) attempted far more than the 90-day baseline.
    STAGE_THRASH = "stage_thrash"
    #: Repeat attempts with no orchestration run behind them (no retry budget).
    UNBUDGETED_REPEAT = "unbudgeted_repeat"
    #: Stage failing far more often than the workspace; template/agent fix only.
    FAILURE_CLUSTER = "failure_cluster"
    #: A run still RUNNING long past what that stage has ever taken.
    STALLED_RUN = "stalled_run"
    #: A Studio draft that no longer matches the template it publishes to.
    DRAFT_DRIFT = "draft_drift"
    #: `skip_when` naming a condition no resolver knows — stage never pruned.
    SKIP_CONDITION_ROT = "skip_condition_rot"
    #: Cursor on a missing stage or disagreeing with stages_json. Auto-fixable.
    STALE_CURSOR = "stale_cursor"
    #: Every alternative-group member pruned → DONE with no work. Auto-fixable.
    EMPTIED_GROUP = "emptied_group"
    #: Stage blocked while its agent run succeeded — report-only, not autofixable.
    UNSETTLED_STAGE = "unsettled_stage"
    #: Timeout floor below measured p95 (or thin sample). Report-only.
    TIMEOUT_FLOOR_STALE = "timeout_floor_stale"
    #: Workspace failed-stage window is mostly harness interruptions. Report-only.
    HARNESS_FAILURE_CLUSTER = "harness_failure_cluster"
    #: A DEFECT invariant found violated by a row that entered the state after
    #: its guard landed (`services.invariants`). Report-only; escalates at one.
    INVARIANT_REENTERED = "invariant_reentered"
    #: A report-only invariant's violation from before its guard landed: nothing
    #: repairs it, so a person must (`Invariant.unrepaired_action`). Escalates at one.
    INVARIANT_UNREPAIRED = "invariant_unrepaired"


#: Auto-fix may only repair these (idempotent, zero agent runs). Lives here so
#: orchestration_profile can validate without importing workflow_monitor.
AUTO_FIXABLE_CONDITIONS = frozenset({MonitorCondition.STALE_CURSOR, MonitorCondition.EMPTIED_GROUP})


class MonitorMode(StrEnum):
    """How much the monitor is allowed to do about what it finds.

    `REPORT` is the default everywhere and the only safe default: repairing
    workflow state unattended is a decision, and the report costs nothing.
    """

    REPORT = "report"
    AUTOFIX = "autofix"
