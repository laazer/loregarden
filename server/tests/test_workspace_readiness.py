"""A ticket is held before its first stage when its workspace cannot run it.

lg-tickets-reach-2984. Each check gets its own hold test (AC2), the doctor gets
the same checks per workspace (AC3), and the visual declarations are proven NOT
to hold a ticket nobody has said has a user-facing surface: four of five live
workspaces declare no instance, and holding their backend tickets at intake
would be an outage.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.config import settings
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    BlockKind,
    DoctorCheck,
    DoctorFinding,
    DoctorStatus,
    OrchestrationRun,
    OrchestrationRunStatus,
    ParallelAgentSpec,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services import workspace_hold_invariant, workspace_readiness
from loregarden.services.autopilot_retry import retry_reason
from loregarden.services.doctor import CHECKS, run_checks
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.invariants import run_invariant
from loregarden.services.orchestration_profile import GatesConfig, OrchestrationProfile
from loregarden.services.queue_repair import resolve_repair_route
from loregarden.services.readiness_gate import block_if_unready
from loregarden.services.runs.run_failure import WORKSPACE_MISSING_PREFIX
from loregarden.services.workflow_state import initial_stages_json
from loregarden.services.workspace_hold_invariant import (
    NO_STAGE_IS_REDISPATCHED_INTO_A_MISSING_REPO,
    WORKSPACE_HOLDS_NAME_A_LIVE_GAP,
    redispatched_into_missing_repos,
    stale_workspace_holds,
)
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, select

pytestmark = pytest.mark.workspace_preflight

STAGES = [
    WorkflowStageDef(key="ui-design", name="UI Design", order=1, agent_id="ui-design-decision"),
    WorkflowStageDef(key="implement", name="Implement", order=2, agent_id="backend_implementer"),
    WorkflowStageDef(
        key="review",
        name="Code Review",
        order=3,
        stage_type="parallel",
        agent_id="architecture_reviewer",
        parallel_agents=[
            ParallelAgentSpec(agent_id="architecture_reviewer"),
            ParallelAgentSpec(agent_id=VISUAL_QA_AGENT_ID),
        ],
    ),
    WorkflowStageDef(key="done", name="Done", order=4, terminal=True),
]

INSTANCES_YAML = """
version: 1
templates:
  - name: web
    kind: server
    command: ["python3", "-m", "http.server", "{port}"]
"""


def _git_init(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


def _declare_instance(repo: Path) -> None:
    (repo / ".loregarden").mkdir(exist_ok=True)
    (repo / ".loregarden" / "instances.yaml").write_text(
        textwrap.dedent(INSTANCES_YAML), encoding="utf-8"
    )


def _declare_capture_runner(repo: Path) -> None:
    client = repo / "client"
    (client / "scripts").mkdir(parents=True, exist_ok=True)
    (client / "package.json").write_text(
        json.dumps({"scripts": {"visual-qa": "node scripts/visual-qa.mjs"}}),
        encoding="utf-8",
    )
    (client / "scripts" / "visual-qa.mjs").write_text(
        "console.log('visual-qa')\n", encoding="utf-8"
    )


def _declare_both(repo: Path) -> None:
    _declare_instance(repo)
    _declare_capture_runner(repo)
    (repo / ".loregarden" / "review.yaml").write_text(
        json.dumps({"launch": {"command": ["npm", "run", "dev"]}}), encoding="utf-8"
    )


def _profile(*commands: str) -> OrchestrationProfile:
    return OrchestrationProfile(slug="t", gates=GatesConfig(commands=list(commands)))


@pytest.fixture(name="gates")
def gates_fixture():
    """The orchestration profile each test reads, with no gate commands by default."""
    with patch.object(
        workspace_readiness, "resolve_orchestration_profile", return_value=_profile()
    ) as resolve:
        yield resolve


def _workspace(session: Session, repo_path: str) -> Workspace:
    template = WorkflowTemplate(
        slug=f"ready-{uuid4()}",
        name="Ready",
        stages_json=json.dumps([stage.model_dump(mode="json") for stage in STAGES]),
        transitions_json="[]",
    )
    session.add(template)
    session.commit()
    workspace = Workspace(
        slug=f"ready-{uuid4().hex[:8]}",
        name="Ready",
        repo_path=repo_path,
        workflow_template_id=template.id,
    )
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


def _ticket(session: Session, workspace: Workspace, *, done: tuple[str, ...] = ()) -> Ticket:
    ticket = Ticket(
        external_id=f"rdy-{uuid4().hex[:8]}",
        workspace_id=workspace.id,
        title="A ticket",
        state=TicketState.IN_PROGRESS,
        workflow_stage_key="ui-design",
        workflow_stage_status=StageStatus.PENDING,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    statuses = json.loads(initial_stages_json(STAGES))
    for entry in statuses:
        if entry["key"] in done:
            entry["status"] = StageStatus.DONE.value
    session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=workspace.workflow_template_id,
            current_stage_key="ui-design",
            stages_json=json.dumps(statuses),
        )
    )
    session.commit()
    return ticket


def _hold(session: Session, ticket: Ticket) -> bool:
    orch_run = OrchestrationRun(
        run_code=f"orch_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=OrchestrationRunStatus.RUNNING,
    )
    session.add(orch_run)
    session.commit()
    session.refresh(orch_run)
    return block_if_unready(session, orch_run, ticket)


def _cards(session: Session, ticket: Ticket) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == ticket.id, Approval.kind == ApprovalKind.HUMAN_ACTION
            )
        ).all()
    )


def _assert_held_once(session: Session, ticket: Ticket, *expected: str) -> str:
    """Blocked for a person, one card, every expected fragment in the reason."""
    session.refresh(ticket)
    assert ticket.state is TicketState.BLOCKED
    assert ticket.block_kind is BlockKind.HUMAN_ACTION
    cards = _cards(session, ticket)
    assert len(cards) == 1, [card.title for card in cards]
    reason = f"{ticket.blocking_issues}\n{cards[0].title}\n{cards[0].impact}"
    for fragment in expected:
        assert fragment in reason, reason
    return reason


# ---- AC2: one hold test per check ------------------------------------------------


def test_a_missing_repo_path_holds_the_ticket_before_anything_runs(
    db_session: Session, tmp_path: Path, gates
):
    missing = tmp_path / "gone"
    ticket = _ticket(db_session, _workspace(db_session, str(missing)))

    assert _hold(db_session, ticket) is True

    _assert_held_once(db_session, ticket, str(missing), "does not exist", "workspace settings")


def test_a_repo_path_that_is_not_a_git_repository_holds_the_ticket(
    db_session: Session, tmp_path: Path, gates
):
    plain = tmp_path / "plain"
    plain.mkdir()
    ticket = _ticket(db_session, _workspace(db_session, str(plain)))

    assert _hold(db_session, ticket) is True

    _assert_held_once(db_session, ticket, "not a git repository", "git init")


def test_a_gate_command_that_cannot_start_holds_the_ticket(
    db_session: Session, tmp_path: Path, gates
):
    repo = _git_init(tmp_path / "repo")
    gates.return_value = _profile("sh ci/missing-gate.sh")
    ticket = _ticket(db_session, _workspace(db_session, str(repo)))

    assert _hold(db_session, ticket) is True

    _assert_held_once(db_session, ticket, "ci/missing-gate.sh", "Gate command cannot start")


def test_missing_declarations_hold_a_ticket_whose_design_names_a_surface(
    db_session: Session, tmp_path: Path, gates
):
    repo = _git_init(tmp_path / "repo")
    ticket = _ticket(db_session, _workspace(db_session, str(repo)), done=("ui-design",))

    with patch.object(workspace_readiness, "latest_ux_answers") as answers:
        answers.return_value.no_change_reason = ""
        assert _hold(db_session, ticket) is True

    reason = _assert_held_once(db_session, ticket, "instances.yaml", "Commit")
    # The Review page's runner: no agent launches it, so it is never owed.
    assert "review.yaml" not in reason, reason


# ---- what must NOT hold -----------------------------------------------------------


def test_a_ready_workspace_holds_nothing(db_session: Session, tmp_path: Path, gates):
    repo = _git_init(tmp_path / "repo")
    (repo / "ci").mkdir()
    (repo / "ci" / "gate.sh").write_text("exit 0\n", encoding="utf-8")
    gates.return_value = _profile("sh ci/gate.sh")
    ticket = _ticket(db_session, _workspace(db_session, str(repo)))

    assert _hold(db_session, ticket) is False
    db_session.refresh(ticket)
    assert ticket.state is TicketState.IN_PROGRESS
    assert _cards(db_session, ticket) == []


def test_an_undecided_ticket_is_not_held_on_declarations(
    db_session: Session, tmp_path: Path, gates
):
    """No design output yet: nobody knows whether the ticket has a surface, and
    holding it would hold every backend ticket in a workspace with no instance."""
    repo = _git_init(tmp_path / "repo")
    ticket = _ticket(db_session, _workspace(db_session, str(repo)))

    assert _hold(db_session, ticket) is False


def test_a_ticket_whose_design_says_nothing_is_visible_is_not_held(
    db_session: Session, tmp_path: Path, gates
):
    repo = _git_init(tmp_path / "repo")
    ticket = _ticket(db_session, _workspace(db_session, str(repo)), done=("ui-design",))
    execute_tool(
        db_session,
        "loregarden_record_ux_answers",
        {"ticket_id": ticket.external_id, "no_change_reason": "Adds a server-side validator only"},
    )

    assert _hold(db_session, ticket) is False


def test_declarations_are_not_owed_once_the_visual_lane_is_behind_the_ticket(
    db_session: Session, tmp_path: Path, gates
):
    repo = _git_init(tmp_path / "repo")
    ticket = _ticket(
        db_session,
        _workspace(db_session, str(repo)),
        done=("ui-design", "implement", "review"),
    )

    with patch.object(workspace_readiness, "latest_ux_answers") as answers:
        answers.return_value.no_change_reason = ""
        assert _hold(db_session, ticket) is False


def test_declared_files_satisfy_the_visual_check(db_session: Session, tmp_path: Path, gates):
    repo = _git_init(tmp_path / "repo")
    _declare_both(repo)
    ticket = _ticket(db_session, _workspace(db_session, str(repo)), done=("ui-design",))

    with patch.object(workspace_readiness, "latest_ux_answers") as answers:
        answers.return_value.no_change_reason = ""
        assert _hold(db_session, ticket) is False


def test_an_instance_with_no_review_runner_satisfies_the_visual_check(
    db_session: Session, tmp_path: Path, gates
):
    """loregarden's own shape: launchable instance templates and no review.yaml.

    Owing the runner held lg-work-model-2925, lg-reference-sources-358 and
    lg-reference-sources-1912 on 2026-12-06, although loregarden's lane had
    captured eleven times through its instances with no review.yaml.
    """
    repo = _git_init(tmp_path / "repo")
    _declare_instance(repo)
    _declare_capture_runner(repo)
    ticket = _ticket(db_session, _workspace(db_session, str(repo)), done=("ui-design",))

    with patch.object(workspace_readiness, "latest_ux_answers") as answers:
        answers.return_value.no_change_reason = ""
        assert _hold(db_session, ticket) is False
    assert _cards(db_session, ticket) == []


def test_gate_commands_are_asked_before_the_first_stage_only(
    db_session: Session, tmp_path: Path, gates
):
    """Nothing a stage does changes them, and the dispatch preflight covers the
    checkout per stage; asking again mid-run would hold verified work."""
    repo = _git_init(tmp_path / "repo")
    gates.return_value = _profile("sh ci/missing-gate.sh")
    ticket = _ticket(db_session, _workspace(db_session, str(repo)), done=("ui-design",))

    assert _hold(db_session, ticket) is False


def test_a_repo_path_that_vanishes_mid_ticket_holds_the_next_stage_once(
    db_session: Session, tmp_path: Path, gates
):
    """tin-slice-card-6/7/51: the checkout went missing after the ticket started,
    and each re-dispatch created a run the executor failed before spawning (29
    runs). The repo is asked before every stage, so the next stage is held,
    unspawned, on one card naming the path, and no retry route re-runs it."""
    repo = _git_init(tmp_path / "repo")
    ticket = _ticket(db_session, _workspace(db_session, str(repo)), done=("ui-design",))
    shutil.rmtree(repo)

    assert _hold(db_session, ticket) is True
    _assert_held_once(db_session, ticket, str(repo), "does not exist", "workspace settings")
    assert retry_reason(db_session, ticket) is None
    assert resolve_repair_route(db_session, ticket) is None
    assert db_session.exec(select(AgentRun).where(AgentRun.ticket_id == ticket.id)).all() == []


def test_a_repo_path_that_stops_being_a_repository_mid_ticket_holds_the_next_stage(
    db_session: Session, tmp_path: Path, gates
):
    plain = tmp_path / "plain"
    plain.mkdir()
    ticket = _ticket(db_session, _workspace(db_session, str(plain)), done=("ui-design",))

    assert _hold(db_session, ticket) is True
    _assert_held_once(db_session, ticket, str(plain), "not a git repository")


def test_every_missing_piece_lands_on_one_card(db_session: Session, tmp_path: Path, gates):
    """The operator fixes them in one pass, not one stage at a time."""
    repo = _git_init(tmp_path / "repo")
    gates.return_value = _profile("sh ci/missing-gate.sh")
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace)

    with patch.object(workspace_readiness, "latest_ux_answers") as answers:
        answers.return_value.no_change_reason = ""
        assert _hold(db_session, ticket) is True

    _assert_held_once(db_session, ticket, "ci/missing-gate.sh", "instances.yaml", workspace.slug)


# ---- AC3: the doctor reports the same checks --------------------------------------


def _finding(session: Session, workspace: Workspace, root: Path):
    (finding,) = run_checks(session, workspace, root, checks=(DoctorCheck.WORKSPACE_READINESS,))
    return finding


def test_the_doctor_runs_the_readiness_check_by_default():
    assert DoctorCheck.WORKSPACE_READINESS in CHECKS


def test_the_doctor_fails_a_workspace_whose_repo_path_is_missing(
    db_session: Session, tmp_path: Path, gates
):
    missing = tmp_path / "gone"
    finding = _finding(db_session, _workspace(db_session, str(missing)), missing)

    assert finding.status is DoctorStatus.FAIL
    assert str(missing) in finding.finding
    assert "workspace settings" in finding.remediation


def test_the_doctor_fails_a_gate_command_that_cannot_start(
    db_session: Session, tmp_path: Path, gates
):
    repo = _git_init(tmp_path / "repo")
    gates.return_value = _profile("sh ci/missing-gate.sh")

    finding = _finding(db_session, _workspace(db_session, str(repo)), repo)

    assert finding.status is DoctorStatus.FAIL
    assert "ci/missing-gate.sh" in finding.finding


def test_the_doctor_warns_on_missing_declarations_for_a_visual_workflow(
    db_session: Session, tmp_path: Path, gates
):
    """A WARN, not a FAIL: they hold only a ticket whose design names a surface."""
    repo = _git_init(tmp_path / "repo")

    finding = _finding(db_session, _workspace(db_session, str(repo)), repo)

    assert finding.status is DoctorStatus.WARN
    assert "instances.yaml" in finding.finding
    assert "review.yaml" not in finding.finding


def test_the_doctor_passes_a_workspace_with_an_instance_and_no_review_runner(
    db_session: Session, tmp_path: Path, gates
):
    repo = _git_init(tmp_path / "repo")
    _declare_instance(repo)
    _declare_capture_runner(repo)

    finding = _finding(db_session, _workspace(db_session, str(repo)), repo)

    assert finding.status is DoctorStatus.PASS, finding.finding


def test_the_doctor_passes_a_ready_workspace(db_session: Session, tmp_path: Path, gates):
    repo = _git_init(tmp_path / "repo")
    _declare_both(repo)

    finding = _finding(db_session, _workspace(db_session, str(repo)), repo)

    assert finding.status is DoctorStatus.PASS, finding.finding


@pytest.mark.parametrize(
    ("rules", "ignored"),
    [
        (".loregarden/\n", True),
        (".loregarden/*\n!.loregarden/review.yaml\n!.loregarden/instances.yaml\n", False),
    ],
    ids=["blobert-whole-directory", "loregarden-local-state-only"],
)
def test_the_doctor_warns_when_git_ignores_the_declaration_files(
    db_session: Session, tmp_path: Path, gates, rules: str, ignored: bool
):
    """blobert excluded `.loregarden/` whole, so a new instances.yaml could never be
    committed; loregarden ignores only its local state there and passes."""
    repo = _git_init(tmp_path / "repo")
    _declare_both(repo)
    (repo / ".git" / "info" / "exclude").write_text(rules, encoding="utf-8")

    finding = _finding(db_session, _workspace(db_session, str(repo)), repo)

    if ignored:
        assert finding.status is DoctorStatus.WARN
        assert ".loregarden/instances.yaml by .git/info/exclude:1:.loregarden/" in finding.finding
        assert "`.loregarden/*`" in finding.remediation
    else:
        assert finding.status is DoctorStatus.PASS, finding.finding


# ---- lg-carry-product-822 criteria 8 and 9: the doctor on a workspace whose
# ---- repository is missing, and on the empty string that is not a path ------------


def _standing_in_for_loregarden(tmp_path: Path, monkeypatch) -> Path:
    """A throwaway repository standing in for `settings.repo_root`.

    `resolve_repo_path("")` maps the empty string onto `settings.repo_root`,
    which under pytest is the real project checkout. The two tests below are
    about exactly that resolution, so they must not run against it.
    """
    root = _git_init(tmp_path / "loregarden-stand-in")
    monkeypatch.setattr(settings, "repo_root", root)
    return root


def test_the_doctor_fails_a_workspace_whose_repo_path_is_the_empty_string(
    db_session: Session, tmp_path: Path, gates, monkeypatch
):
    """Measured read-only on the live database 2026-12-05: `ws` and `other-tenant`
    are active with repo_path = "", and resolve to loregarden's own root — which
    is a git repository, so today they are reported ready. An empty repo_path is
    not a path, and the finding has to name it rather than pass on it."""
    stand_in = _standing_in_for_loregarden(tmp_path, monkeypatch)
    workspace = _workspace(db_session, "")

    finding = _finding(db_session, workspace, resolve_workspace_root(workspace))

    assert finding.status is DoctorStatus.FAIL, finding.finding
    assert workspace.slug in finding.finding
    assert "repo_path" in f"{finding.finding} {finding.remediation}"
    assert str(stand_in) not in f"{finding.finding} {finding.remediation}"


def test_a_recorded_dot_is_still_a_path_to_the_doctor(
    db_session: Session, tmp_path: Path, gates, monkeypatch
):
    """Only the empty string is refused. loregarden's own recorded "." means its
    own root, and a check that refused every relative path would fail it."""
    _standing_in_for_loregarden(tmp_path, monkeypatch)
    workspace = _workspace(db_session, ".")

    finding = _finding(db_session, workspace, resolve_workspace_root(workspace))

    assert finding.status is not DoctorStatus.FAIL, finding.finding


class _AbsentRepoCheck:
    """A check that reads the repo root and dies on it, as five of tinkercg's did."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def __call__(self, _session, _workspace, _root):
        raise FileNotFoundError(f"No such file or directory: {self.root / 'AGENTS.md'}")


def _only(session: Session, workspace: Workspace, root: Path, check) -> DoctorFinding:
    with patch.dict(CHECKS, {DoctorCheck.WORKSPACE_READINESS: check}):
        (finding,) = run_checks(session, workspace, root, checks=(DoctorCheck.WORKSPACE_READINESS,))
    return finding


def test_a_check_that_raises_on_an_absent_repo_blames_the_missing_repository(
    db_session: Session, tmp_path: Path, gates
):
    """Measured on tinkercg before its repository existed: five of six failures
    were a check raising FileNotFoundError and carrying "This is a bug in the
    check itself, not in the workspace." — which is false, and what an operator
    read five times (finding F-B)."""
    missing = tmp_path / "gone"
    workspace = _workspace(db_session, str(missing))

    finding = _only(db_session, workspace, missing, _AbsentRepoCheck(missing))

    assert finding.status is DoctorStatus.FAIL
    assert str(missing) in finding.finding
    assert "bug in the check itself" not in f"{finding.finding} {finding.remediation}"


def test_a_check_that_is_genuinely_broken_still_reads_as_a_bug_in_the_check(
    db_session: Session, tmp_path: Path, gates
):
    """The repository is there; the check is the problem. The old wording is
    right here, and a change that dropped it would misreport this case instead."""
    repo = _git_init(tmp_path / "repo")
    workspace = _workspace(db_session, str(repo))

    def broken(_session, _workspace, _root):
        raise TypeError("unsupported operand type(s)")

    finding = _only(db_session, workspace, repo, broken)

    assert finding.status is DoctorStatus.FAIL
    assert "bug in the check itself" in finding.remediation


# ---- lg-carry-product-2709 R2: `_capture_owed` answers the same -------------------


def test_a_design_output_carrying_the_new_surface_fields_holds_exactly_as_before(
    db_session: Session, tmp_path: Path, gates
):
    """R2: `workspace_readiness._capture_owed` "still answers the same for every
    stored shape".

    It is the fourth reader of the design record and the one an earlier plan
    pass missed, so it gets its own assertion rather than being assumed to
    follow `missing_ux_answers`. It reads `no_change_reason` and nothing else,
    and a record carrying the mode, the targets and the authority bound is still
    a record that names a surface — so the hold is unchanged.
    """
    repo = _git_init(tmp_path / "repo")
    ticket = _ticket(db_session, _workspace(db_session, str(repo)), done=("ui-design",))
    execute_tool(
        db_session,
        "loregarden_record_ux_answers",
        {
            "ticket_id": ticket.external_id,
            "question": "Which lanes have looked at this ticket in a browser?",
            "action": "Open the lane's captures from the review row",
            "real_data": "4 lanes over 204 recorded visual_qa runs",
            "primary_target": "client/src/pages/Review.tsx",
            "mode": "operate",
            "signature_move": ["the lane strip's severity gradient"],
            "standard_components": ["Button", "Select"],
            "global_system_effect": "scoped_adaptation",
            "global_system_note": "Approved against revision 11; the review page only.",
        },
    )

    assert _hold(db_session, ticket) is True

    reason = _assert_held_once(db_session, ticket, "instances.yaml", "Commit")
    # The Review page's runner is never owed; the new fields do not change that.
    assert "review.yaml" not in reason, reason


@pytest.mark.parametrize("built_surface", [None, object()], ids=["not-amended", "amended"])
def test_capture_owed_gives_the_same_answer_whether_the_record_is_amended(
    db_session: Session, tmp_path: Path, gates, built_surface
):
    """`_capture_owed` reads `no_change_reason` and nothing else, before and after.

    The mutant this kills: `_capture_owed` growing a `built_surface` clause and
    deciding a capture is owed until the record is amended. That hold would land
    at INTAKE, before any stage ran, for a block only the review stage can
    discharge — and the readiness gate cannot tell the operator to go and run a
    stage it is holding.
    """
    repo = _git_init(tmp_path / "repo")
    ticket = _ticket(db_session, _workspace(db_session, str(repo)), done=("ui-design",))

    with patch.object(workspace_readiness, "latest_ux_answers") as answers:
        answers.return_value.no_change_reason = ""
        answers.return_value.built_surface = built_surface
        assert workspace_readiness._capture_owed(db_session, ticket) is True

    with patch.object(workspace_readiness, "latest_ux_answers") as answers:
        answers.return_value.no_change_reason = "Control-plane only; nothing on screen moves"
        answers.return_value.built_surface = built_surface
        assert workspace_readiness._capture_owed(db_session, ticket) is False


# ---- lg-carry-product-2117 AC-4 and AC-10: `_repo_gap` becomes an exhaustive
# ---- consumer of the reason, and the two fallbacks keep their own words ----------


def test_the_doctors_two_fallbacks_still_read_differently(
    db_session: Session, tmp_path: Path, gates, monkeypatch
):
    """AC-4 on the doctor's channel. `_repo_gap` already distinguished the two
    fallbacks in prose; re-typing it over `WorkspaceRootReason` must not collapse
    them.

    Weakness this kills: a `match` whose two fallback arms share one
    `ReadinessGap` is total and type-checks clean. The empty-string finding must
    name the slug and `repo_path` and NOT the resolved stand-in root; the
    missing-root finding must name the path it looked at.
    """
    stand_in = _standing_in_for_loregarden(tmp_path, monkeypatch)
    missing = tmp_path / "gone"

    empty_ws = _workspace(db_session, "")
    empty = _finding(db_session, empty_ws, resolve_workspace_root(empty_ws))
    absent = _finding(db_session, _workspace(db_session, str(missing)), missing)

    assert empty.status is DoctorStatus.FAIL, empty.finding
    assert absent.status is DoctorStatus.FAIL, absent.finding
    assert empty.finding != absent.finding
    assert str(stand_in) not in f"{empty.finding} {empty.remediation}"
    assert str(missing) in absent.finding


def test_the_doctor_passes_a_workspace_whose_root_is_an_ordinary_repository(
    db_session: Session, tmp_path: Path, gates, monkeypatch
):
    """The ORDINARY arm of the same match, pinned so an exhaustive consumer that
    returns a gap for every member cannot pass the two fallback tests alone."""
    _standing_in_for_loregarden(tmp_path, monkeypatch)
    repo = _git_init(tmp_path / "repo")
    _declare_both(repo)

    finding = _finding(db_session, _workspace(db_session, str(repo)), repo)

    assert finding.status is DoctorStatus.PASS, finding.finding


# ---- lg-intervention-guards-3027: a hold whose gap is gone is reported -------------


def test_a_hold_whose_gap_closes_is_reported_until_the_ticket_is_resumed(
    db_session: Session, tmp_path: Path, gates
):
    """Held by the real writer for a missing instance; the file is then committed.

    Nothing re-asks once the gap closes, so the ticket waits on a card whose fix
    is already in. lg-work-model-2925 and lg-reference-sources-1912 sat there for
    a review.yaml the check no longer owes.
    """
    repo = _git_init(tmp_path / "repo")
    ticket = _ticket(db_session, _workspace(db_session, str(repo)), done=("ui-design",))
    with patch.object(workspace_readiness, "latest_ux_answers") as answers:
        answers.return_value.no_change_reason = ""
        assert _hold(db_session, ticket) is True

        assert stale_workspace_holds(db_session) == [], "the gap is real while it stands"

        _declare_instance(repo)
        _declare_capture_runner(repo)
        (violation,) = stale_workspace_holds(db_session)

    assert violation.ticket_id == ticket.id
    assert ticket.external_id in violation.detail


def test_a_block_that_is_not_a_workspace_hold_is_not_reported(
    db_session: Session, tmp_path: Path, gates
):
    repo = _git_init(tmp_path / "repo")
    _declare_instance(repo)
    ticket = _ticket(db_session, _workspace(db_session, str(repo)))
    ticket.state = TicketState.BLOCKED
    ticket.block_kind = BlockKind.HUMAN_ACTION
    ticket.blocking_issues = "Workspace keys need rotating before this can ship."
    db_session.add(ticket)
    db_session.commit()

    assert stale_workspace_holds(db_session) == []


def _held_then_declared(session: Session, tmp_path: Path) -> Ticket:
    """A ticket the real writer held for a missing instance file, which then arrives."""
    repo = _git_init(tmp_path / "repo")
    ticket = _ticket(session, _workspace(session, str(repo)), done=("ui-design",))
    assert _hold(session, ticket) is True
    assert _cards(session, ticket)[0].status is ApprovalStatus.PENDING
    _declare_instance(repo)
    _declare_capture_runner(repo)
    return ticket


@pytest.fixture(name="surface_named")
def surface_named_fixture():
    with patch.object(workspace_readiness, "latest_ux_answers") as answers:
        answers.return_value.no_change_reason = ""
        yield


@pytest.fixture(name="scheduled")
def scheduled_fixture():
    """The drives a repair would start, recorded instead of run."""
    with patch.object(workspace_hold_invariant, "schedule_interrupted_resumes") as schedule:
        yield schedule


def test_a_hold_whose_gap_closes_resumes_the_drive_it_interrupted(
    db_session: Session, tmp_path: Path, gates, surface_named, scheduled
):
    """lmkr-muse-build-93, 2026-12-23: its file landed three minutes after the hold."""
    ticket = _held_then_declared(db_session, tmp_path)

    check = run_invariant(db_session, WORKSPACE_HOLDS_NAME_A_LIVE_GAP)

    assert (check.found, check.repaired) == (1, 1)
    db_session.refresh(ticket)
    assert ticket.state is TicketState.IN_PROGRESS
    assert ticket.blocking_issues == ""
    (card,) = _cards(db_session, ticket)
    db_session.refresh(card)
    assert card.status is not ApprovalStatus.PENDING
    (requests,) = scheduled.call_args.args
    assert [request.ticket_id for request in requests] == [ticket.id]
    assert run_invariant(db_session, WORKSPACE_HOLDS_NAME_A_LIVE_GAP).found == 0


def test_a_held_ticket_whose_drive_a_person_cancelled_is_left_blocked(
    db_session: Session, tmp_path: Path, gates, surface_named, scheduled
):
    ticket = _held_then_declared(db_session, tmp_path)
    run = db_session.exec(
        select(OrchestrationRun).where(OrchestrationRun.ticket_id == ticket.id)
    ).one()
    run.cancel_requested_at = utcnow()
    db_session.add(run)
    db_session.commit()

    assert run_invariant(db_session, WORKSPACE_HOLDS_NAME_A_LIVE_GAP).found == 0

    db_session.refresh(ticket)
    assert ticket.state is TicketState.BLOCKED
    scheduled.assert_not_called()


def test_the_stale_hold_invariant_is_registered_with_its_repair():
    assert WORKSPACE_HOLDS_NAME_A_LIVE_GAP in INVARIANTS
    assert WORKSPACE_HOLDS_NAME_A_LIVE_GAP.repair is not None


# ---- lg-workflow-integrity-3261: a stage dispatched again into a missing repo ------


def _failed_on_missing_repo(session: Session, ticket: Ticket, missing: Path) -> None:
    session.add(
        AgentRun(
            run_code=f"run_{uuid4().hex[:6]}",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="planner",
            skill_name="plan",
            stage_key=ticket.workflow_stage_key,
            status=RunStatus.FAILED,
            command="",
            stdout="",
            stderr=f"{WORKSPACE_MISSING_PREFIX}{missing}",
        )
    )
    session.commit()


def test_a_stage_dispatched_again_into_a_missing_repo_is_reported(
    db_session: Session, tmp_path: Path
):
    """The 29-run shape, as tin-slice-card-51 left it: one failed run is the race
    the hold cannot close; a second on the same stage went past the hold."""
    missing = tmp_path / "gone"
    ticket = _ticket(db_session, _workspace(db_session, str(missing)))
    _failed_on_missing_repo(db_session, ticket, missing)
    assert redispatched_into_missing_repos(db_session) == []

    _failed_on_missing_repo(db_session, ticket, missing)
    (violation,) = redispatched_into_missing_repos(db_session)

    assert violation.ticket_id == ticket.id
    assert str(missing) in violation.detail
    assert "2 times" in violation.detail


def test_a_closed_ticket_with_old_missing_repo_runs_is_not_reported(
    db_session: Session, tmp_path: Path
):
    missing = tmp_path / "gone"
    ticket = _ticket(db_session, _workspace(db_session, str(missing)))
    _failed_on_missing_repo(db_session, ticket, missing)
    _failed_on_missing_repo(db_session, ticket, missing)
    ticket.state = TicketState.DONE
    db_session.add(ticket)
    db_session.commit()

    assert redispatched_into_missing_repos(db_session) == []


def test_the_missing_repo_redispatch_invariant_is_registered_report_only():
    assert NO_STAGE_IS_REDISPATCHED_INTO_A_MISSING_REPO in INVARIANTS
    assert NO_STAGE_IS_REDISPATCHED_INTO_A_MISSING_REPO.repair is None
