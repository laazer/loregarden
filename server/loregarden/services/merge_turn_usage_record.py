"""Integration merge runs that recorded nothing about what they ran on (1428).

Both merge turns for lg-milestone-that-1216 ran on `claude-opus-5` against an
agent pinned to Sonnet, and the only record of either was a Claude CLI session
transcript: `agent_runs.model`, `input_tokens` and `output_tokens` were all
NULL. 157 of the repair agent's 182 runs were in that state, 138 of them on this
lane. The cause was a usage recorder with no caller on the one-shot path, so the
re-entry shape is the same thing again — a new one-shot caller wired without the
sink.

The predicate reads the per-run record, never a config key. A detector whose
predicate reads a setting reports zero forever once the setting is armed, while
the state it was built to catch is still reachable.

**"Nothing recorded" is NULL *or* `RunUsageStatus.UNKNOWN`, and that is the
whole correctness of this detector.** `agent_runs.usage_status` is not nullable:
it is declared `RunUsageStatus` with default `UNKNOWN`, which is the empty
string, precisely so a row written before the column existed reads as "nobody
recorded a reason" rather than as a measurement (`enums.RunUsageStatus`). So a
row the recorder never touched carries `''`, not NULL — measured read-only on
the live database on 2026-11-12, where all 138 `integration-merge` rows are
`(model NULL, usage_status '')` and *none* is NULL. A predicate of `model IS
NULL AND usage_status IS NULL` therefore matches zero real rows and would
match zero future ones too, since an un-wired caller leaves the same default.
It would have passed its own tests (which construct NULL explicitly) and
detected nothing for the rest of its life.

Both halves are still required, and that is deliberate. A recorded model that
merely *disagrees* with the agent pin is indistinguishable from a legitimate
higher tier (`LOREGARDEN_TRIAGE_CLAUDE_MODEL` outranks every pin), so a detector
written that way would false-positive on a correct run. A turn that ran and
could not be priced records `UNAVAILABLE`, which is a measurement of its own and
is not a violation.

Nor is a run that never spent a turn. This lane settles two exits without ever
building an invocation — a conflict-free `git merge --no-ff --no-commit` that
the lane commits itself, and a stubbed profile that answers before the CLI is
reached — and the usage sink cannot fire on either. Those rows record
`RunUsageStatus.NO_TURN` in `integration_merge_agent._finish_run`, which is
why they are absent from `_UNRECORDED`: nothing was going to price them, so a
report-only defect finding about them would be noise that nothing can ever
clear. An un-wired caller is still caught, because a caller that builds an
invocation and drops the sink leaves `UNKNOWN`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timezone

from loregarden.models.domain import AgentRun, InvariantReentry, RunUsageStatus
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from loregarden.services.integration_merge_budget import INTEGRATION_MERGE_STAGE
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, col, or_, select

#: When the usage sink landed, and so the line between backlog and re-entry.
#: One constant, shared by this detector's own bound and by the registration in
#: `invariant_registry`: two copies is two answers to "what is backlog?", and
#: the one that drifts is the detector's.
#:
#: The detector bounds itself for the same reason `LAND_VERIFICATION_SINCE`
#: does. This invariant is report-only — a finished run's model and token counts
#: existed only in the CLI's stdout and cannot be recovered by anyone — and
#: `run_invariant` re-reports pre-`since` violations on EVERY pass for a
#: report-only invariant, so it is not self-limiting. Unbounded, the first
#: reconcile tick after boot would upsert 138 permanent `invariant_unrepaired`
#: findings about figures nobody can produce, and the next real re-entry would
#: arrive into noise nobody reads.
#:
#: Dated when the branch lands, not when the constant was first written. It was
#: 2026-11-12 through several rework rounds, by which time 25 pre-fix merge runs
#: (2026-11-12 to 2026-11-30) had fallen inside the window and would have been
#: reported as re-entry — a backlog row wearing the one label that says a writer
#: regressed. A `since` that predates the fix it watches is worse than no bound:
#: it spends the escalation this invariant exists to raise on rows the fix was
#: never in a position to prevent. If this branch sits unlanded for another
#: stretch, bump it again before landing.
MERGE_USAGE_SINCE = date(2026, 12, 5)

#: `NOT_RUN` is here beside `UNKNOWN` and `NO_TURN` is not. Both arrive from
#: `_finish_run`, in that order: it stamps `NO_TURN` when no invocation was ever
#: built, then `ensure_terminal_usage_status` closes anything still `UNKNOWN` as
#: `NOT_RUN` (lg-cycles-one-2849), because a merge settle never reaches
#: `complete_run`'s own backstop. So on this lane a `NOT_RUN` row is one where an
#: invocation DID exist and nothing priced it — the state this detector is for —
#: and leaving it out would hand a future un-wired caller a way past the backstop.
_UNRECORDED = (RunUsageStatus.UNKNOWN, RunUsageStatus.NOT_RUN)


def merge_runs_that_recorded_no_usage(session: Session) -> Sequence[Violation]:
    """Ended merge turns started on or after `MERGE_USAGE_SINCE` that priced nothing.

    Ended, because the usage sink fires when the CLI exits: a turn still working
    has recorded nothing yet, and a pass that met one reported a re-entry about a
    run that went on to record everything (run_ec8619, 2026-12-21).
    """
    since = datetime(
        MERGE_USAGE_SINCE.year, MERGE_USAGE_SINCE.month, MERGE_USAGE_SINCE.day, tzinfo=timezone.utc
    )
    runs = session.exec(
        select(AgentRun)
        .where(
            AgentRun.stage_key == INTEGRATION_MERGE_STAGE,
            col(AgentRun.status).in_(list(TERMINAL_RUN_STATUSES)),
            col(AgentRun.model).is_(None),
            or_(
                col(AgentRun.usage_status).is_(None),
                col(AgentRun.usage_status).in_(_UNRECORDED),
            ),
            # Naive UTC in SQLite, which is what `utcnow` writes.
            col(AgentRun.started_at) >= since.replace(tzinfo=None),
        )
        .order_by(col(AgentRun.started_at))
    ).all()
    return [
        Violation(
            subject_id=run.id,
            ticket_id=run.ticket_id,
            # The run's own start, so a violation is datable: an undatable one
            # counts as re-entry, which is the right way round but wrong here,
            # where every row this lane writes knows when it began.
            entered_at=run.started_at,
            detail=(
                f"merge turn {run.run_code} recorded neither a model nor a usage status; "
                "nothing tried to price it"
            ),
        )
        for run in runs
    ]


INTEGRATION_MERGE_RUNS_RECORD_THEIR_USAGE = Invariant(
    name="integration_merge_runs_record_their_usage",
    ticket="lg-milestone-that-1428",
    statement="no integration merge run records neither the model it ran on nor why it could not",
    detect=merge_runs_that_recorded_no_usage,
    # Report-only: a finished run's figures cannot be recovered. The model it
    # ran on and what it cost existed only in the CLI's own stdout, which is
    # gone, and inferring either into `agent_runs.model` would be fabrication.
    # Only a code fix stops the next one, which is why this is DEFECT: a
    # violation entered after `since` means a one-shot caller was wired without
    # the usage sink.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=MERGE_USAGE_SINCE,
    prevented_by=(
        "server/tests/test_integration_merge_usage.py"
        "::test_a_merge_turn_records_its_model_and_tokens_on_every_exit"
    ),
    unrepaired_action=(
        "Nothing recoverable on the run itself — read the turn's model off its CLI "
        "transcript if it is still on disk, then find the one-shot caller that built "
        "an invocation without passing a usage_sink to run_cli_agent_turn"
    ),
    clears_resolved=True,
)
