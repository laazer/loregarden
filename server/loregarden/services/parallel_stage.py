"""Parallel-stage semantics, shared by every driver that can run one.

A parallel stage fans out to ``stage_def.parallel_agents``: several agents run
the same stage concurrently over the same tree, and the stage settles only once
all of them have. Two drivers do that today — the built-in orchestrator, which
spawns the members itself, and the external-harness protocol, which hands them
out over MCP and is told about each one coming back — and the *semantics* must
not differ between them: same shared worktree, same per-member stage-report
artifact, same rework routing when a member rejects.

So the semantics live here, and the drivers only supply the members' results.
Everything a driver still owns — how a member is executed, and when — stays with
the driver.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from loregarden.core.state_machine import StateMachine
from loregarden.models.domain import (
    AgentRun,
    ArtifactKind,
    BlockKind,
    BlockOrigin,
    HumanActionTier,
    OrchestrationRun,
    ParallelAgentSpec,
    ReworkStopReason,
    RunStatus,
    StageReportStatus,
    StageStatus,
    Ticket,
    WorkflowStageDef,
    Workspace,
)
from loregarden.services.block_settlement import RepairPolicy, settle_block
from loregarden.services.branch_takes_target import MergeTurnSeat
from loregarden.services.criterion_split import split_instead_of_pausing
from loregarden.services.dependency_hold import link_reported_prerequisites
from loregarden.services.finding_bar import PriorFinding, settle_review, settled_as_recorded
from loregarden.services.git.git_branch import ensure_ticket_branch
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.orchestration_profile import ProfileUnreadableError
from loregarden.services.parallel_provider_refusal import (
    block_on_refused_model,
    lane_refusal,
    moved_lanes_to_next_provider,
)
from loregarden.services.parallel_sole_lane import block_on_blocked_lane
from loregarden.services.prepared_action import PreparedAction
from loregarden.services.primary_checkout import DirtyPrimaryCheckoutError
from loregarden.services.provider_errors import model_unavailable
from loregarden.services.pull_request_park import (
    park_on_reported_pull_requests,
    reported_pull_requests,
)
from loregarden.services.recheck_round import prior_findings
from loregarden.services.recorded_paths import ticket_recorded_paths
from loregarden.services.review_dispatch import members_called_for
from loregarden.services.rework_brief import rework_context
from loregarden.services.rework_feedback import (
    record_reroute_exhausts_budget,
    stop_reason_text,
)
from loregarden.services.rework_pause import file_rework_pause
from loregarden.services.runs.run_failure import CHECKOUT_FAILED_PREFIX
from loregarden.services.runs.run_rule_check_settlement import pass_was_sent_back, rule_hold
from loregarden.services.runs.run_worktree_commit import commit_succeeded_run_worktree
from loregarden.services.stages.branch_owner import rework_owner
from loregarden.services.stages.stage_report import (
    StageReport,
    is_transient_failure,
    parse_stage_report,
    stage_report_artifact_content,
)
from loregarden.services.stages.stage_verdict import (
    collect_signals,
    derive_verdict,
    report_with_verdict,
)
from loregarden.services.target_branch import TargetBranchError, resolve_target_branch
from loregarden.services.target_branch_memo import target_branch_once
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tickets.ticket_worktree import resolve_execution_root
from loregarden.services.unresolved_ledger import LedgerActor, settle_unresolved
from loregarden.services.usage_limit_wait import record_usage_limit_wait, resume_note
from loregarden.services.usage_limits import (
    UsageLimit,
    run_usage_limit,
    usage_limit_blocking_issue,
)
from loregarden.services.visual_qa_result import visual_qa_environment_fault
from loregarden.services.workflow_routing import apply_stage_route, previous_stage_key
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.workflow_state import set_stage_status
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlalchemy.orm import object_session
from sqlmodel import Session, select

#: Stage-report statuses that make a member a rejection rather than a pass. The
#: report contract owns this vocabulary (see ``services.stages.stage_report``), which is
#: why it is a set of its literals rather than an enum of ours.
_REJECTING_REPORT_STATUSES = frozenset({"fail", "needs_rework", "blocked"})
_PASSING_REPORT_STATUS = "pass"

#: Artifact kind a stage report is filed under.
_STAGE_REPORT_ARTIFACT_KIND = "context"

#: Transition outcome a rejected parallel stage routes on.
_REJECT_OUTCOME = "reject"


@dataclass(frozen=True)
class ParallelMemberResult:
    """One member's contribution to settling a parallel stage.

    ``failure`` is empty for a member that passed. Fail-closed: a clean exit with
    no parseable stage report is a failure, because a stage nobody reported on
    cannot be said to have passed.

    ``transient`` separates the two kinds of failure that are not rejections: the
    infrastructure ones (an API limit, a CLI that could not authenticate) and the
    protocol one (a clean exit carrying no readable report). Both mean the
    member's verdict is unknown rather than negative, so both pause for a retry
    instead of rerouting the work upstream and spending a round of the loop cap.

    ``environment_fault`` is the third: the member could not do its job because
    the workspace is missing something only a person can commit (the visual
    lane's instance and runner declarations). Its text names the workspace and
    the files; the stage blocks on it once instead of rerouting.

    ``usage_limit`` is the provider limit that killed the member's run, with
    ``run_id`` naming that run. A transient failure like any other API limit,
    except that it says when it lifts: the stage parks until then instead of
    spending a repair turn against the same exhausted quota.
    """

    agent_id: str
    failure: str = ""
    report: StageReport | None = None
    transient: bool = False
    environment_fault: str = ""
    usage_limit: UsageLimit | None = None
    run_id: str = ""
    #: The provider refusing the run's model (`provider_errors.model_unavailable`),
    #: with ``run_id`` naming the run. Like a usage limit, not the work's failure.
    refused_model: str = ""


def member_result(
    agent_id: str,
    *,
    status: RunStatus,
    stdout: str,
    stderr: str,
    session: Session | None = None,
    ticket: Ticket | None = None,
    stage_def: WorkflowStageDef | None = None,
    priors: list[PriorFinding] | None = None,
    run_id: str = "",
    finished_at: datetime | None = None,
) -> ParallelMemberResult:
    """Judge one member from what its run produced.

    ``finished_at`` anchors a relative usage-limit reset ("resets in 6 days")
    at the run's end: this is re-judged on every reconcile, and a reset read
    against the reconcile's clock would move every time.

    When ``session``/``ticket``/``stage_def`` are present, the member's claimed
    stdout pass is derived (handoff_expected=False). Callers without a ticket
    (infrastructure tests) still judge the envelope alone.
    """
    # Pure: the lane is re-judged on every reconcile; the decision was
    # recorded once, when the run completed (`finding_bar.admit_run_report`).
    report, _ = settle_review(
        parse_stage_report(stdout),
        agent_id=agent_id,
        stage=stage_def,
        priors=priors or [],
    )
    if session is not None and run_id:
        # What running the findings' tests found, at completion (`reject_tests`).
        report = settled_as_recorded(session, run_id, report)
    if status != RunStatus.SUCCEEDED:
        limit = (
            run_usage_limit(status, stdout, stderr, now=_utc(finished_at))
            if report is None
            else None
        )
        refused_model = (
            model_unavailable(stdout, stderr) if report is None and limit is None else ""
        )
        refused = limit is not None or bool(refused_model)
        return ParallelMemberResult(
            agent_id=agent_id,
            failure=f"{agent_id}: {stderr or 'agent run failed'}",
            report=report,
            # Infrastructure failures (API/usage limit, an unauthenticated CLI)
            # are not rework rejections; reconciliation pauses for a retry
            # instead of rerouting upstream on them.
            transient=is_transient_failure(stdout, stderr) or refused,
            usage_limit=limit,
            run_id=run_id if refused else "",
            refused_model=refused_model,
        )
    if report is None:
        return ParallelMemberResult(
            agent_id=agent_id,
            failure=f"{agent_id}: missing <<<LOREGARDEN_STAGE_REPORT>>> block",
            # A protocol failure, not a rejection. The member exited cleanly and
            # said nothing this can read, so its verdict is *unknown* — and
            # unknown is not "this work needs rework". Counting it as one used to
            # send the ticket back to `implement` over an envelope the reviewer
            # failed to print, and spend a round of the loop cap doing it: of the
            # four rounds that paused blob-procedural-sdf-36, three were this and
            # a locked database, while every reviewer that did report said pass.
            # Transient routes it to the same retry pause an API limit gets, so
            # the stage still does not pass (fail-closed is unchanged) and the
            # dispatch budget still bounds a member that never reports.
            transient=True,
        )
    if session is not None and ticket is not None and stage_def is not None:
        verdict = derive_verdict(
            collect_signals(
                session,
                ticket,
                report=report,
                tool_outcome=None,
                stage_def=stage_def,
                handoff_expected=False,
                agent_id=agent_id,
            )
        )
        # The order comes from this ticket's own resolved workflow, never a
        # literal list: an unknown key makes `_can_hold` return True, so a
        # hardcoded order is wrong *and* silent on every workspace whose
        # workflow differs from the one it was written against.
        _, resolved_stages = resolve_ticket_stages(session, ticket)
        remaining = settle_unresolved(
            session,
            ticket,
            verdict.unresolved,
            LedgerActor(agent_id=agent_id, stage_key=stage_def.key),
            waivers=tuple(report.waivers),
            current_stage_key=stage_def.key,
            stage_keys_in_order=[stage.key for stage in resolved_stages],
        )
        verdict = verdict.after_settle(remaining)
        report = report_with_verdict(report, verdict, current_stage=stage_def.key)
        if verdict.status is not StageReportStatus.PASS:
            return ParallelMemberResult(
                agent_id=agent_id,
                failure=f"{agent_id}: {report.reroute_context or 'agent reported failure'}",
                report=report,
                # A member that could not have done the work (no tool calls) is
                # the harness failing, routed to the same pause as an API limit.
                transient=verdict.block_kind is BlockKind.HARNESS,
                environment_fault=(
                    visual_qa_environment_fault(session, ticket, agent_id=agent_id)
                    if verdict.block_kind is BlockKind.HUMAN_ACTION
                    else ""
                ),
            )
        return ParallelMemberResult(agent_id=agent_id, report=report)
    if report.status in _REJECTING_REPORT_STATUSES:
        return ParallelMemberResult(
            agent_id=agent_id,
            failure=f"{agent_id}: {report.reroute_context or 'agent reported failure'}",
            report=report,
        )
    return ParallelMemberResult(agent_id=agent_id, report=report)


def member_result_from_run(run: AgentRun) -> ParallelMemberResult:
    """Judge one member from its settled run row."""
    session = object_session(run)
    ticket = session.get(Ticket, run.ticket_id) if session is not None else None
    stage_def = _stage_def_for_run(session, ticket, run.stage_key) if ticket else None
    return member_result(
        run.agent_id,
        status=run.status,
        stdout=run.stdout or "",
        stderr=run.stderr or "",
        session=session,
        ticket=ticket,
        stage_def=stage_def,
        priors=prior_findings(session, ticket, run) if session and ticket else [],
        run_id=run.id,
        finished_at=run.finished_at,
    )


def member_passed(run: AgentRun | None) -> bool:
    """Whether this member is done and does not need running again.

    True only when the run succeeded and ``derive_verdict`` status is pass, not
    merely that stdout parsed as pass.
    """
    if run is None or run.status != RunStatus.SUCCEEDED:
        return False
    if pass_was_sent_back(object_session(run), run):
        return False
    result = member_result_from_run(run)
    return (
        not result.failure
        and result.report is not None
        and result.report.status == _PASSING_REPORT_STATUS
    )


def _stage_def_for_run(
    session: Session | None, ticket: Ticket | None, stage_key: str
) -> WorkflowStageDef | None:
    if session is None or ticket is None or not stage_key:
        return None
    _, stages = resolve_ticket_stages(session, ticket)
    return next((stage for stage in stages if stage.key == stage_key), None)


def member_skill_name(stage_def: WorkflowStageDef, spec: ParallelAgentSpec) -> str:
    """The skill a member runs under: its own, else the stage's."""
    return spec.skill_name or stage_def.skill_name


def latest_member_run(
    session: Session,
    ticket: Ticket,
    stage_def: WorkflowStageDef,
    stage_key: str,
    spec: ParallelAgentSpec,
) -> AgentRun | None:
    """This member's most recent run of this stage, or None if it never ran.

    Lanes may share an agent and differ only by skill — three planners under
    different lenses, say. Matching on agent alone would let one finished lane
    answer for its siblings, so the skill is part of the identity.
    """
    return session.exec(
        select(AgentRun)
        .where(
            AgentRun.ticket_id == ticket.id,
            AgentRun.stage_key == stage_key,
            AgentRun.agent_id == spec.agent_id,
            AgentRun.skill_name == member_skill_name(stage_def, spec),
        )
        .order_by(AgentRun.created_at.desc())
    ).first()


def _target_branch_once(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    *,
    workspace_root: Path,
) -> Callable[[], str]:
    """This stage's target branch, resolved at most once and only when asked.

    Built per stage inside `prepare_tree_for_parallel_stage` — see
    `services/target_branch_memo` for why all three of lazy, once and
    not-caching-a-failure are load-bearing, and why the memo must not outlive
    the stage.

    The resolution is written as a closure over this module's own
    `resolve_target_branch` global, read at call time, because that is the
    binding the tests pinning *where* resolution happens patch. The same idiom
    `CliAgentExecutor._target_branch_once` already documents.

    `repo_root` is the workspace root and not the execution root: resolution
    writes refs, refs are shared across every worktree of a repository, and the
    integration-branch bookkeeping belongs in the shared checkout (779 S3).
    """
    return target_branch_once(
        lambda: resolve_target_branch(session, ticket, workspace, repo_root=workspace_root)
    )


def prepare_tree_for_parallel_stage(
    session: Session,
    ticket: Ticket,
    stage_key: str,
    runs: list[AgentRun],
    *,
    stamped: list[AgentRun],
) -> str:
    """Have the tree the members will share ready before any of them start.

    Resolved once, here, rather than by each member: the workers run
    concurrently and would otherwise race to create the ticket's worktree and
    end up in three different trees. One resolution is also one refresh, which
    is why the members are dispatched with ``skip_git_branch=True``.

    The tree is prepared wherever it is — the ticket's own worktree included.
    This used to return early for anything that was not the shared checkout,
    which is every worktree run, so a prerequisite that landed after the tree
    was cut stayed invisible to it (lg-milestone-that-779). The target branch is
    still resolved against the shared checkout (S3): resolution writes refs, and
    refs are shared across worktrees.

    ``stamped`` is the subset of ``runs`` **this** pass opened, and therefore
    the only members a failure here may settle. A resuming external fan-out's
    ``runs`` also holds members adopted from a prior pass: those are work the
    harness is still holding, and failing one destroys it unrecoverably, since
    nothing else ever settles an external run (lg-milestone-that-974 AC14). The
    builtin driver stamps every member it passes, so there the two are equal.

    Returns an error message (and finalizes the stage as BLOCKED) on failure,
    else an empty string. A failure from the resolvers also settles the members
    this pass stamped, so none is left reading as a live agent; the
    dirty-checkout failure above does not, for the reason ``_fail_stamped_members``
    gives.
    """
    workspace = workspace_for_ticket(session, ticket)
    if not workspace or not runs:
        return ""

    workspace_root = resolve_workspace_root(workspace)
    if not workspace_root.is_dir():
        return ""

    # One answer for the whole stage, built here rather than above the three
    # guards: it is lazy, so the paths that return before this write no refs.
    once = _target_branch_once(session, ticket, workspace, workspace_root=workspace_root)
    try:
        execution_root = resolve_execution_root(
            session, runs[0], ticket, workspace, resolve_target=once
        )
        ensure_ticket_branch(
            execution_root,
            ticket,
            session=session,
            start_point=once(),
            ignoring=ticket_recorded_paths(session, ticket),
            seat=MergeTurnSeat(session, workspace, ticket),
        )
    except DirtyPrimaryCheckoutError as exc:
        # Blocked like any checkout failure — the members never started — and
        # filed with the paths, where the operator looks (864).
        OrchestrationCallbackService(session).attach_artifact(
            ticket,
            kind=ArtifactKind.ERROR,
            title=exc.artifact_title(stage_key=stage_key),
            content=exc.artifact_content(stage_key=stage_key),
        )
        return _block_on_checkout_failure(session, ticket, stage_key, exc)
    except (
        ValueError,
        subprocess.CalledProcessError,
        TargetBranchError,
        ProfileUnreadableError,
    ) as exc:
        # `TargetBranchError` reaches here from `resolve_execution_root` as well
        # as from the resolution below: cutting the worktree resolves the same
        # target branch, and an integration branch that cannot take its base
        # must block the stage rather than escape the dispatcher (779).
        #
        # `ProfileUnreadableError` is additive and a regression guard, not new
        # behaviour: both resolvers above read the orchestration profile
        # (`resolve_target_branch` -> `resolve_orchestration_profile`), so a
        # schema-invalid profile was already caught here as pydantic's
        # `ValidationError` — a `ValueError`. It is a `RuntimeError` now, and
        # both callers of this helper have already stamped one `AgentRun` per
        # member, so without the name it escapes the dispatcher and leaves
        # those members RUNNING with nothing behind them and nothing that
        # settles them (lg-milestone-that-1215 Risk 4).
        _fail_stamped_members(session, ticket, stamped, exc)
        return _block_on_checkout_failure(session, ticket, stage_key, exc)
    return ""


def _fail_stamped_members(
    session: Session, ticket: Ticket, stamped: list[AgentRun], exc: Exception
) -> None:
    """Settle the members this pass opened, so none is left reading as alive.

    The members are stamped RUNNING and committed before the tree is prepared,
    so a failure there leaves one orphan run per member: a row that reads as a
    live agent with nothing behind it. The stage block is what an operator sees
    and it says nothing about the runs. An external-harness member is now reaped
    by the lapse sweep if nothing else gets there (lg-carry-product-3507 gave the
    kind a two-hour lease), but two hours of a held lane is not the answer to a
    failure this pass can settle in the same breath — and until that ticket the
    kind was exempt outright, which is why settling here is the whole mechanism
    and not a tidy-up.

    Called from the resolver handler and not from the dirty-checkout one above.
    That handler's stranding is older than this change and unchanged by it,
    while R5's retry-budget fallback is what newly lets a profile that will not
    parse reach the resolvers *after* the members are stamped: before it, the
    first profile read raised during the dispatch decision with nothing stamped
    at all (measured, lg-milestone-that-1215 Risk 4). Widening this to the
    dirty-checkout path would also double the ERROR artifacts an operator reads
    there, which 864 pinned deliberately.

    Run-level only: ``settle_failed_handoff_run`` would also put the stage back
    to PENDING, the opposite of the BLOCKED state this failure is reported
    through.
    """
    orch = OrchestrationService(session)
    message = f"{CHECKOUT_FAILED_PREFIX}{exc}"
    for member in stamped:
        session.refresh(member)
        if member.status == RunStatus.RUNNING:
            orch.complete_run(
                member, status=RunStatus.FAILED, stderr=message, advance_workflow=False
            )


def _block_on_checkout_failure(
    session: Session, ticket: Ticket, stage_key: str, exc: Exception
) -> str:
    message = f"{CHECKOUT_FAILED_PREFIX}{exc}"
    orch = OrchestrationService(session)
    orch.finalize_stage(
        ticket,
        stage_key,
        status=StageStatus.BLOCKED,
        blocking_message=message,
    )
    instance, stages = orch._resolve_stages(ticket)
    # No orchestration run reaches here — this runs before the members are
    # dispatched — so the turn cannot be spent. Settled anyway, so the block
    # carries its kind and says why it got no repair (802).
    settle_block(
        session,
        ticket,
        instance=instance,
        stages=stages,
        stage_key=stage_key,
        message=message,
    )
    session.refresh(ticket)
    return message


def member_runs_and_results(
    session: Session,
    ticket: Ticket,
    stage_def: WorkflowStageDef,
    stage_key: str,
) -> tuple[int, list[ParallelMemberResult]]:
    """How many members are still outstanding, and how the settled ones judged.

    A member is outstanding while it has no run of this stage at all, or its
    latest one is still in flight. The stage cannot settle until none are.

    Public, and here, because three drivers ask it now: the external-harness
    protocol, and `run_resupervise` settling a member whose server died. A
    reattach *will* land on a parallel stage — this ticket's own `plan` stage
    has three members — and a second copy of this is a second answer to
    "is the stage done".

    A member the ticket's diff does not call for (`review_dispatch`) is never
    dispatched, so it is neither outstanding nor a result.
    """
    outstanding = 0
    results: list[ParallelMemberResult] = []
    for spec in members_called_for(session, ticket, stage_def, stage_key):
        latest = latest_member_run(session, ticket, stage_def, stage_key, spec)
        if latest is None or latest.status == RunStatus.RUNNING:
            outstanding += 1
            continue
        results.append(member_result_from_run(latest))
    return outstanding, results


def reconcile_parallel_stage(
    session: Session,
    ticket: Ticket,
    orch_run: OrchestrationRun,
    stage_key: str,
    results: list[ParallelMemberResult],
) -> tuple[bool, str]:
    """Settle a parallel stage from every member's result.

    Files each member's stage report as an artifact, then either finalizes the
    stage DONE or routes the rework its rejections ask for.

    ``True`` means **the caller need not block the ticket** — not that the stage
    passed. Three things satisfy it: every member passed, the rework was routed
    upstream, or the stage was re-armed for its one repair turn (802). Only the
    first is a verdict; the other two are "this is handled, keep going", and the
    driver's own `_stage_wants_another_attempt` is what re-dispatches. Read it
    as "settled", never as "passed" — a test that asserted `ok is False` to mean
    "nobody reported on this stage" was reading it the second way.
    """
    callbacks = OrchestrationCallbackService(session)
    for result in results:
        if result.report is None:
            continue
        callbacks.attach_artifact(
            ticket,
            kind=_STAGE_REPORT_ARTIFACT_KIND,
            title=f"Stage report — {stage_key} ({result.agent_id})",
            content=stage_report_artifact_content(stage_key, result.report),
        )

    failures = [result.failure for result in results if result.failure]
    if failures:
        return _route_parallel_stage_failures(session, ticket, orch_run, stage_key, results)

    orch = OrchestrationService(session)
    # Members share one repo_path; commit once before DONE so land sees HEAD.
    commit = commit_succeeded_run_worktree(session, ticket, None)
    if commit.error:
        orch.finalize_stage(
            ticket, stage_key, status=StageStatus.BLOCKED, blocking_message=commit.error
        )
        instance, stages = orch._resolve_stages(ticket)
        settle_block(
            session,
            ticket,
            orch_run,
            instance=instance,
            stages=stages,
            stage_key=stage_key,
            message=commit.error,
        )
        session.refresh(ticket)
        return True, ""
    held = _rule_checks_hold_stage(session, ticket, orch_run, stage_key)
    if held is not None:
        return held
    orch.finalize_stage(ticket, stage_key, status=StageStatus.DONE)
    session.refresh(ticket)
    return True, ""


def _rule_checks_hold_stage(
    session: Session,
    ticket: Ticket,
    orch_run: OrchestrationRun,
    stage_key: str,
) -> tuple[bool, str] | None:
    """Hold a stage every lane passed, when a lane broke a check it was given.

    The same stage runs again, and only the lanes that broke one (`member_passed`).
    Answers as `reconcile_parallel_stage` does; None when the stage's pass stands.
    """
    stage_def = _stage_def_for_run(session, ticket, stage_key)
    if stage_def is None:
        return None
    runs = [
        run
        for spec in members_called_for(session, ticket, stage_def, stage_key)
        if (run := latest_member_run(session, ticket, stage_def, stage_key, spec))
    ]
    hold = rule_hold(session, ticket, stage_key, runs)
    if hold is None:
        return None
    if hold.for_person:
        OrchestrationCallbackService(session).block_ticket(
            orch_run,
            ticket,
            origin=BlockOrigin.CONTROL_PLANE,
            repair=RepairPolicy.withheld("A rule check asks a person about this stage."),
            stage_key=stage_key,
            message=hold.message,
        )
        file_rework_pause(
            session,
            ticket,
            stage_key=stage_key,
            target_stage=stage_key,
            message=hold.message,
            path_crossing=True,
        )
        session.refresh(ticket)
        return False, hold.message
    orch = OrchestrationService(session)
    instance, stages = orch._resolve_stages(ticket)
    if instance is None:
        raise ValueError(f"{ticket.external_id} has no workflow to send '{stage_key}' back in")
    apply_stage_route(
        ticket,
        instance,
        stages,
        orch._resolve_transitions(ticket),
        from_key=stage_key,
        outcome=_REJECT_OUTCOME,
        next_stage_key=stage_key,
        blocking_issues=hold.message,
    )
    session.add_all([ticket, instance])
    session.commit()
    session.refresh(ticket)
    return True, hold.message


def _agent_the_lenses_name(rejecting: list[StageReport], target_stage: str) -> str:
    """The agent every rejecting lens that named one for ``target_stage`` named, or "".

    All three lenses that rejected lmkr-deploy-product-45 named
    backend_implementer and frontend_implementer ran, because nothing here read
    the field. Two different names are no answer: the files decide then.
    """
    named = {
        report.reroute_to_agent.strip()
        for report in rejecting
        if report.reroute_to_agent and report.reroute_to_stage == target_stage
    }
    return named.pop() if len(named) == 1 else ""


def _link_reported_waits(
    session: Session, ticket: Ticket, results: list[ParallelMemberResult]
) -> str:
    """Link every prerequisite a member's `blocked_kind: tickets` names; what failed."""
    problems: list[str] = []
    for result in results:
        report = result.report
        if (
            report
            and report.status == StageReportStatus.BLOCKED
            and report.blocked_kind is BlockKind.TICKETS
        ):
            problems += link_reported_prerequisites(session, ticket, report.waiting_on)
    return "; ".join(problems)


def _wait_as_reported(
    session: Session, ticket: Ticket, stage_key: str, results: list[ParallelMemberResult]
) -> tuple[bool, str]:
    """Record what the lenses say the ticket waits for. Whether that parked it, and
    what could not be waited for, ready to append to the stage's message.

    A ticket waited for is linked, so the dispatch the routing leads to is held
    until it lands; the routing still runs, because the other lenses' feedback is
    the rework once it does. A pull request parks the ticket instead.
    """
    unlinked = _link_reported_waits(session, ticket, results)
    said = f"; prerequisites that could not be linked: {unlinked}" if unlinked else ""
    parked, refusal = _park_on_pull_request(session, ticket, stage_key, results)
    return parked, f"{said}; {refusal}" if refusal else said


def _park_on_pull_request(
    session: Session, ticket: Ticket, stage_key: str, results: list[ParallelMemberResult]
) -> tuple[bool, str]:
    """Park the ticket on the pull request a lens waits for. Whether it did, and why not.

    Not when another lens rejected the work or found the workspace missing a
    file: that can be acted on now, and the wait is named again when the stage
    next runs.
    """
    waiting = [result for result in results if reported_pull_requests(result.report)]
    others = [result for result in results if result not in waiting]
    if (
        not waiting
        or any(result.environment_fault for result in results)
        or _genuinely_rejecting(others)
    ):
        return False, ""
    report = waiting[0].report
    if report is None:
        return False, ""
    refusal = park_on_reported_pull_requests(session, ticket, report, stage_key=stage_key)
    session.refresh(ticket)
    return not refusal, refusal


def _unmet_named(results: list[ParallelMemberResult]) -> list[str]:
    """Every criterion any lens named unmet, once each, in the order first named."""
    named: list[str] = []
    for result in results:
        for criterion in result.report.unmet_criteria if result.report else []:
            if criterion not in named:
                named.append(criterion)
    return named


def _block_on_environment_fault(
    session: Session,
    ticket: Ticket,
    orch_run: OrchestrationRun,
    stage_key: str,
    results: list[ParallelMemberResult],
    message: str,
) -> tuple[bool, str]:
    """Block once, for a person, on what the workspace is missing (lg-tickets-reach-2970).

    Checked before every other route, a genuine rejection from another lane
    included: rework would re-run this stage into the same missing file, and
    every round counts toward `MAX_REWORK_REROUTES`. The other lanes' failures
    ride along in the message, so a resume after the fix still has them. No
    repair turn either: an agent on this ticket cannot commit to the
    workspace's repository. The prepared action is what files the one
    human-action card a control-plane block otherwise never gets.
    """
    fault = " ".join(result.environment_fault for result in results if result.environment_fault)
    others = "; ".join(
        result.failure for result in results if result.failure and not result.environment_fault
    )
    block_message = f"{fault} Other lanes: {others}" if others else fault
    OrchestrationCallbackService(session).block_ticket(
        orch_run,
        ticket,
        origin=BlockOrigin.CONTROL_PLANE,
        repair=RepairPolicy.withheld(
            "the workspace is missing a file only a person can commit; re-running the lane "
            "cannot add it"
        ),
        stage_key=stage_key,
        message=block_message,
        prepared_action=PreparedAction(
            tier=HumanActionTier.MANUAL,
            attempted=(
                "The visual QA lane recorded not_captured, and the server re-read the "
                "workspace's declarations for this ticket and confirmed them missing."
            ),
        ),
        declared=BlockKind.HUMAN_ACTION,
    )
    session.refresh(ticket)
    return False, message


def _hold_without_rework(
    session: Session,
    ticket: Ticket,
    orch_run: OrchestrationRun,
    stage_key: str,
    results: list[ParallelMemberResult],
    message: str,
) -> tuple[bool, str] | None:
    """The routes that hold the stage instead of reworking it, or None for rework.

    A missing workspace file outranks everything, a genuine rejection included;
    a stage's only lane saying it is blocked is that stage's block;
    a provider's refusal (a usage limit, a model the plan lacks) moves the stage
    to the next provider in the chain, or parks or blocks it, only when no lens
    genuinely rejected.
    """
    if any(result.environment_fault for result in results):
        return _block_on_environment_fault(session, ticket, orch_run, stage_key, results, message)
    reports = [result.report for result in results]
    blocked = block_on_blocked_lane(session, ticket, orch_run, stage_key, reports, message)
    if blocked is not None:
        return blocked
    if _genuinely_rejecting(results):
        return None
    refused = [
        (result.run_id, refusal)
        for result in results
        if result.run_id
        and (refusal := lane_refusal(result.usage_limit, result.refused_model)) is not None
    ]
    if refused and moved_lanes_to_next_provider(session, ticket, stage_key, refused):
        return True, message
    limited = [result for result in results if result.usage_limit is not None]
    if limited:
        return _park_on_usage_limit(session, ticket, orch_run, stage_key, limited, message)
    refused_model = next((result.refused_model for result in results if result.refused_model), "")
    if refused_model:
        return block_on_refused_model(session, ticket, orch_run, stage_key, refused_model, message)
    return None


def _route_parallel_stage_failures(
    session: Session,
    ticket: Ticket,
    orch_run: OrchestrationRun,
    stage_key: str,
    results: list[ParallelMemberResult],
) -> tuple[bool, str]:
    """Route a rejected parallel stage's rework: record the reviewers' feedback for
    the re-run agent and either reroute upstream, spend the stage's repair turn,
    or, at the loop cap, block for a human. Pairs with
    run_report_settlement._reroute_or_block_for_rework (single-stage).

    Returns the same "no block needed" boolean `reconcile_parallel_stage` does —
    see its docstring for why that is not the same as "passed".
    """
    orch = OrchestrationService(session)
    callbacks = OrchestrationCallbackService(session)
    message = "; ".join(result.failure for result in results if result.failure)
    parked, unwaited = _wait_as_reported(session, ticket, stage_key, results)
    if parked:
        return True, message
    message += unwaited
    held = _hold_without_rework(session, ticket, orch_run, stage_key, results, message)
    if held is not None:
        return held
    transient = any(result.transient for result in results)
    transitions = orch._resolve_transitions(ticket)

    # Prefer an agent-specified reroute target (highest-confidence among
    # reject/needs_rework reports) over the template's `reject` transition —
    # apply_stage_route falls back to the template route, then to the immediately
    # preceding stage, when this is empty.
    rejecting = [
        result.report
        for result in results
        if result.report
        and result.report.status in _REJECTING_REPORT_STATUSES
        and result.report.reroute_to_stage
    ]
    rejecting.sort(key=lambda report: report.confidence, reverse=True)
    agent_to_key = rejecting[0].reroute_to_stage if rejecting else ""
    # Every lens that rejected, with its criteria and tests, not only the
    # most confident one that also named a stage (`rework_brief`).
    agent_context = rework_context(
        [
            (result.agent_id, result.report)
            for result in results
            if result.failure and not result.transient and result.report is not None
        ],
        "",
    )

    instance, stages = orch._resolve_stages(ticket)

    if transient and not rejecting:
        # The only failures were infrastructure (API/usage limit, overload, a CLI
        # that could not authenticate) or protocol (a clean exit with no readable
        # stage report), and no reviewer produced a genuine rejection. Rerouting
        # to `implement` would waste a cycle and, via the rework loop cap, inch
        # toward blocking for the wrong reason. A genuine rejection from another
        # reviewer (rejecting non-empty) still takes precedence and is rerouted
        # below with its real feedback.
        #
        # This is the likeliest place in the whole workflow to lose a stage
        # report — N lenses, N chances to drop the envelope — and until 802 it
        # was the one shape a repair turn could never reach, so it went straight
        # to a person every time. Offer the turn first; the block still waits
        # for a person when the turn cannot be spent, and says why.
        block_message = (
            f"'{stage_key}' stage hit a transient infrastructure or protocol error, not "
            f"a rework rejection. ({message[:300]})"
        )
        settlement = settle_block(
            session,
            ticket,
            orch_run,
            instance=instance,
            stages=stages,
            transitions=transitions,
            stage_key=stage_key,
            message=block_message,
            # Transient by construction: `is_transient_failure` already judged
            # every member's failure to be infrastructure or protocol, so the
            # message's own wording is not what decides this.
            declared=BlockKind.HARNESS,
        )
        if settlement.repair_armed:
            session.refresh(ticket)
            return True, message
        callbacks.block_ticket(
            orch_run,
            ticket,
            origin=BlockOrigin.CONTROL_PLANE,
            repair=RepairPolicy.withheld(settlement.reason or "settled by the parallel stage"),
            stage_key=stage_key,
            message=f"{block_message} Paused — resume to retry once it clears.",
            settlement=settlement,
        )
        session.refresh(ticket)
        return False, message

    template_route = StateMachine.resolve_transition_target(transitions, stage_key, _REJECT_OUTCOME)
    to_key = agent_to_key or (template_route[0] if template_route else "")
    transition_agent = template_route[1] if template_route else ""

    if instance and stages:
        # Record the reviewers' full feedback for the stage this rework will
        # re-run, so the re-run agent sees every round in full rather than the
        # short pointer ticket.blocking_issues keeps for the UI.
        target_stage = to_key or previous_stage_key(stages, stage_key) or ""
        stop = record_reroute_exhausts_budget(
            session,
            ticket,
            target_stage=target_stage,
            from_stage=stage_key,
            context=agent_context or message,
        )
        if stop is not ReworkStopReason.NONE:
            split = split_instead_of_pausing(
                session, ticket, instance, stages, stage_key=stage_key, unmet=_unmet_named(results)
            )
            if split.split:
                session.refresh(ticket)
                return True, ""
            stop_message = stop_reason_text(
                session, ticket, stop, target_stage=target_stage, from_stage=stage_key
            )
            callbacks.pause_for_rework_decision(
                orch_run,
                ticket,
                stage_key=stage_key,
                target_stage=target_stage,
                message=f"{stop_message} {split.refusal}".strip(),
            )
            session.refresh(ticket)
            return False, message

        try:
            apply_stage_route(
                ticket,
                instance,
                stages,
                transitions,
                from_key=stage_key,
                outcome=_REJECT_OUTCOME,
                next_stage_key=to_key,
                # The builder, the agent the lenses agree on, or the owner of the
                # files they cite; then `transition_agent`, with no `or
                # ticket.next_agent` fallback. This argument is a pin WRITE, not a read: an empty
                # hint makes `apply_stage_route` derive the agent from the
                # TARGET stage (workflow_routing.py:323-327), which is the right
                # answer. Feeding it the ticket's existing pin re-pinned a value
                # dispatch may already have cleared, and on this path — a
                # parallel stage with N reviewers — it could pin a single
                # reviewer as the rework target, which is exactly what the
                # derivation above exists to prevent.
                next_agent=rework_owner(
                    session,
                    ticket,
                    next((stage for stage in stages if stage.key == target_stage), None),
                    agent_context,
                    named=_agent_the_lenses_name(rejecting, target_stage),
                )
                or transition_agent,
                blocking_issues=(agent_context or message)[:2000],
            )
            session.add(ticket)
            session.add(instance)
            session.commit()
            session.refresh(ticket)
            return True, message
        except ValueError:
            pass  # first-in-order stage, nowhere to fall back to — BLOCKED below

    orch.finalize_stage(
        ticket,
        stage_key,
        status=StageStatus.BLOCKED,
        blocking_message=message[:2000],
    )
    # Nowhere upstream to send the rework, so the stage itself is what has to
    # be re-run — which is exactly what a repair turn does (802).
    settlement = settle_block(
        session,
        ticket,
        orch_run,
        instance=instance,
        stages=stages,
        transitions=transitions,
        stage_key=stage_key,
        message=message[:2000],
    )
    session.refresh(ticket)
    return settlement.repair_armed, message


def _utc(moment: datetime | None) -> datetime | None:
    """A stored (naive UTC) timestamp as an aware one, for the reset parser."""
    if moment is None or moment.tzinfo is not None:
        return moment
    return moment.replace(tzinfo=timezone.utc)


def _genuinely_rejecting(results: list[ParallelMemberResult]) -> bool:
    """Whether a lane rejected the work on its merits, which outranks any pause."""
    return any(
        result.failure
        and not result.transient
        and result.report is not None
        and result.report.status in _REJECTING_REPORT_STATUSES
        for result in results
    )


def _park_on_usage_limit(
    session: Session,
    ticket: Ticket,
    orch_run: OrchestrationRun,
    stage_key: str,
    limited: list[ParallelMemberResult],
    message: str,
) -> tuple[bool, str]:
    """Park the stage until the latest lane's limit lifts, or hold it for a person.

    The single-stage path does this in `run_provider_recovery._block_for_usage_limit`;
    a lane killed by the same limit used to take the generic transient route,
    which offers a repair turn (spent against the same exhausted quota) and
    then waits for someone to notice the window had passed. With a reset known,
    the `USAGE_LIMIT_WAIT` marker lets the reconcile pass resume the stage then
    (`parked_stage_resume`). With none, there is nothing to wait for, and the
    block stays with a person, carrying the provider's own message.
    """
    limits = [(result, result.usage_limit) for result in limited if result.usage_limit]
    resets = [
        (result, limit, limit.reset_at)
        for result, limit in limits
        if limit.reset_at is not None and limit.clears_on_reset
    ]
    latest = max(resets, key=lambda item: item[2], default=None)
    limit = latest[1] if latest is not None else limits[0][1]
    instance, stages = OrchestrationService(session)._resolve_stages(ticket)
    set_stage_status(ticket, instance, stages, stage_key, StageStatus.BLOCKED)
    if latest is not None:
        lane, _, reset_at = latest
        record_usage_limit_wait(
            session, ticket.id, stage_key, run_id=lane.run_id, reset_at=reset_at
        )
        reason = resume_note(stage_key, limit)
    else:
        reason = (
            "the provider named no reset time, so there is nothing to wait for; a person "
            "decides when to re-run it"
        )
    OrchestrationCallbackService(session).block_ticket(
        orch_run,
        ticket,
        origin=BlockOrigin.CONTROL_PLANE,
        repair=RepairPolicy.withheld(reason),
        stage_key=stage_key,
        message=(
            f"{usage_limit_blocking_issue(limit, resumes=latest is not None)} Lanes: {message}"
        ),
        declared=BlockKind.HARNESS,
    )
    session.refresh(ticket)
    return False, message
