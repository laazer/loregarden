"""The checks a stage passes before its agent starts, each able to park it.

In order: the provider (`services.runs.provider_dispatch_hold`: one out until a
known time is not started), the environment preflight (`services.doctor`), the handoff boundary
(`services.handoff_boundary`), then sibling file overlap. Each failure parks
the stage on an inbox approval rather than blocking the ticket (see
`services.stages.stage_parking`), except an overlap, which orders the ticket after the
sibling (`services.sibling_overlap_order`) and holds the stage until it lands;
only an overlap that cannot be ordered parks (`services.sibling_overlap_park`).

Every dispatch path converges on `CliAgentExecutor.execute`, which calls this
once the execution root and branch are settled. Lifted out of the executor when
the overlap check pushed it past its size cap.
"""

from __future__ import annotations

import logging
from pathlib import Path

from loregarden.models.domain import (
    AgentRun,
    DoctorStatus,
    RunStatus,
    StageStatus,
    Ticket,
    Workspace,
)
from loregarden.models.domain.path_claim_enums import ClaimOutcome
from loregarden.services.dependency_hold import holding_prerequisites, record_hold
from loregarden.services.dependency_readiness import UnmetPrerequisite
from loregarden.services.doctor import park_for_environment, preflight_run, preflight_summary
from loregarden.services.git.git_boundary import boundary_of_tree, stamp_run_boundary
from loregarden.services.handoff_boundary import (
    boundary_enforced,
    park_for_boundary,
    verdict_proceeds,
    verify_run_boundary,
)
from loregarden.services.instruction_chain import (
    format_instruction_chain,
    make_git_tracker,
    record_instruction_chain,
    resolve_instruction_chain,
)
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.preflight_ledger import PreflightLedger
from loregarden.services.runs.provider_dispatch_hold import held_for_unavailable_provider
from loregarden.services.sibling_overlap_order import order_after_overlapping_siblings
from loregarden.services.sibling_overlap_park import park_for_sibling_overlap
from loregarden.services.stages.stage_retry_budget import refund_stage_dispatch_budget
from loregarden.services.workflow_state import set_stage_status
from loregarden.services.workspace_paths import resolve_agent_context_dir
from loregarden.services.worktree_snapshot import TreeSnapshot
from sqlmodel import Session

logger = logging.getLogger(__name__)


def park_unless_fit_to_run(
    session: Session,
    orchestration: OrchestrationService,
    run: AgentRun,
    ticket: Ticket,
    workspace: Workspace,
    *,
    repo_root: Path,
    before: TreeSnapshot,
    ledger: PreflightLedger,
) -> AgentRun | None:
    """Record the tree this run inherited and run the checks. Returns the parked
    (cancelled) run when the stage must not proceed, or None to carry on.

    A run carrying `dispatch_waiver_approval_id` was dispatched by a person who
    saw a check fail and said run it anyway. It skips the *parking*, never the
    checking: the preflight and boundary results are still recorded on the run,
    because "a human waived it" and "the environment was fine" must not read
    the same afterwards. `maybe_warn_dispatch_waiver` puts it in the log.
    """
    stamp_run_boundary(session, run, boundary_of_tree(before))
    waived = bool(run.dispatch_waiver_approval_id)

    # Before anything else, and whatever a waiver says: a waiver answers a check
    # this machine ran, while a provider out until a known time refuses any run
    # before then, so spawning one only spends it.
    held = held_for_unavailable_provider(session, orchestration, run, ticket, workspace)
    if held is not None:
        return held

    # The environment first: a stage started in a checkout with core.bare set,
    # or under a leaked GIT_DIR, fails in ways that point at anything but the
    # cause. Recorded on the run whatever happens next.
    preflight = preflight_run(session, run, workspace, repo_root, ledger=ledger)
    chain = resolve_instruction_chain(
        repo_root,
        tracked=make_git_tracker(repo_root, before),
        agent_context_source=resolve_agent_context_dir(workspace),
    )
    record_instruction_chain(session, run, chain)
    session.commit()

    if any(finding.status is DoctorStatus.FAIL for finding in preflight) and not waived:
        park_for_environment(session, run=run, ticket=ticket, summary=preflight_summary(preflight))
        return _cancel(orchestration, run, _awaiting("Environment preflight failed"))

    if chain.verdict == "FAIL" and not waived:
        park_for_environment(
            session, run=run, ticket=ticket, summary=format_instruction_chain(chain)
        )
        return _cancel(orchestration, run, _awaiting("Instruction-file resolution failed"))

    verdict = verify_run_boundary(session, run, ticket)
    if not (verdict_proceeds(verdict) or not boundary_enforced(workspace) or waived):
        park_for_boundary(session, run=run, ticket=ticket, verdict=verdict)
        return _cancel(orchestration, run, _awaiting(f"Boundary check {verdict.value}"))

    if waived:
        return None
    # Dispatch requires a read that answered. An overlap nobody could order is
    # a person's question, and so is a check that could not be run at all: the
    # empty ordering this used to return reads exactly like a clear lane, and
    # proceeding on it is what put 11 conflicts on the integration branch in 60
    # days (`services.path_claims`' module docstring).
    ordering = order_after_overlapping_siblings(session, ticket, stage_key=run.stage_key)
    if ordering.outcome is ClaimOutcome.UNAVAILABLE:
        park_for_sibling_overlap(session, run=run, ticket=ticket, drops=ordering.drops)
        return _cancel(orchestration, run, _awaiting("The sibling file-claim check could not run"))
    if ordering.refused:
        park_for_sibling_overlap(session, run=run, ticket=ticket, refused=ordering.refused)
        return _cancel(orchestration, run, _awaiting("Sibling tickets claim the same files"))
    unmet = holding_prerequisites(session, ticket) if ordering.ordered else []
    if unmet:
        return _hold(session, orchestration, run, ticket, unmet)
    return None


def _hold(
    session: Session,
    orchestration: OrchestrationService,
    run: AgentRun,
    ticket: Ticket,
    unmet: list[UnmetPrerequisite],
) -> AgentRun:
    """Stop ``run`` and leave its stage PENDING under the dependency hold.

    The hold is recorded after the cancelled run, so `dependency_release`
    resumes the stage once the siblings land, as it does any held ticket. Not
    an attempt at the work, so the dispatch is refunded the way a park's is.
    """
    cancelled = _cancel(
        orchestration,
        run,
        "Ordered after sibling tickets claiming the same files: held until they land.",
    )
    instance, stages = orchestration._resolve_stages(ticket)
    if instance and stages:
        set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.PENDING)
        session.add(instance)
        session.add(ticket)
    refund_stage_dispatch_budget(session, ticket.id, run.stage_key)
    record_hold(session, ticket, unmet, stage_key=run.stage_key)
    return cancelled


def _awaiting(why: str) -> str:
    return f"{why}: awaiting human confirmation."


def _cancel(orchestration: OrchestrationService, run: AgentRun, stderr: str) -> AgentRun:
    return orchestration.complete_run(
        run, status=RunStatus.CANCELLED, stderr=stderr, advance_workflow=False
    )
