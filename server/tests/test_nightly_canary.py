"""A seeded canary ticket runs each active workspace's workflow nightly, and never lands.

lg-tickets-reach-2987. The agent dispatch is a fake throughout (`dispatch=`):
nothing here queues a lane, starts an orchestration or spawns an agent. Each
workspace is a throwaway git repository under ``tmp_path``.

- AC1: one canary per active workspace per night, in its own worktree, through
  the lanes (which hold the capacity leases), and refused by every writer on
  the land / publish / pull-request / merge-queue path.
- AC2: a failure names its stage and cause in a doctor finding and an inbox
  card; a pass leaves no ticket, checkout or branch behind.
- AC3: runs, tokens and wall time are recorded per night; a profile turns it off.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from loregarden.agents.executors.prompt_reports import report_prompt_truncations
from loregarden.agents.prompt_blocks import PromptTruncation
from loregarden.config import settings
from loregarden.models.domain import (
    AgentRun,
    AgentSlot,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Artifact,
    BaxterChatScope,
    BaxterChatSession,
    CanaryFailurePoint,
    CanaryStatus,
    ChatThreadMode,
    DoctorCheck,
    DoctorStatus,
    MergeQueueAdmission,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
    WorkspaceCanaryRun,
    Worktree,
    utcnow,
)
from loregarden.services import (
    canary_findings,
    canary_guard,
    canary_purge,
    landing,
    merge_queue,
    nightly_canary,
    workspace_readiness,
)
from loregarden.services.canary_marker import CANARY_FILE
from loregarden.services.canary_purge import PurgeOutcome
from loregarden.services.canary_settings import store_canaries_enabled
from loregarden.services.git.git_ignore_rules import ignoring_rule
from loregarden.services.github_pr_service import create_ticket_pull_request
from loregarden.services.invariant_registry import LANDED_WORK_IS_COMMITTED
from loregarden.services.land_ticket import land_ticket
from loregarden.services.landing_carried_work import done_tickets_that_landed_nothing
from loregarden.services.landing_uncommitted import uncommitted_at_landing
from loregarden.services.merge_queue import Candidate
from loregarden.services.operations import OperationId
from loregarden.services.operations.call import run_operation
from loregarden.services.operations.spec import Caller, Transport
from loregarden.services.orchestration_profile import OrchestrationProfile, load_profile_from_path
from loregarden.services.publish_tree import publish_tree
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.services.tickets.ticket_rows import purge_ticket_rows
from loregarden.services.worktree_service import WorktreeService
from loregarden.testing.factories import operator_judgment_gate_payload
from sqlmodel import Session, select

SERVER = Path(__file__).resolve().parents[1]

STAGES = [
    WorkflowStageDef(key="implement", name="Implement", order=1, agent_id="backend_implementer"),
    WorkflowStageDef(key="done", name="Done", order=2, terminal=True),
]

#: 07:30 UTC on 2026-12-05: half an hour into the default window.
IN_WINDOW = datetime(2026, 12, 5, 7, 30, tzinfo=timezone.utc)
NIGHT = "2026-12-05"


@pytest.fixture(name="profile")
def profile_fixture():
    """One profile for every reader, with no gate commands to resolve."""
    profile = OrchestrationProfile(slug="canary-test")
    with (
        patch.object(nightly_canary, "resolve_orchestration_profile", return_value=profile),
        patch.object(workspace_readiness, "resolve_orchestration_profile", return_value=profile),
        patch.object(canary_findings, "resolve_orchestration_profile", return_value=profile),
    ):
        yield profile


@pytest.fixture(name="canary_on")
def canary_on_fixture(monkeypatch):
    monkeypatch.setattr(settings, "nightly_canary_enabled", True)
    monkeypatch.setattr(settings, "sandbox", False)


def _workspace(session: Session, repo_path: str) -> Workspace:
    template = WorkflowTemplate(
        slug=f"canary-{uuid4()}",
        name="Canary",
        stages_json=json.dumps([stage.model_dump(mode="json") for stage in STAGES]),
        transitions_json="[]",
    )
    session.add(template)
    session.commit()
    workspace = Workspace(
        slug=f"canary-{uuid4().hex[:8]}",
        name="Canary",
        repo_path=repo_path,
        workflow_template_id=template.id,
    )
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session, git_repo: Path) -> Workspace:
    return _workspace(db_session, str(git_repo))


class _Dispatch:
    """Records what would have been queued. Never queues anything."""

    def __init__(self, error: str = "") -> None:
        self.queued: list[str] = []
        self.error = error

    def __call__(self, _session: Session, ticket: Ticket) -> None:
        if self.error:
            raise ValueError(self.error)
        self.queued.append(ticket.id)


def _start(session: Session, workspace: Workspace, dispatch=None) -> WorkspaceCanaryRun:
    run = nightly_canary.start_canary(session, workspace, NIGHT, dispatch=dispatch or _Dispatch())
    assert run is not None
    return run


def _cards(session: Session, workspace: Workspace, status=ApprovalStatus.PENDING) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(
                Approval.workspace_id == workspace.id,
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.status == status,
                Approval.tool_name == canary_findings.CANARY_CARD_TOOL,
            )
        ).all()
    )


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


# ---- AC1: one canary per active workspace per night ---------------------------


def test_a_canary_is_a_marked_milestone_and_feature_queued_once(
    db_session: Session, workspace: Workspace, profile
):
    dispatch = _Dispatch()
    run = _start(db_session, workspace, dispatch)

    assert run.status is CanaryStatus.RUNNING
    root = db_session.get(Ticket, run.canary_root_ticket_id)
    feature = db_session.get(Ticket, run.canary_ticket_id)
    assert root is not None and feature is not None
    assert root.work_item_type is WorkItemType.MILESTONE and root.parent_ticket_id is None
    assert feature.parent_ticket_id == root.id
    assert feature.work_item_type is WorkItemType.FEATURE
    assert run.canary_ticket_external_id == feature.external_id
    assert dispatch.queued == [feature.id], "only the feature runs the workflow"

    again = nightly_canary.start_canary(db_session, workspace, NIGHT, dispatch=dispatch)
    assert again is None and dispatch.queued == [feature.id], "one canary per night"


def test_a_running_canary_is_not_stacked_under_the_next_night(
    db_session: Session, workspace: Workspace, profile
):
    _start(db_session, workspace)
    dispatch = _Dispatch()
    assert (
        nightly_canary.start_canary(db_session, workspace, "2026-12-06", dispatch=dispatch) is None
    )
    assert dispatch.queued == []


def test_every_active_workspace_gets_one_and_archived_or_unpointed_ones_none(
    db_session: Session, git_repo: Path, profile, canary_on
):
    active = _workspace(db_session, str(git_repo))
    archived = _workspace(db_session, str(git_repo))
    archived.archived_at = utcnow()
    unpointed = _workspace(db_session, "")
    db_session.add_all([archived, unpointed])
    db_session.commit()

    slugs = {w.slug for w in nightly_canary.active_workspaces(db_session)}
    assert active.slug in slugs
    assert archived.slug not in slugs and unpointed.slug not in slugs

    with patch.object(nightly_canary, "start_canary", return_value=None) as start:
        nightly_canary.start_due_canaries(db_session, IN_WINDOW, dispatch=_Dispatch())
    started = {call.args[1].slug for call in start.call_args_list}
    assert started == slugs
    assert {call.args[2] for call in start.call_args_list} == {NIGHT}


@pytest.mark.parametrize(
    ("now", "night"),
    [
        (datetime(2026, 12, 5, 7, 0, tzinfo=timezone.utc), NIGHT),
        (datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc), NIGHT),
        (datetime(2026, 12, 6, 6, 59, tzinfo=timezone.utc), NIGHT),
        (datetime(2026, 12, 5, 6, 59, tzinfo=timezone.utc), "2026-12-04"),
        (datetime(2026, 12, 6, 7, 0), "2026-12-06"),
    ],
)
def test_a_night_stays_due_from_its_hour_until_the_next_one_starts(now, night, monkeypatch):
    monkeypatch.setattr(settings, "nightly_canary_utc_hour", 7)
    assert nightly_canary.due_night(now) == night


def test_a_night_starting_late_in_the_day_names_the_date_it_started(monkeypatch):
    monkeypatch.setattr(settings, "nightly_canary_utc_hour", 23)
    assert nightly_canary.due_night(datetime(2026, 12, 6, 1, 0, tzinfo=timezone.utc)) == NIGHT


def test_a_server_back_after_the_hour_starts_that_nights_canary_late(
    db_session: Session, workspace: Workspace, profile, canary_on, monkeypatch
):
    """The machine slept through 07:00 and woke at 15:00: the night still runs."""
    monkeypatch.setattr(settings, "nightly_canary_utc_hour", 7)
    dispatch = _Dispatch()
    late = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    with patch.object(nightly_canary, "active_workspaces", return_value=[workspace]):
        (run,) = nightly_canary.start_due_canaries(db_session, late, dispatch=dispatch)
    assert run.night == NIGHT and run.status is CanaryStatus.RUNNING
    assert len(dispatch.queued) == 1


def test_nights_the_server_slept_through_are_recorded_and_reported_as_missed(
    db_session: Session, workspace: Workspace, profile
):
    first = _start(db_session, workspace)
    nightly_canary.fail(db_session, first, CanaryFailurePoint.DISPATCH, "queue is paused")
    assert _doctor(db_session, workspace).status is DoctorStatus.FAIL

    later = nightly_canary.start_canary(db_session, workspace, "2026-12-08", dispatch=_Dispatch())
    assert later is not None and later.status is CanaryStatus.RUNNING

    rows = {
        run.night: run
        for run in db_session.exec(
            select(WorkspaceCanaryRun).where(WorkspaceCanaryRun.workspace_id == workspace.id)
        ).all()
    }
    assert sorted(rows) == [NIGHT, "2026-12-06", "2026-12-07", "2026-12-08"]
    for night in ("2026-12-06", "2026-12-07"):
        assert rows[night].status is CanaryStatus.MISSED
        assert rows[night].canary_ticket_id == "" and rows[night].runs == 0

    finding = _doctor(db_session, workspace)
    assert finding.status is DoctorStatus.WARN, "the last finished night is the missed one"
    assert "2026-12-07" in finding.finding and "never started" in finding.finding

    again = nightly_canary.start_canary(db_session, workspace, "2026-12-08", dispatch=_Dispatch())
    assert again is None
    count = len(
        db_session.exec(
            select(WorkspaceCanaryRun).where(WorkspaceCanaryRun.workspace_id == workspace.id)
        ).all()
    )
    assert count == 4, "a later pass writes no second record of the same missed nights"


def test_a_workspace_with_no_canary_yet_owes_no_missed_nights(
    db_session: Session, workspace: Workspace, profile
):
    _start(db_session, workspace)
    rows = db_session.exec(
        select(WorkspaceCanaryRun).where(WorkspaceCanaryRun.workspace_id == workspace.id)
    ).all()
    assert [run.night for run in rows] == [NIGHT]


@pytest.mark.parametrize("switch", ["global", "stored_off", "sandbox", "sandbox_over_stored_on"])
def test_the_global_switch_and_a_sandbox_start_nothing(
    db_session: Session, workspace: Workspace, profile, canary_on, monkeypatch, switch
):
    """The environment, the operator's stored switch, and a sandbox each stop every canary.

    A stored False wins over an environment that says on; a sandbox wins over a stored True.
    """
    if switch == "global":
        monkeypatch.setattr(settings, "nightly_canary_enabled", False)
    elif switch == "stored_off":
        store_canaries_enabled(db_session, False)
    else:
        monkeypatch.setattr(settings, "sandbox", True)
        if switch == "sandbox_over_stored_on":
            store_canaries_enabled(db_session, True)
    dispatch = _Dispatch()
    assert nightly_canary.start_due_canaries(db_session, IN_WINDOW, dispatch=dispatch) == []
    assert dispatch.queued == []


def test_a_stored_switch_on_starts_canaries_the_environment_turned_off(
    db_session: Session, workspace: Workspace, profile, canary_on, monkeypatch
):
    monkeypatch.setattr(settings, "nightly_canary_enabled", False)
    store_canaries_enabled(db_session, True)
    dispatch = _Dispatch()
    started = nightly_canary.start_due_canaries(db_session, IN_WINDOW, dispatch=dispatch)
    assert workspace.id in [run.workspace_id for run in started]


def test_the_default_dispatch_queues_the_whole_workflow_unattended_through_a_lane(
    db_session: Session,
):
    """The lane's orchestration takes the standing capacity lease; this is that path."""
    ticket = MagicMock(id="t-1")
    lanes = MagicMock()
    with (
        patch.object(nightly_canary, "QueueLaneService", return_value=lanes),
        patch.object(nightly_canary, "least_busy_lane", return_value=2),
    ):
        nightly_canary.queue_canary(db_session, ticket)
    lanes.add_to_lane.assert_called_once_with(
        ticket_id="t-1", slot_number=2, auto_approve=True, lane_chosen=False
    )


def test_the_reconciliation_pass_settles_first_and_starts_later_and_not_at_boot():
    names = [step.name for step in PERIODIC_STEPS]
    assert names[0] == "settle_nightly_canaries", "before the done-ticket invariants read it"
    assert names.index("settle_nightly_canaries") < names.index("start_nightly_canaries")
    by_name = {step.name: step for step in PERIODIC_STEPS}
    assert by_name["settle_nightly_canaries"].run is nightly_canary.settle_canaries
    assert by_name["start_nightly_canaries"].run is nightly_canary.start_due_canaries
    assert not by_name["settle_nightly_canaries"].at_startup
    assert not by_name["start_nightly_canaries"].at_startup


def test_a_profile_without_worktrees_is_refused_at_setup(
    db_session: Session, workspace: Workspace, profile
):
    profile.git.worktree = False
    dispatch = _Dispatch()
    run = _start(db_session, workspace, dispatch)
    assert run.status is CanaryStatus.FAILED and run.failed_at is CanaryFailurePoint.SETUP
    assert "git.worktree: false" in run.cause
    assert dispatch.queued == [] and not run.canary_ticket_id


def test_a_marker_git_ignores_is_refused_at_setup_naming_its_rule(
    db_session: Session, workspace: Workspace, git_repo: Path, profile
):
    """blobert, 2026-12-16: its exclude ignored the marker, and the run failed at
    `verify` as work not produced, 13 minutes and seven runs in."""
    (git_repo / ".gitignore").write_text("*.txt\n", encoding="utf-8")
    dispatch = _Dispatch()
    run = _start(db_session, workspace, dispatch)

    assert run.status is CanaryStatus.FAILED and run.failed_at is CanaryFailurePoint.SETUP
    assert f"`{CANARY_FILE}` is ignored by .gitignore:1:*.txt" in run.cause
    assert f"!{CANARY_FILE}" in run.cause, "it says how to re-include it"
    assert dispatch.queued == [] and not run.canary_ticket_id


def test_a_marker_re_included_after_its_rule_is_queued(
    db_session: Session, workspace: Workspace, git_repo: Path, profile
):
    (git_repo / ".gitignore").write_text(f"*.txt\n!{CANARY_FILE}\n", encoding="utf-8")
    dispatch = _Dispatch()
    run = _start(db_session, workspace, dispatch)

    assert run.status is CanaryStatus.RUNNING, run.cause
    assert dispatch.queued == [run.canary_ticket_id]


def test_the_marker_is_outside_the_directory_loregarden_keeps_local(git_repo: Path):
    """The old marker, `.loregarden/canary.txt`, sat under loregarden's own
    `.loregarden/*` rule; its canary passed only when the agent force-added it."""
    (git_repo / ".gitignore").write_text(
        ".loregarden/*\n!.loregarden/review.yaml\n!.loregarden/instances.yaml\n",
        encoding="utf-8",
    )
    assert ignoring_rule(git_repo, ".loregarden/canary.txt") is not None, "the control"
    assert ignoring_rule(git_repo, CANARY_FILE) is None


def test_the_doctor_warns_before_the_night_a_marker_would_be_refused(
    db_session: Session, workspace: Workspace, git_repo: Path, profile
):
    assert _doctor(db_session, workspace).status is DoctorStatus.PASS, "the control"
    (git_repo / ".gitignore").write_text(f"{CANARY_FILE}\n", encoding="utf-8")

    finding = _doctor(db_session, workspace)

    assert finding.status is DoctorStatus.WARN
    assert "will stop at setup" in finding.finding and ".gitignore:1:" in finding.finding


# ---- AC1: no writer lands, publishes, or opens a PR for a canary ------------


@pytest.fixture(name="canary")
def canary_fixture(db_session: Session, workspace: Workspace, profile) -> Ticket:
    run = _start(db_session, workspace)
    feature = db_session.get(Ticket, run.canary_ticket_id)
    assert feature is not None
    return feature


def test_finishing_a_canary_lands_nothing(db_session: Session, canary: Ticket):
    with (
        patch.object(landing, "land_ticket") as land,
        patch.object(landing, "publish_and_settle") as publish,
    ):
        assert landing.land_before_done(db_session, canary, MagicMock(), STAGES, stage_key="done")
    land.assert_not_called()
    publish.assert_not_called()


def test_land_ticket_refuses_a_canary(db_session: Session, canary: Ticket, workspace: Workspace):
    result = land_ticket(db_session, canary, workspace)
    assert not result.ok
    assert "nightly canary" in result.detail


@pytest.mark.parametrize("which", ["root", "feature"])
def test_publish_tree_refuses_a_canary(
    db_session: Session, canary: Ticket, workspace: Workspace, which
):
    ticket = db_session.get(Ticket, canary.parent_ticket_id) if which == "root" else canary
    outcome = publish_tree(db_session, ticket, workspace)
    assert not outcome.ok and "nightly canary" in outcome.detail


def test_the_merge_queue_refuses_a_canary(
    db_session: Session, canary: Ticket, workspace: Workspace
):
    candidate = Candidate(
        pr_number=7,
        pr_url="https://example.invalid/pull/7",
        pr_head_branch="publish/x",
        source_branch="x",
        head_sha="a" * 40,
        base_branch="main",
    )
    admission = merge_queue.enqueue(db_session, canary, workspace, candidate)
    assert admission.outcome is MergeQueueAdmission.CANARY
    assert not admission.admitted and admission.entry is None


def test_no_pull_request_is_opened_for_a_canary(db_session: Session, canary: Ticket):
    with pytest.raises(ValueError, match="nightly canary"):
        create_ticket_pull_request(db_session, canary)


def test_real_tickets_are_not_canaries(db_session: Session, canary: Ticket, workspace: Workspace):
    real = Ticket(
        external_id=f"real-{uuid4().hex[:6]}",
        workspace_id=workspace.id,
        title="Real work",
        work_item_type=WorkItemType.MILESTONE,
    )
    db_session.add(real)
    db_session.commit()
    assert canary_guard.canary_refusal(db_session, real, writer="w") is None


def _function(qualified: str):
    module, name = qualified.split(":")
    return getattr(importlib.import_module(module), name)


def test_every_named_writer_refuses_a_canary_in_its_source():
    for qualified in canary_guard.CANARY_REFUSING_WRITERS:
        source = inspect.getsource(inspect.unwrap(_function(qualified)))
        assert "canary_refusal(" in source, f"{qualified} no longer asks canary_guard"


#: Functions that run `gh pr create` but cannot be reached with a canary's work,
#: each with the reason. A new `gh pr create` site must be guarded or listed here.
_PR_CREATORS_REACHED_ONLY_THROUGH_A_GUARD = {
    "loregarden.services.git.git_automation._open_pr": (
        "ticket work reaches it only through publish_tree -> publish_branch (guarded); "
        "publish_run publishes chat turns, which are not tickets"
    ),
    "loregarden.services.change_pr.open_change_pr": (
        "opens a hook-refresh PR per workspace repository, from a fresh worktree off the "
        "remote's default branch; no ticket is involved"
    ),
}


def _pr_create_sites() -> set[str]:
    sites: set[str] = set()
    for path in sorted((SERVER / "loregarden").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if '"create"' not in source:  # parse only the files that could hold a site
            continue
        tree = ast.parse(source)
        module = ".".join(path.relative_to(SERVER).with_suffix("").parts)
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef):  # py-org: allow-isinstance
                continue
            for node in ast.walk(func):
                if not isinstance(node, ast.List) or len(node.elts) < 2:  # py-org: allow-isinstance
                    continue
                words = [getattr(elt, "value", None) for elt in node.elts[:2]]
                if words == ["pr", "create"]:
                    sites.add(f"{module}.{func.name}")
    return sites


def test_every_pull_request_creator_is_guarded_or_unreachable_by_a_canary():
    guarded = {qualified.replace(":", ".") for qualified in canary_guard.CANARY_REFUSING_WRITERS}
    sites = _pr_create_sites()
    assert "loregarden.services.github_pr_service.create_ticket_pull_request" in sites, (
        "the scan found no known site, so it is examining nothing"
    )
    unexplained = sites - guarded - set(_PR_CREATORS_REACHED_ONLY_THROUGH_A_GUARD)
    assert not unexplained, f"gh pr create with no canary guard: {sorted(unexplained)}"


def test_a_done_canary_is_not_reported_as_a_ticket_that_landed_nothing(
    db_session: Session, workspace: Workspace, canary: Ticket
):
    """Between done and its purge, the done-ticket invariant must not read it as lost work.

    The real ticket beside it, in the same shape, is the control: it is reported.
    """
    real = Ticket(
        external_id=f"real-{uuid4().hex[:6]}",
        workspace_id=workspace.id,
        title="Real work",
        work_item_type=WorkItemType.MILESTONE,
    )
    db_session.add(real)
    db_session.commit()
    for ticket in (canary, real):
        ticket.state = TicketState.DONE
        ticket.resolved_at = utcnow()
        db_session.add(ticket)
        db_session.add(
            AgentRun(
                run_code=f"R-{uuid4().hex[:6]}",
                ticket_id=ticket.id,
                workspace_id=workspace.id,
                agent_id="backend_implementer",
                status=RunStatus.SUCCEEDED,
                changed_paths_json=json.dumps([CANARY_FILE]),
            )
        )
    db_session.commit()
    since = utcnow() - timedelta(days=1)

    reported = {found.ticket.id for found in done_tickets_that_landed_nothing(db_session, since)}
    assert real.id in reported, "the control: this shape is reported for a real ticket"
    assert canary.id not in reported


# ---- AC2: a failure names its stage and cause; a pass leaves nothing ---------


def _block(session: Session, ticket: Ticket, stage: str, cause: str) -> None:
    ticket.state = TicketState.BLOCKED
    ticket.workflow_stage_key = stage
    ticket.workflow_stage_status = StageStatus.BLOCKED
    ticket.blocking_issues = cause
    session.add(ticket)
    session.commit()


def _doctor(session: Session, workspace: Workspace):
    return canary_findings.check_nightly_canary(session, workspace, Path(workspace.repo_path))


def test_a_blocked_canary_names_its_stage_and_cause_in_the_doctor_and_the_inbox(
    db_session: Session, workspace: Workspace, canary: Ticket
):
    _block(db_session, canary, "implement", "instances.yaml is not on the base branch")
    canary_id = canary.id
    nightly_canary.settle_canaries(db_session, IN_WINDOW)

    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    assert run.status is CanaryStatus.FAILED
    assert run.failed_at is CanaryFailurePoint.STAGE and run.failed_stage == "implement"
    assert run.cause == "instances.yaml is not on the base branch"

    finding = _doctor(db_session, workspace)
    assert finding.check is DoctorCheck.NIGHTLY_CANARY and finding.status is DoctorStatus.FAIL
    assert "`implement`" in finding.finding and run.cause in finding.finding

    (card,) = _cards(db_session, workspace)
    assert card.ticket_id is None, "against the workspace, not the throwaway ticket"
    assert "`implement`" in card.impact and run.cause in card.impact
    assert run.diagnosis in card.impact, "the card carries what the purged ticket showed"
    assert db_session.get(Ticket, canary_id) is None, "nothing is left waiting on a person"
    assert run.purged_at is not None and not run.purge_error


def test_a_second_failure_refreshes_the_card_instead_of_stacking(
    db_session: Session, workspace: Workspace, profile
):
    first = _start(db_session, workspace, _Dispatch(error="no agent slots"))
    second = nightly_canary.start_canary(
        db_session, workspace, "2026-12-06", dispatch=_Dispatch(error="queue is paused")
    )
    assert first.failed_at is CanaryFailurePoint.DISPATCH and second is not None
    (card,) = _cards(db_session, workspace)
    assert "queue is paused" in card.impact


def test_a_readiness_gap_fails_the_canary_before_any_ticket(
    db_session: Session, tmp_path: Path, profile
):
    workspace = _workspace(db_session, str(tmp_path / "not-a-repo"))
    dispatch = _Dispatch()
    run = _start(db_session, workspace, dispatch)

    assert run.status is CanaryStatus.FAILED and run.failed_at is CanaryFailurePoint.READINESS
    assert "repo path does not exist" in run.cause
    assert not run.canary_ticket_id and dispatch.queued == []
    assert run.runs == 0 and run.total_tokens is None, "nothing ran, and nothing was measured"
    assert _cards(db_session, workspace)


@pytest.mark.parametrize("state", [TicketState.PARKED, TicketState.WONT_DO])
def test_a_canary_parked_for_a_person_or_closed_short_fails(
    db_session: Session, workspace: Workspace, canary: Ticket, state
):
    canary.state = state
    canary.workflow_stage_key = "implement"
    db_session.add(canary)
    db_session.commit()
    nightly_canary.settle_canaries(db_session, IN_WINDOW)
    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    assert run.failed_at is CanaryFailurePoint.STAGE and run.failed_stage == "implement"
    assert state.value in run.cause


def test_a_canary_still_running_past_its_timeout_fails_naming_the_stage(
    db_session: Session, workspace: Workspace, canary: Ticket, monkeypatch
):
    monkeypatch.setattr(settings, "nightly_canary_timeout_hours", 8.0)
    canary.state = TicketState.IN_PROGRESS
    canary.workflow_stage_key = "implement"
    canary.workflow_stage_status = StageStatus.RUNNING
    db_session.add(canary)
    db_session.commit()
    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]

    nightly_canary.settle_canaries(db_session, comparable(run.started_at) + timedelta(hours=7))
    db_session.refresh(run)
    assert run.status is CanaryStatus.RUNNING, "inside its time it is left alone"

    nightly_canary.settle_canaries(db_session, comparable(run.started_at) + timedelta(hours=8))
    db_session.refresh(run)
    assert run.failed_at is CanaryFailurePoint.TIMEOUT and run.failed_stage == "implement"
    assert "8 hours" in run.cause


def _park_at_gate(session: Session, ticket: Ticket, stage: str, action_key: str) -> Approval:
    """Park ``ticket`` at ``stage``'s gate with one operator-judgment action named ``action_key``."""
    payload = operator_judgment_gate_payload("Implement").replace(
        '"legacy-stage-sign-off"', json.dumps(action_key)
    )
    ticket.state = TicketState.IN_PROGRESS
    ticket.workflow_stage_key = stage
    ticket.workflow_stage_status = StageStatus.AWAITING
    gate = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        title="Resolve Implement exit actions",
        level="medium",
        stage_key=stage,
        impact="",
        status=ApprovalStatus.PENDING,
        kind=ApprovalKind.WORKFLOW_GATE,
        tool_input_json=payload,
    )
    session.add_all([ticket, gate])
    session.commit()
    return gate


def test_a_canary_at_a_gate_only_a_person_answers_passes_and_names_the_gate(
    db_session: Session, workspace: Workspace, canary: Ticket
):
    """A real ticket stops there by design; waiting for nobody would fail it at the timeout."""
    canary_id = canary.id
    _park_at_gate(db_session, canary, "implement", "ship-it-question")
    nightly_canary.settle_canaries(db_session, IN_WINDOW)

    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    assert run.status is CanaryStatus.PASSED and run.failed_at is CanaryFailurePoint.NONE
    assert "`implement`" in run.cause, "the stages after the gate went unexercised; say which"
    assert db_session.get(Ticket, canary_id) is None, "purged with its gate, like any pass"
    assert not _cards(db_session, workspace)


def test_a_canary_at_a_gate_automation_signs_keeps_waiting(
    db_session: Session, workspace: Workspace, canary: Ticket
):
    """An agent stage's bare sign-off is the gate policy's to sign, not a person's."""
    _park_at_gate(db_session, canary, "implement", "legacy-stage-sign-off")
    nightly_canary.settle_canaries(db_session, IN_WINDOW)

    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    assert run.status is CanaryStatus.RUNNING
    assert db_session.get(Ticket, canary.id) is not None


def comparable(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _base_branch(repo: Path) -> str:
    return _git(repo, "rev-parse", "--abbrev-ref", "HEAD")


def _run_with_tokens(session: Session, ticket: Ticket, tokens: int) -> AgentRun:
    run = AgentRun(
        run_code=f"R-{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        stage_key="implement",
        status=RunStatus.SUCCEEDED,
        input_tokens=tokens,
        output_tokens=0,
        cache_read_tokens=0,
        cache_write_tokens=0,
    )
    session.add(run)
    session.commit()
    return run


@pytest.fixture(name="passed_canary")
def passed_canary_fixture(
    db_session: Session, workspace: Workspace, git_repo: Path, canary: Ticket
):
    """A canary that ran one stage in its own worktree and reached done."""
    agent_run = _run_with_tokens(db_session, canary, 1200)
    worktree = WorktreeService(db_session, str(git_repo)).get_or_create_for_ticket(
        canary, agent_run.id, parent_branch=_base_branch(git_repo)
    )
    assert worktree is not None and Path(worktree.worktree_path).is_dir()
    (Path(worktree.worktree_path) / "canary.txt").write_text("canary\n")
    _git(Path(worktree.worktree_path), "add", "-A")
    _git(Path(worktree.worktree_path), "commit", "-q", "-m", "canary")
    canary.state = TicketState.DONE
    db_session.add(canary)
    db_session.commit()
    return canary, worktree


def test_a_passing_canary_leaves_no_ticket_checkout_or_branch_behind(
    db_session: Session, workspace: Workspace, git_repo: Path, passed_canary
):
    canary, worktree = passed_canary
    branch, path = worktree.branch, Path(worktree.worktree_path)
    canary_id, root_id = canary.id, canary.parent_ticket_id
    assert branch in _git(git_repo, "branch", "--list", branch)
    stale_card = Approval(
        workspace_id=workspace.id,
        kind=ApprovalKind.HUMAN_ACTION,
        title=canary_findings.card_title(workspace),
        tool_name=canary_findings.CANARY_CARD_TOOL,
    )
    db_session.add(stale_card)
    db_session.commit()

    nightly_canary.settle_canaries(db_session, IN_WINDOW)

    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    assert run.status is CanaryStatus.PASSED and run.purged_at is not None, run.purge_error
    assert db_session.get(Ticket, canary_id) is None
    assert db_session.get(Ticket, root_id) is None
    assert not db_session.exec(select(AgentRun).where(AgentRun.ticket_id == canary_id)).all()
    assert not db_session.exec(select(Worktree).where(Worktree.ticket_id == canary_id)).all()
    assert not path.exists()
    assert _git(git_repo, "branch", "--list", branch) == ""
    assert not _cards(db_session, workspace), "a pass closes the workspace's failure card"
    assert _doctor(db_session, workspace).status is DoctorStatus.PASS


def test_a_done_canary_with_a_dirty_tree_is_not_reported_as_uncommitted_landed_work(
    db_session: Session, workspace: Workspace, passed_canary
):
    canary, worktree = passed_canary
    (Path(worktree.worktree_path) / "canary.txt").write_text("edited, not committed\n")
    assert uncommitted_at_landing(db_session, canary, workspace), (
        "the control: the tree really is dirty, so only the canary skip keeps it out"
    )
    reported = {v.ticket_id for v in LANDED_WORK_IS_COMMITTED.detect(db_session)}
    assert canary.id not in reported


def test_a_purge_that_cannot_finish_is_recorded_and_retried(
    db_session: Session, workspace: Workspace, passed_canary
):
    canary, _ = passed_canary
    canary_id = canary.id
    with patch.object(
        nightly_canary, "purge_canary", return_value=PurgeOutcome(False, "checkout busy")
    ):
        nightly_canary.settle_canaries(db_session, IN_WINDOW)
    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    assert run.status is CanaryStatus.PASSED and run.purge_error == "checkout busy"
    assert run.purged_at is None and db_session.get(Ticket, canary_id) is not None
    assert _doctor(db_session, workspace).status is DoctorStatus.WARN

    nightly_canary.settle_canaries(db_session, IN_WINDOW)
    db_session.refresh(run)
    assert run.purged_at is not None and run.purge_error == ""
    assert db_session.get(Ticket, canary_id) is None


def test_the_row_purge_clears_references_it_does_not_own(
    db_session: Session, workspace: Workspace, canary: Ticket
):
    """A lane and a chat that pointed at the canary keep their rows; the canary's go."""
    agent_run = _run_with_tokens(db_session, canary, 5)
    slot = AgentSlot(slot_number=9001, current_run_id=agent_run.id)
    chat = BaxterChatSession(
        workspace_id=workspace.id,
        scope=BaxterChatScope.WORKSPACE,
        mode=ChatThreadMode.GENERAL,
        feature_ticket_id=canary.id,
    )
    filed = Ticket(
        external_id=f"filed-{uuid4().hex[:6]}",
        workspace_id=workspace.id,
        title="Filed under the canary by one of its runs",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=canary.id,
    )
    db_session.add_all([slot, chat, filed])
    db_session.commit()
    ids = [canary.id, canary.parent_ticket_id]
    run_id, slot_id, chat_id, filed_id = agent_run.id, slot.id, chat.id, filed.id

    purge_ticket_rows(db_session, ids)

    assert db_session.get(Ticket, ids[0]) is None
    assert db_session.get(AgentRun, run_id) is None
    kept_slot = db_session.get(AgentSlot, slot_id)
    assert kept_slot is not None and kept_slot.current_run_id is None
    kept_chat = db_session.get(BaxterChatSession, chat_id)
    assert kept_chat is not None and kept_chat.feature_ticket_id is None
    kept_filed = db_session.get(Ticket, filed_id)
    assert kept_filed is not None and kept_filed.parent_ticket_id is None


# ---- AC3: cost per night, and the per-workspace switch ----------------------


def test_cost_is_recorded_per_night(db_session: Session, workspace: Workspace, canary: Ticket):
    _run_with_tokens(db_session, canary, 1000)
    _run_with_tokens(db_session, canary, 500)
    unmeasured = AgentRun(
        run_code="R-unmeasured",
        ticket_id=canary.id,
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        status=RunStatus.FAILED,
    )
    db_session.add(unmeasured)
    db_session.commit()
    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    _block(db_session, canary, "implement", "tests fail")

    finished = comparable(run.started_at) + timedelta(minutes=42)
    nightly_canary.settle_canaries(db_session, finished)
    db_session.refresh(run)

    assert run.night == NIGHT
    assert (run.runs, run.measured_runs, run.total_tokens) == (3, 2, 1500)
    assert run.wall_seconds == pytest.approx(42 * 60)
    assert (
        "3 run(s), 1,500 tokens over 2 measured run(s), 42 min"
        in _doctor(db_session, workspace).finding
    )


def test_a_profile_switches_the_canary_off_for_its_workspace(
    db_session: Session, workspace: Workspace, profile
):
    profile.canary.enabled = False
    dispatch = _Dispatch()
    assert nightly_canary.start_canary(db_session, workspace, NIGHT, dispatch=dispatch) is None
    assert dispatch.queued == []
    assert not db_session.exec(
        select(WorkspaceCanaryRun).where(WorkspaceCanaryRun.workspace_id == workspace.id)
    ).all()
    finding = _doctor(db_session, workspace)
    assert finding.status is DoctorStatus.PASS and "off" in finding.finding


def test_the_profile_switch_is_read_from_yaml(tmp_path: Path):
    path = tmp_path / "ws.yaml"
    path.write_text("slug: ws\ncanary:\n  enabled: false\n", encoding="utf-8")
    assert load_profile_from_path(path).canary.enabled is False
    assert OrchestrationProfile(slug="d").canary.enabled is True


# ---- purging failed canaries (loregarden_purge_failed_canaries) -----------


def _fail_it(session: Session, canary: Ticket) -> WorkspaceCanaryRun:
    """Record the canary's night as failed at review, its ticket and checkout kept."""
    run = session.exec(select(WorkspaceCanaryRun)).all()[-1]
    run.status, run.failed_at, run.failed_stage = (
        CanaryStatus.FAILED,
        CanaryFailurePoint.STAGE,
        "review",
    )
    session.add(run)
    session.commit()
    return run


def _purge_tool(session: Session, **arguments) -> dict:
    return run_operation(session, OperationId.CANARY_PURGE, arguments, Caller(Transport.MCP))


def test_the_tool_purges_a_failed_canarys_tickets_checkout_and_branch(
    db_session: Session, workspace: Workspace, git_repo: Path, passed_canary
):
    canary, worktree = passed_canary
    run = _fail_it(db_session, canary)
    branch, path = worktree.branch, Path(worktree.worktree_path)
    canary_id, root_id, run_id = canary.id, canary.parent_ticket_id, run.id
    root = db_session.get(Ticket, root_id)
    assert root is not None
    expected_tickets = sorted([canary.external_id, root.external_id])

    result = _purge_tool(db_session, workspace_slug=workspace.slug, night=NIGHT)

    assert result["purged"] == 1 and result["failed"] == 0
    [night] = result["nights"]
    assert night["night"] == NIGHT and night["purged"] and night["error"] == ""
    assert sorted(night["tickets"]) == expected_tickets
    assert db_session.get(Ticket, canary_id) is None and db_session.get(Ticket, root_id) is None
    assert not path.exists() and _git(git_repo, "branch", "--list", branch) == ""
    row = db_session.get(WorkspaceCanaryRun, run_id)
    assert row is not None and row.purged_at is not None and row.status is CanaryStatus.FAILED


def test_the_tool_with_no_arguments_purges_every_failed_canary_and_nothing_else(
    db_session: Session, workspace: Workspace, git_repo: Path, passed_canary
):
    canary, _ = passed_canary
    _fail_it(db_session, canary)
    other = _workspace(db_session, str(git_repo))
    running = _start(db_session, other)

    result = _purge_tool(db_session)

    assert [n["workspace_slug"] for n in result["nights"]] == [workspace.slug]
    db_session.refresh(running)
    assert running.status is CanaryStatus.RUNNING and running.purged_at is None
    assert db_session.get(Ticket, running.canary_ticket_id) is not None


@pytest.mark.parametrize(
    ("state", "refusal"),
    [
        ("passed", "is passed, not failed"),
        ("running", "is running, not failed"),
        ("purged", "already purged"),
        ("absent", "no canary ran on 2026-12-04"),
    ],
)
def test_the_tool_refuses_a_named_night_with_nothing_to_purge(
    db_session: Session, workspace: Workspace, canary: Ticket, state: str, refusal: str
):
    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    night = "2026-12-04" if state == "absent" else NIGHT
    if state == "passed":
        run.status = CanaryStatus.PASSED
    if state == "purged":
        run.status, run.purged_at = CanaryStatus.FAILED, IN_WINDOW.replace(tzinfo=None)
    db_session.add(run)
    db_session.commit()

    with pytest.raises(ValueError, match=refusal):
        _purge_tool(db_session, workspace_slug=workspace.slug, night=night)
    assert db_session.get(Ticket, canary.id) is not None


def test_a_purge_the_tool_cannot_finish_says_why_and_keeps_the_rows(
    db_session: Session, workspace: Workspace, passed_canary
):
    canary, _ = passed_canary
    run = _fail_it(db_session, canary)
    canary_id, run_id = canary.id, run.id
    with patch.object(
        nightly_canary, "purge_canary", return_value=PurgeOutcome(False, "checkout busy")
    ):
        result = _purge_tool(db_session, workspace_slug=workspace.slug)

    assert result["purged"] == 0 and result["failed"] == 1
    assert result["nights"][0]["error"] == "checkout busy"
    row = db_session.get(WorkspaceCanaryRun, run_id)
    assert row is not None and row.purged_at is None and row.purge_error == "checkout busy"
    assert db_session.get(Ticket, canary_id) is not None


def _night_row(session: Session, workspace: Workspace) -> WorkspaceCanaryRun:
    return session.exec(
        select(WorkspaceCanaryRun).where(WorkspaceCanaryRun.workspace_id == workspace.id)
    ).one()


def test_the_tool_narrows_to_one_workspace_and_never_repurges(
    db_session: Session, workspace: Workspace, git_repo: Path, passed_canary
):
    canary, _ = passed_canary
    _fail_it(db_session, canary)
    other = _workspace(db_session, str(git_repo))
    other_run = _start(db_session, other)
    other_run.status = CanaryStatus.FAILED
    db_session.add(other_run)
    db_session.commit()
    other_ticket, other_run_id = other_run.canary_ticket_id, other_run.id

    first = _purge_tool(db_session, workspace_slug=workspace.slug)

    assert [n["workspace_slug"] for n in first["nights"]] == [workspace.slug]
    assert db_session.get(Ticket, other_ticket) is not None
    stamped = _night_row(db_session, workspace)
    first_id, purged_at = stamped.id, stamped.purged_at
    assert purged_at is not None

    second = _purge_tool(db_session)

    assert [n["workspace_slug"] for n in second["nights"]] == [other.slug]
    assert db_session.get(Ticket, other_ticket) is None
    other_row = db_session.get(WorkspaceCanaryRun, other_run_id)
    assert other_row is not None and other_row.purged_at is not None
    first_row = db_session.get(WorkspaceCanaryRun, first_id)
    assert first_row is not None and first_row.purged_at == purged_at
    assert _purge_tool(db_session) == {"purged": 0, "failed": 0, "nights": []}


# ---- a pass keeps what its prompts lost ------------------------------------


def _cut(session: Session, ticket: Ticket, agent_id: str, stage: str, length: int) -> None:
    """One run whose prompt lost its role's tail, reported the way the executor reports it."""
    run = _run_with_tokens(session, ticket, 100)
    run.agent_id, run.stage_key = agent_id, stage
    session.add(run)
    session.commit()
    report_prompt_truncations(
        session,
        ticket,
        run,
        [PromptTruncation("## Agent Role", 12000, length, 11328)],
    )


def _done(session: Session, ticket: Ticket) -> None:
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()


def test_a_passing_canary_keeps_its_prompt_cuts_after_the_purge(
    db_session: Session, canary: Ticket
):
    """On 2026-12-15 seven canaries passed in workspaces where `visual_qa`'s role
    rendered past its cap; the purge deleted every "Prompt truncated" artifact
    with the tickets, and only an untimestamped log line was left."""
    _cut(db_session, canary, "visual_qa", "visual-qa", 12078)
    _cut(db_session, canary, "visual_qa", "visual-qa", 12078)
    _cut(db_session, canary, "spec", "spec", 12036)
    _done(db_session, canary)
    canary_id = canary.id

    nightly_canary.settle_canaries(db_session, IN_WINDOW)

    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    assert run.status is CanaryStatus.PASSED and run.purged_at is not None, run.purge_error
    assert not db_session.exec(select(Artifact).where(Artifact.ticket_id == canary_id)).all()
    assert "3 run(s)" in run.cause, run.cause
    assert "visual-qa ×2: ## Agent Role: 12078 chars exceeds its 12000 cap" in run.cause
    assert "spec ×1: ## Agent Role: 12036 chars exceeds its 12000 cap" in run.cause
    assert "\n" not in run.cause, "the Canary section renders the cause as one paragraph"


def test_a_canary_whose_prompts_lost_nothing_passes_with_no_note(
    db_session: Session, canary: Ticket
):
    _done(db_session, canary)

    nightly_canary.settle_canaries(db_session, IN_WINDOW)

    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    assert run.status is CanaryStatus.PASSED and run.cause == ""


def test_the_gate_note_and_the_prompt_cuts_are_both_kept(
    db_session: Session, workspace: Workspace, canary: Ticket
):
    _cut(db_session, canary, "visual_qa", "visual-qa", 12078)
    with patch.object(nightly_canary, "waits_on_a_persons_judgment", return_value=True):
        nightly_canary.settle_canaries(db_session, IN_WINDOW)

    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    assert "whose gate waits on a person's judgment" in run.cause
    assert "## Agent Role: 12078 chars" in run.cause


# ---- a pass closes what an earlier failed canary left open ---------------------


EARLIER_NIGHT = "2026-12-04"


def _decision(session: Session, workspace: Workspace, ticket_id: str) -> Approval:
    card = Approval(
        workspace_id=workspace.id,
        ticket_id=ticket_id,
        kind=ApprovalKind.BLOCK_DECISION,
        stage_key="verify",
        title="Decision needed — Canary: confirm the pipeline runs end to end",
    )
    session.add(card)
    session.commit()
    return card


def _legacy_failure(session: Session, workspace: Workspace) -> WorkspaceCanaryRun:
    """A failed canary as `fail` wrote one before failures were purged: tickets kept, blocked.

    The live database held 21 such tickets on 2026-12-19 (nights 12-10 to 12-19).
    """
    run = nightly_canary.start_canary(session, workspace, EARLIER_NIGHT, dispatch=_Dispatch())
    assert run is not None and run.canary_ticket_id
    _block(session, session.get(Ticket, run.canary_ticket_id), "verify", "missing diff")
    run.status = CanaryStatus.FAILED
    run.failed_at = CanaryFailurePoint.STAGE
    run.failed_stage = "verify"
    run.cause = "missing diff"
    session.add(run)
    session.commit()
    return run


@pytest.fixture(name="failed_earlier")
def failed_earlier_fixture(db_session: Session, workspace: Workspace, profile):
    """blobert's 2026-12-16 canary: failed, kept, with a "Decision needed" card open."""
    run = _legacy_failure(db_session, workspace)
    return run, _decision(db_session, workspace, run.canary_ticket_id)


def test_a_pass_closes_the_cards_an_earlier_failed_canary_left_open(
    db_session: Session, failed_earlier, passed_canary
):
    failed_run, card = failed_earlier
    card_id, ticket_id = card.id, failed_run.canary_ticket_id

    nightly_canary.settle_canaries(db_session, IN_WINDOW)

    closed = db_session.get(Approval, card_id)
    if closed is not None:  # the purge below deletes it once closed
        assert closed.status is ApprovalStatus.IGNORED, "nobody decided it"
    assert db_session.get(Ticket, ticket_id) is None, "the settle pass purged the old failure"


def test_the_settle_pass_purges_every_failed_canary_still_holding_tickets(
    db_session: Session, git_repo: Path, workspace: Workspace, profile
):
    """The existing bad state: failed canaries' blocked tickets and pending cards, in any workspace."""
    other = _workspace(db_session, str(git_repo))
    runs = [_legacy_failure(db_session, ws) for ws in (workspace, other)]
    cards = [
        _decision(db_session, ws, run.canary_ticket_id) for ws, run in zip((workspace, other), runs)
    ]
    ids = [(run.id, run.canary_ticket_id, run.canary_root_ticket_id) for run in runs]
    card_ids = sorted(card.id for card in cards)
    closed: list[str] = []
    real_announce = canary_purge.announce_closed

    def announce(session: Session, card: Approval) -> None:
        assert card.status is ApprovalStatus.IGNORED, "closed before its row goes"
        closed.append(card.id)
        real_announce(session, card)

    with patch.object(canary_purge, "announce_closed", side_effect=announce):
        nightly_canary.settle_canaries(db_session, IN_WINDOW)

    assert sorted(closed) == card_ids, "each pending card is announced"
    for run_id, feature_id, root_id in ids:
        run = db_session.get(WorkspaceCanaryRun, run_id)
        assert run.status is CanaryStatus.FAILED and run.purged_at is not None, run.purge_error
        assert (
            db_session.get(Ticket, feature_id) is None and db_session.get(Ticket, root_id) is None
        )
        assert "missing diff" in run.diagnosis and "Decision needed" in run.diagnosis
        assert not db_session.exec(select(Approval).where(Approval.ticket_id == feature_id)).all()


# ---- a stop on infrastructure is not a pipeline failure -------------------------

#: A provider 5xx, the shape `provider_errors` reads as the provider's API failing.
PROVIDER_5XX = "API Error: 529 Overloaded. This is a server-side issue, usually temporary"
#: The Claude CLI's final line on all six 2026-12-14 canary runs (session ids blanked).
CLAUDE_WEEKLY_LIMIT = (
    '{"is_error":true,"duration_api_ms":0,"num_turns":1,"total_cost_usd":0,'
    '"usage":{"input_tokens":0,"output_tokens":0},"modelUsage":{},'
    '"terminal_reason":"api_error","subtype":"success","api_error_status":429,'
    '"result":"You\'ve hit your weekly limit \\u00b7 resets Dec 17 at 5pm (America/New_York)",'
    '"type":"result","duration_ms":335}'
)


def _failed_run(
    session: Session, ticket: Ticket, *, stderr: str, stdout: str = "", stage: str = "triage"
) -> AgentRun:
    run = AgentRun(
        run_code=f"R-{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="ticket_scoper",
        stage_key=stage,
        status=RunStatus.FAILED,
        stderr=stderr,
        stdout=stdout,
        finished_at=IN_WINDOW,
    )
    session.add(run)
    session.commit()
    return run


def _stop_on(session: Session, ticket: Ticket, *, stderr: str, stdout: str = "") -> None:
    _failed_run(session, ticket, stderr=stderr, stdout=stdout)
    _block(session, ticket, "triage", stderr[:200])


def test_a_transient_stop_is_restarted_once_and_files_no_card(
    db_session: Session, workspace: Workspace, canary: Ticket
):
    old_id, old_root = canary.id, canary.parent_ticket_id
    _stop_on(db_session, canary, stderr=PROVIDER_5XX)
    dispatch = _Dispatch()

    nightly_canary.settle_canaries(db_session, IN_WINDOW, dispatch=dispatch)

    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    assert run.status is CanaryStatus.RUNNING and run.transient_retries == 1
    assert run.canary_ticket_id and run.canary_ticket_id != old_id
    assert dispatch.queued == [run.canary_ticket_id], "fresh tickets, queued once"
    assert db_session.get(Ticket, old_id) is None and db_session.get(Ticket, old_root) is None
    assert run.purged_at is None, "the retry's tickets are live"
    assert "its API returned a server error" in run.cause
    assert not _cards(db_session, workspace)


def test_a_stop_still_transient_after_its_retry_is_recorded_as_transient_with_no_card(
    db_session: Session, workspace: Workspace, canary: Ticket
):
    _stop_on(db_session, canary, stderr=PROVIDER_5XX)
    nightly_canary.settle_canaries(db_session, IN_WINDOW, dispatch=_Dispatch())
    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    retry_id = run.canary_ticket_id
    _stop_on(db_session, db_session.get(Ticket, retry_id), stderr=PROVIDER_5XX)
    dispatch = _Dispatch()

    nightly_canary.settle_canaries(db_session, IN_WINDOW, dispatch=dispatch)

    db_session.refresh(run)
    assert run.status is CanaryStatus.TRANSIENT and run.transient_retries == 1
    assert run.failed_stage == "triage" and "server error" in run.cause
    assert dispatch.queued == [], "one retry a night"
    assert db_session.get(Ticket, retry_id) is None and run.purged_at is not None
    assert PROVIDER_5XX[:40] in run.diagnosis
    assert not _cards(db_session, workspace), "not a pipeline failure"
    finding = _doctor(db_session, workspace)
    assert finding.status is DoctorStatus.WARN and run.cause in finding.finding


def test_a_usage_limit_outlasting_the_night_is_not_retried_and_is_one_finding_across_workspaces(
    db_session: Session, git_repo: Path, workspace: Workspace, profile
):
    """2026-12-14: six workspaces, one weekly limit, six cards; now one cause, no cards."""
    other = _workspace(db_session, str(git_repo))
    dispatch = _Dispatch()
    for ws in (workspace, other):
        run = nightly_canary.start_canary(db_session, ws, NIGHT, dispatch=dispatch)
        # The night's own clock: its deadline is what the reset is compared with.
        run.started_at = IN_WINDOW - timedelta(minutes=30)
        db_session.add(run)
        feature = db_session.get(Ticket, run.canary_ticket_id)
        _stop_on(
            db_session,
            feature,
            stderr=f"Agent run failed with no error output. Last line of its output: {CLAUDE_WEEKLY_LIMIT}",
            stdout=f'{{"type":"system"}}\n{CLAUDE_WEEKLY_LIMIT}\n',
        )
    queued_before = list(dispatch.queued)

    nightly_canary.settle_canaries(db_session, IN_WINDOW, dispatch=dispatch)

    runs = db_session.exec(select(WorkspaceCanaryRun)).all()
    assert [r.status for r in runs] == [CanaryStatus.TRANSIENT] * 2
    assert all(r.transient_retries == 0 for r in runs), "the reset is days away: no retry"
    assert dispatch.queued == queued_before
    assert len({r.cause for r in runs}) == 1 and "resets Dec 17 at 5pm" in runs[0].cause
    assert not _cards(db_session, workspace) and not _cards(db_session, other)
    for ws in (workspace, other):
        finding = _doctor(db_session, ws)
        assert finding.status is DoctorStatus.WARN
        assert workspace.slug in finding.finding and other.slug in finding.finding


def test_a_stop_on_the_work_is_a_failure_carded_then_purged_with_its_cards(
    db_session: Session, workspace: Workspace, canary: Ticket
):
    canary_id = canary.id
    _failed_run(db_session, canary, stderr="3 tests failed in test_canary.py", stage="implement")
    _block(db_session, canary, "implement", "3 tests failed in test_canary.py")
    decision_id = _decision(db_session, workspace, canary_id).id
    dispatch = _Dispatch()

    nightly_canary.settle_canaries(db_session, IN_WINDOW, dispatch=dispatch)

    run = db_session.exec(select(WorkspaceCanaryRun)).all()[-1]
    assert run.status is CanaryStatus.FAILED and dispatch.queued == []
    (card,) = _cards(db_session, workspace)
    assert "3 tests failed" in card.impact and "Decision needed" in card.impact
    assert db_session.get(Ticket, canary_id) is None and run.purged_at is not None
    assert db_session.get(Approval, decision_id) is None, "nothing waits on a person"
