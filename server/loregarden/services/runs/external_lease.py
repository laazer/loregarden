"""The one settlement an external-harness run ends through, whoever ends it.

Seven callers end a stage checked out to a harness, and before this only one of
them could: the harness's own `finish_external_stage`. The lapse sweep could
not, because the lease exempted the kind; the Stop button could not, because it
wrote a flag nothing polls. Giving each its own settlement branch would have
been seven copies of the parallel rule, and a copy is only wrong later — so the
part that decides *what settling means* lives here and the callers differ only
in what they pass.

The count is load-bearing and was wrong the first time it was written: "three"
stood while a fourth site (`run_cancellation.stop_with_orchestration`) already
settled a harness row bare. Four more were found by reading the source for the
class rather than the path — `settle_stopped_before_start`,
`run_service.fail_interrupted_runs`, `stopped_run_invariant.settle_stopped_runs`
— so the census and this sentence are both checked, at
`tests/test_external_settlement_sites.py`.

What the rule is, and why a copy loses it:

- **A parallel member settles alone.** `complete_run(advance_workflow=True)` on
  one member routes the whole stage off that lane's verdict and resets its
  siblings' committed work. `advance_workflow=not parallel` is the difference,
  and the stage is reconciled once — from every member's report together, when
  the last outstanding one has gone.
- **The orchestration lease is renewed only by the harness.** A harness handing
  a stage back is about to ask for the next one, so the gap between the two must
  not be reclaimable: `renew_lease=True` covers it. A sweep or a Stop press is
  the opposite case — the thing that would have renewed it is gone — and
  renewing there would hold the lane for a further ORCHESTRATION_LEASE after the
  act meant to free it (measured 15:10:13 → 15:36:25, 2026-12-24).
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.models.domain import (
    AgentRun,
    OrchestrationRun,
    RunStatus,
    Ticket,
)
from sqlmodel import Session


@dataclass(frozen=True)
class ExternalSettlement:
    """What settling one external-harness run did, for the caller's own reply."""

    run: AgentRun
    ticket: Ticket
    orch_run: OrchestrationRun | None
    #: Whether the run was a member of a parallel stage rather than a stage's only run.
    parallel: bool
    #: Members of that stage still in flight after this one settled.
    outstanding: int
    #: Whether the stage itself was settled, which a parallel stage only is at
    #: `outstanding == 0`.
    stage_finalized: bool


def settle_external_run(
    session: Session,
    run: AgentRun,
    *,
    status: RunStatus,
    stdout: str = "",
    stderr: str = "",
    renew_lease: bool,
) -> ExternalSettlement:
    """Settle one run checked out to a harness, and route its stage.

    `renew_lease` is explicit and has no default on purpose: it is the one
    parameter whose wrong value is invisible in a test of this function and
    costs half an hour of a lane in production, so every caller states it.

    Raises `ValueError` when the run was never checked out to a harness, and
    when a parallel stage's last member has no orchestration behind it to
    reconcile against. Neither is reachable from a row this control plane wrote
    — `_checked_out_run_view` stamps `external_harness` and
    `orchestration_run_id` in the same commit — and both are left to reach the
    caller as the refusal they already are rather than being restated as copy.
    """
    # Imported inside the call, not at module scope: `run_cancellation` is one of
    # this module's three callers and is reached from `orchestration_callbacks`'s
    # own import chain, so a top-level import here closes that cycle and fails
    # the server's first import.
    from loregarden.services.orchestration import OrchestrationService
    from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
    from loregarden.services.parallel_stage import (
        member_runs_and_results,
        reconcile_parallel_stage,
    )
    from loregarden.services.studio_routing import is_parallel_stage

    if run.external_harness is None:
        raise ValueError(f"Run {run.run_code} was not checked out to an external harness")

    orch_run = (
        session.get(OrchestrationRun, run.orchestration_run_id)
        if run.orchestration_run_id
        else None
    )
    if renew_lease and orch_run is not None:
        OrchestrationCallbackService(session).touch_lease(orch_run)

    ticket = session.get(Ticket, run.ticket_id)
    if not ticket:
        raise ValueError(f"Ticket not found: {run.ticket_id}")

    orch = OrchestrationService(session)
    stage_def = orch.stage_definition(ticket, run.stage_key)
    parallel = stage_def is not None and is_parallel_stage(stage_def)

    run = orch.complete_run(
        run,
        status=status,
        stdout=stdout,
        stderr=stderr,
        # One member's verdict must not route the whole stage. The stage settles
        # once, below, from every member's report together.
        advance_workflow=not parallel,
    )
    session.refresh(run)
    session.refresh(ticket)

    outstanding = 0
    stage_finalized = True
    if parallel:
        assert stage_def is not None  # narrowed by `parallel`
        outstanding, results = member_runs_and_results(session, ticket, stage_def, run.stage_key)
        stage_finalized = outstanding == 0
        if stage_finalized:
            if orch_run is None:
                raise ValueError(
                    f"Run {run.run_code} has no orchestration run, so its parallel "
                    "stage cannot be settled — re-check the stage out."
                )
            reconcile_parallel_stage(session, ticket, orch_run, run.stage_key, results)
            session.refresh(ticket)

    return ExternalSettlement(
        run=run,
        ticket=ticket,
        orch_run=orch_run,
        parallel=parallel,
        outstanding=outstanding,
        stage_finalized=stage_finalized,
    )
