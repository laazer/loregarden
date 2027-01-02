"""Holding a pass whose run broke a check the operator put on a rule.

Judged when the run ends, by the checks it was given when it started. The run's
work is kept: it is committed first, then the stage runs again with the same
agent, which is told what to put right, or waits for a person.

A commands check has done its work by now: `rule_command_guard` refused the
command. Only one that asks the operator holds the pass here.

A check that cannot be read, or a run that left no record to judge it by, waits
for a person too. It never counts as kept.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from loregarden.models.domain import (
    AgentRun,
    ReworkStopReason,
    RunStatus,
    StageReportStatus,
    StageStatus,
    Ticket,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.models.domain.agent_rules_tables import (
    AgentRunRuleChecks,
    RuleBreakAction,
    RuleCheckKind,
)
from loregarden.services.agent_rules.check_match import broken_by
from loregarden.services.agent_rules.check_spec import CheckSpec, forbidden
from loregarden.services.agent_rules.checks import GivenCheck, given_checks
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.provider_fallback import clear_tried
from loregarden.services.requeue import superseded_by_requeue
from loregarden.services.rework_feedback import (
    MAX_REWORK_REROUTES,
    MAX_TICKET_REROUTES,
    record_reroute_exhausts_budget,
    record_rework_feedback,
)
from loregarden.services.runs.run_scope_settlement import pause_for_person
from loregarden.services.runs.run_stage_block import run_blocking_issue
from loregarden.services.runs.run_worktree_commit import commit_succeeded_run_worktree
from loregarden.services.stages.stage_report import StageReport
from loregarden.services.stages.stage_transient_retry import clear_transient_retries
from loregarden.services.stale_stage_cards import close_stale_stage_cards
from loregarden.services.workflow_routing import apply_stage_route
from loregarden.services.workflow_state import parse_stage_map
from sqlmodel import Session, col, select

if TYPE_CHECKING:
    from loregarden.services.orchestration import OrchestrationService

logger = logging.getLogger(__name__)

_SHOWN = 20
_PASSED = frozenset({StageStatus.DONE, StageStatus.AWAITING})


@dataclass(frozen=True)
class RuleBreak:
    rule: str
    #: What the agent, or the person asked, is told: what broke it and how to put it right.
    detail: str
    asks: bool
    #: False when the check itself failed, so the run is not known to have broken it.
    judged: bool = True

    def said_of(self, run: AgentRun) -> str:
        """The rule first: a stage card shows only the opening of this."""
        fault = "broke this rule" if self.judged else "could not be checked against this rule"
        return f"{run.agent_id} {fault}: {self.rule}\n{self.detail}"


@dataclass(frozen=True)
class RuleHold:
    """Why a stage's pass does not stand, and who settles it."""

    message: str
    for_person: bool = False


def _listed(items: list[str]) -> str:
    shown = [f"- `{item.splitlines()[0][:300]}`" for item in items[:_SHOWN]]
    return "\n".join(
        [*shown, *([f"- and {len(items) - _SHOWN} more"] if len(items) > _SHOWN else [])]
    )


def _file_as_at(root: Path, revision: str, path: str) -> str:
    """The blob ``path`` was at ``revision``; "" when there was none."""
    done = run_git(
        ["rev-parse", "--verify", "--quiet", f"{revision}:{path}"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip()


def _file_now(root: Path, path: str) -> str:
    if not (root / path).is_file():
        return ""
    done = run_git(
        ["hash-object", "--", path], cwd=root, capture_output=True, text=True, check=False
    )
    return done.stdout.strip() or "unreadable"


def _changed_paths(run: AgentRun) -> list[str]:
    try:
        return list(json.loads(run.changed_paths_json or "[]"))
    except json.JSONDecodeError:
        logger.warning("run %s has unreadable changed_paths_json", run.run_code, exc_info=True)
        return []


def _earlier_runs(session: Session, run: AgentRun) -> list[AgentRun]:
    """This stage's runs before ``run`` whose starting commit is known, oldest first."""
    return list(
        session.exec(
            select(AgentRun)
            .where(AgentRun.ticket_id == run.ticket_id)
            .where(AgentRun.stage_key == run.stage_key)
            .where(AgentRun.id != run.id)
            .where(col(AgentRun.created_at) < run.created_at)
            .where(AgentRun.start_head_sha != "")
            .order_by(col(AgentRun.created_at))
        ).all()
    )


def _unsettled_before(session: Session, run: AgentRun, check: GivenCheck) -> list[AgentRun]:
    """This lane's runs before ``run`` under the same check, none of whose passes stood."""
    found: list[AgentRun] = []
    for before in reversed(_earlier_runs(session, run)):
        if (before.agent_id, before.skill_name) != (run.agent_id, run.skill_name):
            continue
        row = session.get(AgentRunRuleChecks, before.id)
        if row is None or row.stood:
            break
        if any(given.rule_id == check.rule_id for given in given_checks(session, before)):
            found.append(before)
    return found[::-1]


def _first_changed_at(
    session: Session, run: AgentRun, check: GivenCheck, spec: CheckSpec
) -> dict[str, str]:
    """Forbidden files earlier runs of the stage changed: each with the commit before that.

    Without it a run sent back to undo a change passes by doing nothing: it
    changed no file, and the forbidden one is already committed.
    """
    found: dict[str, str] = {}
    for before in _unsettled_before(session, run, check):
        for path in broken_by(spec, before, settling=True) or []:
            found.setdefault(path, before.start_head_sha)
    return found


def _note_restored(
    session: Session, run: AgentRun, spec: CheckSpec, first_changed: dict[str, str]
) -> None:
    """Record the forbidden files this run put back as an earlier run of the stage found them.

    Undoing a change is a change: without this, a run told to put a file back
    breaks the same check by doing so, until the rework cap stops it.
    """
    paths = forbidden(spec, _changed_paths(run))
    row = session.get(AgentRunRuleChecks, run.id)
    if not paths or row is None:
        return
    earlier = _earlier_runs(session, run)
    root = Path(run.start_repo_path)
    if not earlier or not root.is_dir():
        return
    restored = set()
    for path in paths:
        found_at = (
            [first_changed[path]]
            if path in first_changed
            else [run.start_head_sha for run in earlier if path in _changed_paths(run)]
        )
        now = _file_now(root, path)
        if any(_file_as_at(root, commit, path) == now for commit in found_at):
            restored.add(path)
    if restored:
        known = set(json.loads(row.restored_paths_json))
        row.restored_paths_json = json.dumps(sorted(known | restored))
        session.add(row)
        session.flush()


def _files_broken(
    session: Session, run: AgentRun, spec: CheckSpec, first_changed: dict[str, str]
) -> list[str] | None:
    """The forbidden files changed by this run, or by an earlier one and still not put back."""
    _note_restored(session, run, spec, first_changed)
    broken = broken_by(spec, run, settling=True)
    root = Path(run.start_repo_path)
    if broken is None or not first_changed:
        return broken
    left = [
        path
        for path, commit in first_changed.items()
        if path not in broken and _file_as_at(root, commit, path) != _file_now(root, path)
    ]
    return sorted({*broken, *left})


def _told(run: AgentRun, spec: CheckSpec, broken: list[str], first_changed: dict[str, str]) -> str:
    if spec.kind is RuleCheckKind.FILES:
        # Oldest first, and as good for a file only a later run changed.
        commit = next((first_changed[p] for p in first_changed if p in broken), run.start_head_sha)
        since = f" (`git checkout {commit} -- <file>`)" if commit else ""
        return (
            f"These files are changed, and the rule keeps this stage from changing them:\n"
            f"{_listed(broken)}\n"
            f"Put them back as they were before{since}, delete the ones it created, "
            "and finish the work another way."
        )
    if spec.kind is RuleCheckKind.REQUIRED_TOOL:
        return (
            f"This run ended without a successful call to:\n{_listed(broken)}\n"
            "Make the call, with what this stage's work calls for, before you report."
        )
    return f"This run issued commands the rule refuses:\n{_listed(broken)}"


def _break_of(session: Session, run: AgentRun, check: GivenCheck) -> RuleBreak | None:
    """How ``run`` breaks one of its checks, or None when nothing here holds its pass."""
    spec = check.spec
    if spec is None:
        return RuleBreak(
            check.rule, f"The check could not be read: {check.problem}", True, judged=False
        )
    if spec.on_break in (RuleBreakAction.RECORD, RuleBreakAction.REFUSE):
        return None
    first_changed: dict[str, str] = {}
    try:
        if spec.kind is RuleCheckKind.FILES:
            first_changed = _first_changed_at(session, run, check, spec)
            broken = _files_broken(session, run, spec, first_changed)
        else:
            broken = broken_by(spec, run, settling=True)
    except Exception as exc:
        # Not a pass: a check that crashed has said nothing about the run.
        logger.exception("check %r crashed on run %s", check.rule, run.run_code)
        return RuleBreak(
            check.rule, f"The check crashed: {type(exc).__name__}: {exc}", True, judged=False
        )
    if broken is None:
        return RuleBreak(check.rule, "The run left no record to judge this by.", True, judged=False)
    if not broken:
        return None
    return RuleBreak(
        check.rule,
        _told(run, spec, broken, first_changed),
        asks=spec.on_break is RuleBreakAction.ASK,
    )


def _breaks(session: Session, runs: list[AgentRun]) -> list[tuple[AgentRun, RuleBreak]]:
    found: list[tuple[AgentRun, RuleBreak]] = []
    for run in runs:
        for check in given_checks(session, run):
            broken = _break_of(session, run, check)
            if broken is not None:
                found.append((run, broken))
    return found


def rule_hold(
    session: Session, ticket: Ticket, stage_key: str, runs: list[AgentRun]
) -> RuleHold | None:
    """Whether the checks these passing runs were given hold the stage, or None.

    The caller has committed their work. Sending it back spends a round of the
    stage's rework budget; a stage that has none left waits for a person.
    """
    found = _breaks(session, runs)
    if not found:
        _let_stand(session, runs)
        return None
    said = "\n\n".join(broken.said_of(run) for run, broken in found)
    message = f"{said}\n\nThe rest of the work is committed; keep it."
    # Not "passed" to anything that asks later, whichever way this is settled.
    for run in {run.id: run for run, _ in found}.values():
        row = session.get(AgentRunRuleChecks, run.id)
        if row is not None:
            row.sent_back = True
            session.add(row)
    if any(broken.asks for _, broken in found):
        return RuleHold(message, for_person=True)
    stop = record_reroute_exhausts_budget(
        session,
        ticket,
        target_stage=stage_key,
        from_stage=stage_key,
        context=message,
        run_id=found[0][0].id,
    )
    if stop is ReworkStopReason.NONE:
        return RuleHold(message)
    if stop is ReworkStopReason.STUCK:
        why = "The agent broke the same rule twice without changing anything."
    elif stop is ReworkStopReason.TICKET_BUDGET:
        why = f"{ticket.external_id} has been sent back more than {MAX_TICKET_REROUTES} times."
    else:
        why = f"'{stage_key}' was sent back {MAX_REWORK_REROUTES} times. The check may be wrong."
    return RuleHold(f"{why}\n\n{message}", for_person=True)


def _let_stand(session: Session, runs: list[AgentRun]) -> None:
    for run in runs:
        row = session.get(AgentRunRuleChecks, run.id)
        if row is not None:
            row.sent_back, row.stood = False, True
            session.add(row)


def accept_held_work(session: Session, ticket: Ticket, stage_key: str) -> None:
    """A person accepted a stage a check may have held: what broke it is not raised again."""
    held = session.exec(
        select(AgentRun)
        .join(AgentRunRuleChecks, col(AgentRunRuleChecks.run_id) == AgentRun.id)
        .where(AgentRun.ticket_id == ticket.id)
        .where(AgentRun.stage_key == stage_key)
        .where(col(AgentRunRuleChecks.sent_back).is_(True))
    ).all()
    _let_stand(session, list(held))


def pass_was_sent_back(session: Session | None, run: AgentRun) -> bool:
    """Whether a check held this run's pass, so it does not answer for its stage."""
    row = session.get(AgentRunRuleChecks, run.id) if session is not None else None
    return row is not None and row.sent_back


def stage_sent_back(
    session: Session, ticket: Ticket, stage_key: str, status: StageStatus | None
) -> bool:
    """Whether the stage is pending because a check sent its latest run's work back."""
    if status is not StageStatus.PENDING:
        return False
    latest = session.exec(
        select(AgentRun)
        .where(AgentRun.ticket_id == ticket.id)
        .where(AgentRun.stage_key == stage_key)
        .order_by(col(AgentRun.created_at).desc())
    ).first()
    if latest is None or latest.status is RunStatus.CANCELLED:
        return False  # a person stopped it; nothing sent it back
    # A parallel stage's lanes start together, and any one of them may be the break.
    lanes = session.exec(
        select(AgentRun)
        .where(AgentRun.ticket_id == ticket.id)
        .where(AgentRun.stage_key == stage_key)
        .where(AgentRun.orchestration_run_id == latest.orchestration_run_id)
    ).all()
    newest = {
        (run.agent_id, run.skill_name): run for run in sorted(lanes, key=lambda r: r.created_at)
    }
    return any(pass_was_sent_back(session, run) for run in newest.values())


def rule_checks_held(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report: StageReport | None,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
) -> StageReport | None:
    """Hold one run's pass on the checks it was given. None means the pass stands."""
    if report is None or report.status != StageReportStatus.PASS:
        return None
    hold = _hold_pass(orch, ticket, run, instance, stages)
    if hold is None:
        return None
    return replace(
        report,
        status=StageReportStatus.NEEDS_REWORK.value,
        reroute_to_stage=run.stage_key,
        reroute_to_agent=run.agent_id,
        reroute_context=hold.message,
    )


def tool_pass_held(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    status: RunStatus,
) -> bool:
    """`rule_checks_held` for a run that finished its own stage with `complete_stage`.

    That call is made while the run is going, before what it changed and called is
    recorded, so its checks can only be judged here, and the stage opened again.
    """
    if status is not RunStatus.SUCCEEDED:
        return False
    if parse_stage_map(instance, stages).get(run.stage_key) not in _PASSED:
        return False
    if superseded_by_requeue(orch.session, ticket, run):
        return False
    if _hold_pass(orch, ticket, run, instance, stages) is None:
        return False
    orch.session.add_all([ticket, instance])
    orch.session.commit()
    close_stale_stage_cards(
        orch.session, ticket, run.stage_key, why="Closed when a rule check held the stage"
    )
    return True


def _hold_pass(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
) -> RuleHold | None:
    """Send the stage back, or stop it for a person, when ``run`` broke a check."""
    if not given_checks(orch.session, run):
        return None
    # As in `scope_crossing_held`: no write lock across the commit hooks, and a
    # commit that fails is `_advance_clean_exit`'s to report.
    orch.session.commit()
    if commit_succeeded_run_worktree(orch.session, ticket, run).error:
        return None
    hold = rule_hold(orch.session, ticket, run.stage_key, [run])
    if hold is None:
        return None
    clear_transient_retries(orch.session, ticket.id, run.stage_key)
    clear_tried(orch.session, ticket.id, run.stage_key)
    if hold.for_person:
        pause_for_person(orch, ticket, run, instance, stages, hold.message)
        return hold
    apply_stage_route(
        ticket,
        instance,
        stages,
        orch._resolve_transitions(ticket),
        from_key=run.stage_key,
        outcome="reject",
        next_stage_key=run.stage_key,
        next_agent=run.agent_id,
        blocking_issues=run_blocking_issue(orch.session, ticket, run, hold.message),
    )
    return hold


def tell_owner_of_breaks(session: Session, ticket: Ticket, run: AgentRun) -> None:
    """A folder limit is handing this run's stage on: give its breaks to the next agent.

    The stage is already going back, so nothing more is charged or asked.
    """
    for _, broken in _breaks(session, [run]):
        record_rework_feedback(
            session,
            ticket,
            target_stage=run.stage_key,
            from_stage=run.stage_key,
            context=broken.said_of(run),
            run_id=run.id,
            handoff_to=run.agent_id,
        )
