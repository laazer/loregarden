"""Capture-runner readiness, environment fault, identification, and repair.

lg-carry-product-3491. A workspace that can launch but cannot photograph used
to pass every check that only asked about instance templates, then burn review
reroutes on a `not_captured` no rework round could fix. These tests pin the
other half: `client/package.json` (or root `package.json`) `scripts.visual-qa`
plus the entry file that script names, read from the same copy order as
`.loregarden/instances.yaml`.

`.loregarden/review.yaml` is the Review page launcher and is never the capture
declaration. New symbols that repair needs are reached as module attributes so
this module still collects while the implementation is red.
"""

from __future__ import annotations

import json
import os
import subprocess
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    Artifact,
    ArtifactKind,
    BlockKind,
    DoctorCheck,
    DoctorStatus,
    InvariantReentry,
    ParallelAgentSpec,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
    Worktree,
)
from loregarden.models.domain.artifact_kind_enums import ReworkArtifactKind
from loregarden.models.domain.review_surface_enums import VisualReviewSurface
from loregarden.services import workspace_hold_invariant as workspace_hold_invariant_module
from loregarden.services import workspace_readiness
from loregarden.services.doctor import run_checks
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.invariants import run_invariant
from loregarden.services.orchestration_profile import GatesConfig, OrchestrationProfile
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.services.rework_feedback import record_rework_feedback, rework_reroute_count
from loregarden.services.visual_qa_result import (
    missing_visual_qa_result,
    visual_qa_environment_fault,
    workspace_declarations,
)
from loregarden.services.workflow_state import initial_stages_json
from loregarden.testing.factories import make_agent_run, make_orchestration_run
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.test_visual_qa_lane_holds import (
    REVIEW,
    _members,
    _reconcile_review,
    _record_not_captured,
    ticket_fixture,  # noqa: F401 - lane fixture these cases reuse
)
from tests.test_workspace_readiness import _hold

pytestmark = pytest.mark.workspace_preflight

RUNNER_TOKEN = "client/package.json scripts.visual-qa"
ENTRY_TOKEN = "client/scripts/visual-qa.mjs"
D1_FIX = "Commit a visual-qa npm script in client/package.json or package.json"
INSTANCES_YAML = """
version: 1
templates:
  - name: web
    kind: server
    command: ["python3", "-m", "http.server", "{port}"]
"""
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
#: Live lmkr-muse-build-93 `not_captured.missing` (artifact 872151e3), trimmed.
LIVE_93_MISSING = [
    "No browser/screenshot capture tool available in this run: no Playwright installed "
    "under client/ (npm ls playwright reports empty, no node_modules/.bin/playwright), "
    'no client/package.json "visual-qa" npm script, and no browser-automation MCP tool '
    "attached to this session (ToolSearch for browser/screenshot/playwright/puppeteer "
    "returns none)"
]
#: Live lmkr-deployment-primitives-159 near miss: a launch PATH/venv fault, not a
#: missing runner. The exemption must not key on this prose.
LIVE_159_MISSING = [
    "loremaker/api server instance: the launch_instance harness for template "
    "loremaker/api resolved the worktree's Django process against "
    "/Users/jacobbrandt/workspace/loregarden/server/.venv (the control-plane repo's "
    "own venv, Python 3.11) instead of this worktree's own venv"
]
KNOWN_DECLARATION_CONSUMERS = {
    "server/loregarden/services/workspace_readiness.py",
    "server/loregarden/services/visual_qa_result.py",
}


def _git(path: Path, *args: str) -> None:
    result = subprocess.run(["git", *args], cwd=path, check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def _git_init(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "user.name", "Test")
    (path / "seed.txt").write_text("seed\n", encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "seed")
    return path


def _declare_instance(repo: Path) -> None:
    (repo / ".loregarden").mkdir(exist_ok=True)
    (repo / ".loregarden" / "instances.yaml").write_text(
        textwrap.dedent(INSTANCES_YAML), encoding="utf-8"
    )


def _declare_review_yaml(repo: Path) -> None:
    (repo / ".loregarden").mkdir(exist_ok=True)
    (repo / ".loregarden" / "review.yaml").write_text(
        json.dumps({"launch": {"command": ["npm", "run", "dev"]}}), encoding="utf-8"
    )


def _declare_capture_runner(
    repo: Path,
    *,
    package: str = "client",
    script: str = "node scripts/visual-qa.mjs",
    write_entry: bool = True,
) -> Path:
    """Commit the loregarden / lmkr-muse-build-172 runner contract on ``repo``."""
    package_dir = repo if package == "." else repo / package
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "package.json").write_text(
        json.dumps({"name": "fixture", "scripts": {"visual-qa": script}}),
        encoding="utf-8",
    )
    entry = package_dir / "scripts" / "visual-qa.mjs"
    if write_entry:
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text("console.log('visual-qa')\n", encoding="utf-8")
    return entry


def _profile() -> OrchestrationProfile:
    return OrchestrationProfile(slug="t", gates=GatesConfig(commands=[]))


@pytest.fixture(name="gates")
def gates_fixture():
    with patch.object(
        workspace_readiness, "resolve_orchestration_profile", return_value=_profile()
    ):
        yield


def _workspace(session: Session, repo_path: str) -> Workspace:
    template = WorkflowTemplate(
        slug=f"cap-{uuid4()}",
        name="Capture",
        stages_json=json.dumps([stage.model_dump(mode="json") for stage in STAGES]),
        transitions_json="[]",
    )
    session.add(template)
    session.commit()
    workspace = Workspace(
        slug=f"cap-{uuid4().hex[:8]}",
        name="Capture",
        repo_path=repo_path,
        workflow_template_id=template.id,
    )
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


def _ticket(
    session: Session,
    workspace: Workspace,
    *,
    done: tuple[str, ...] = (),
    stage: str = "ui-design",
    state: TicketState = TicketState.IN_PROGRESS,
) -> Ticket:
    ticket = Ticket(
        external_id=f"cap-{uuid4().hex[:8]}",
        workspace_id=workspace.id,
        title="A ticket",
        state=state,
        workflow_stage_key=stage,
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
            current_stage_key=stage,
            stages_json=json.dumps(statuses),
        )
    )
    session.commit()
    return ticket


def _name_a_surface(session: Session, ticket: Ticket) -> None:
    execute_tool(
        session,
        "loregarden_record_ux_answers",
        {
            "ticket_id": ticket.external_id,
            "question": "What is this workspace missing before a visual review can run?",
            "action": "Commit the named missing piece",
            "real_data": "4 lanes over 204 recorded visual_qa runs",
            "primary_target": "client/src/pages/Review.tsx",
            "mode": "operate",
            "signature_move": ["the hold names the missing half"],
            "standard_components": ["Button"],
            "global_system_effect": "scoped_adaptation",
            "global_system_note": "capture-runner readiness fixture",
        },
    )


def _hold_reason(session: Session, ticket: Ticket) -> str:
    session.refresh(ticket)
    cards = list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == ticket.id, Approval.kind == ApprovalKind.HUMAN_ACTION
            )
        ).all()
    )
    return f"{ticket.blocking_issues}\n" + "\n".join(
        f"{card.title}\n{card.impact}" for card in cards
    )


def _doctor(session: Session, workspace: Workspace, root: Path):
    (finding,) = run_checks(session, workspace, root, checks=(DoctorCheck.WORKSPACE_READINESS,))
    return finding


def _missing(session: Session, workspace: Workspace, ticket: Ticket | None) -> list[str]:
    _declared, missing = workspace_declarations(session, workspace, ticket)
    return missing


def _identify(session: Session) -> list[Ticket]:
    query = workspace_hold_invariant_module.tickets_that_spent_review_reroutes_on_undeclared_capture
    return list(query(session))


def _repair_invariant():
    return workspace_hold_invariant_module.SPENT_REVIEW_REROUTES_ON_A_MISSING_CAPTURE_RUNNER


def _charge_review(session: Session, ticket: Ticket, *, title: str | None = None) -> None:
    record_rework_feedback(
        session,
        ticket,
        target_stage=REVIEW,
        from_stage=REVIEW,
        context="visual QA recorded not_captured",
    )
    if title is None:
        return
    row = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id)
        .where(Artifact.kind == ReworkArtifactKind.FEEDBACK)
        .order_by(Artifact.created_at.desc())
    ).first()
    assert row is not None
    row.title = title
    session.add(row)
    session.commit()


def _templates_only_ready_ticket(
    session: Session, tmp_path: Path
) -> tuple[Workspace, Ticket, Path]:
    repo = _git_init(tmp_path / "repo")
    _declare_instance(repo)
    workspace = _workspace(session, str(repo))
    ticket = _ticket(session, workspace, done=("ui-design",), stage="implement")
    _name_a_surface(session, ticket)
    return workspace, ticket, repo


# ---- R1: declaration contract -------------------------------------------------------


def test_loregarden_shaped_client_script_and_entry_declare_capture(
    db_session: Session, tmp_path: Path
):
    """R1: the live loregarden shape — `node scripts/visual-qa.mjs` plus the entry."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    _declare_capture_runner(repo)

    declared, missing = workspace_declarations(db_session, _workspace(db_session, str(repo)), None)

    assert missing == []
    assert any("visual-qa" in item for item in declared), declared
    assert any("instances.yaml" in item for item in declared), declared


def test_templates_without_a_capture_runner_are_missing_the_runner_token(
    db_session: Session, tmp_path: Path
):
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)

    missing = _missing(db_session, _workspace(db_session, str(repo)), None)

    assert RUNNER_TOKEN in missing, missing
    assert ".loregarden/review.yaml" not in missing


def test_review_yaml_alone_does_not_declare_capture(db_session: Session, tmp_path: Path):
    """A test that builds review.yaml and calls it the runner would pin the wrong file."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    _declare_review_yaml(repo)

    missing = _missing(db_session, _workspace(db_session, str(repo)), None)

    assert RUNNER_TOKEN in missing, missing


def test_root_package_json_declares_capture_when_client_does_not(
    db_session: Session, tmp_path: Path
):
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    _declare_capture_runner(repo, package=".", script="node scripts/visual-qa.mjs")

    declared, missing = workspace_declarations(db_session, _workspace(db_session, str(repo)), None)
    assert missing == []
    assert any("visual-qa" in item for item in declared), declared


def test_client_package_json_wins_when_both_declare_the_script(db_session: Session, tmp_path: Path):
    """Kills the mutant that reads the root script while client/package.json exists."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    _declare_capture_runner(repo, package=".", script="node scripts/visual-qa.mjs")
    _declare_capture_runner(
        repo, package="client", script="node scripts/missing-client.mjs", write_entry=False
    )

    missing = _missing(db_session, _workspace(db_session, str(repo)), None)

    assert missing, "client script names a missing entry, so capture is undeclared"
    assert any("missing-client.mjs" in item for item in missing), missing


def test_a_script_whose_entry_file_is_absent_names_that_entry(db_session: Session, tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    _declare_capture_runner(repo, write_entry=False)

    missing = _missing(db_session, _workspace(db_session, str(repo)), None)

    assert any(ENTRY_TOKEN in item or "visual-qa.mjs" in item for item in missing), missing


def test_an_empty_visual_qa_script_does_not_declare_capture(db_session: Session, tmp_path: Path):
    """Kills the mutant that treats any scripts.visual-qa key as a declaration."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    (repo / "client").mkdir()
    (repo / "client" / "package.json").write_text(
        json.dumps({"scripts": {"visual-qa": ""}}), encoding="utf-8"
    )

    missing = _missing(db_session, _workspace(db_session, str(repo)), None)

    assert RUNNER_TOKEN in missing, missing


def test_a_whitespace_visual_qa_script_does_not_declare_capture(
    db_session: Session, tmp_path: Path
):
    """Kills the mutant that treats a blank script body as a declaration."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    (repo / "client").mkdir()
    (repo / "client" / "package.json").write_text(
        json.dumps({"scripts": {"visual-qa": "   "}}), encoding="utf-8"
    )

    missing = _missing(db_session, _workspace(db_session, str(repo)), None)

    assert RUNNER_TOKEN in missing, missing


def test_a_non_string_visual_qa_script_does_not_declare_capture(
    db_session: Session, tmp_path: Path
):
    """Kills the mutant that accepts any truthy scripts.visual-qa value."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    (repo / "client").mkdir()
    (repo / "client" / "package.json").write_text(
        json.dumps({"scripts": {"visual-qa": ["node", "scripts/visual-qa.mjs"]}}),
        encoding="utf-8",
    )
    (repo / "client" / "scripts").mkdir()
    (repo / "client" / "scripts" / "visual-qa.mjs").write_text("ok\n", encoding="utf-8")

    missing = _missing(db_session, _workspace(db_session, str(repo)), None)

    assert RUNNER_TOKEN in missing, missing


def test_client_entry_is_resolved_against_the_client_directory(db_session: Session, tmp_path: Path):
    """Kills the mutant that resolves a client script against the repo root."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    (repo / "client").mkdir()
    (repo / "client" / "package.json").write_text(
        json.dumps({"scripts": {"visual-qa": "node scripts/visual-qa.mjs"}}),
        encoding="utf-8",
    )
    (repo / "scripts").mkdir()
    (repo / "scripts" / "visual-qa.mjs").write_text("ok\n", encoding="utf-8")

    missing = _missing(db_session, _workspace(db_session, str(repo)), None)

    assert missing, missing
    assert any("visual-qa" in item for item in missing), missing


def test_client_package_json_without_the_script_falls_through_to_root(
    db_session: Session, tmp_path: Path
):
    """Root declares only when client/package.json does not declare the script."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    (repo / "client").mkdir()
    (repo / "client" / "package.json").write_text(
        json.dumps({"scripts": {"dev": "vite"}}), encoding="utf-8"
    )
    _declare_capture_runner(repo, package=".", script="node scripts/visual-qa.mjs")

    declared, missing = workspace_declarations(db_session, _workspace(db_session, str(repo)), None)

    assert missing == []
    assert any("visual-qa" in item for item in declared), declared


def test_readiness_does_not_execute_the_capture_runner(db_session: Session, tmp_path: Path):
    """R1: declaration is a file read. A runner that would write a sentinel must not run."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    _declare_capture_runner(repo)
    sentinel = repo / "client" / "scripts" / "ran"
    (repo / "client" / "scripts" / "visual-qa.mjs").write_text(
        "import { writeFileSync } from 'node:fs';\nwriteFileSync('scripts/ran', '1');\n",
        encoding="utf-8",
    )

    declared, missing = workspace_declarations(db_session, _workspace(db_session, str(repo)), None)

    assert missing == []
    assert any("visual-qa" in item for item in declared), declared
    assert not sentinel.exists()


def test_script_flags_are_skipped_when_naming_the_entry(db_session: Session, tmp_path: Path):
    """R1: skip tokens that start with `-`; the last path-like token is the entry."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    _declare_capture_runner(repo, script="node --experimental-vm-modules scripts/visual-qa.mjs")

    declared, missing = workspace_declarations(db_session, _workspace(db_session, str(repo)), None)

    assert missing == []
    assert any("visual-qa" in item for item in declared), declared


def test_playwright_test_names_no_entry_file_and_does_not_declare_capture(
    db_session: Session, tmp_path: Path
):
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    client = repo / "client"
    client.mkdir()
    (client / "package.json").write_text(
        json.dumps({"scripts": {"visual-qa": "playwright test"}}), encoding="utf-8"
    )

    missing = _missing(db_session, _workspace(db_session, str(repo)), None)

    assert RUNNER_TOKEN in missing, missing


def test_a_nested_frontend_package_json_is_not_walked(db_session: Session, tmp_path: Path):
    """Blobert's asset_generation/web/frontend/package.json is the wrong path."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    nested = repo / "asset_generation" / "web" / "frontend"
    nested.mkdir(parents=True)
    (nested / "package.json").write_text(
        json.dumps({"scripts": {"visual-qa": "node scripts/visual-qa.mjs"}}),
        encoding="utf-8",
    )
    (nested / "scripts").mkdir()
    (nested / "scripts" / "visual-qa.mjs").write_text("ok\n", encoding="utf-8")

    missing = _missing(db_session, _workspace(db_session, str(repo)), None)

    assert RUNNER_TOKEN in missing, missing


def test_unreadable_package_json_is_undeclared_and_does_not_raise(
    db_session: Session, tmp_path: Path
):
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    (repo / "client").mkdir()
    (repo / "client" / "package.json").write_text("{", encoding="utf-8")

    missing = _missing(db_session, _workspace(db_session, str(repo)), None)

    assert RUNNER_TOKEN in missing, missing


def test_capture_yaml_and_agent_brief_prose_are_not_the_declaration(
    db_session: Session, tmp_path: Path
):
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    (repo / ".loregarden" / "capture.yaml").write_text("runner: visual-qa\n", encoding="utf-8")
    brief = repo / "agent_context" / "agents" / "misc_agents"
    brief.mkdir(parents=True)
    (brief / "visual_qa_v1.md").write_text("run npm run visual-qa\n", encoding="utf-8")

    missing = _missing(db_session, _workspace(db_session, str(repo)), None)

    assert RUNNER_TOKEN in missing, missing


def test_script_and_entry_must_come_from_the_same_copy(
    db_session: Session, git_repo: Path, tmp_path: Path
):
    """Kills the mutant that mixes a worktree script with a primary entry file."""
    _declare_instance(git_repo)
    worktree = tmp_path / "ticket-tree"
    _git(git_repo, "worktree", "add", "-q", "-b", "ticket/mix", str(worktree))
    _declare_instance(worktree)
    _declare_capture_runner(worktree, write_entry=False)
    _declare_capture_runner(git_repo, write_entry=True)
    (git_repo / "client" / "package.json").unlink()
    workspace = _workspace(db_session, str(git_repo))
    ticket = _ticket(db_session, workspace)
    run = make_agent_run(db_session, workspace_id=workspace.id, ticket_id=ticket.id)
    db_session.add(
        Worktree(
            workspace_id=workspace.id,
            agent_run_id=run.id,
            ticket_id=ticket.id,
            worktree_path=str(worktree),
            branch="ticket/mix",
        )
    )
    db_session.commit()

    missing = _missing(db_session, workspace, ticket)

    assert missing, missing
    assert any("visual-qa" in item for item in missing), missing


def test_an_entry_file_outside_the_copy_does_not_declare_capture(
    db_session: Session, tmp_path: Path
):
    """AC1: capture is declared only when the named entry exists on that same copy."""
    outside = tmp_path / "outside.mjs"
    outside.write_text("ok\n", encoding="utf-8")
    scripts = (
        f"node {outside.resolve()}",
        "node ../../outside.mjs",
    )
    for script in scripts:
        repo = tmp_path / f"repo-{uuid4().hex[:6]}"
        repo.mkdir()
        _declare_instance(repo)
        client = repo / "client"
        client.mkdir()
        (client / "package.json").write_text(
            json.dumps({"scripts": {"visual-qa": script}}), encoding="utf-8"
        )

        declared, missing = workspace_declarations(
            db_session, _workspace(db_session, str(repo)), None
        )

        assert missing, f"{script!r} named {outside} which is not on this copy"
        assert not any("visual-qa" in item for item in declared), declared


# ---- R3 / AC6: readiness hold -------------------------------------------------------


def test_templates_without_a_capture_runner_hold_after_design_names_a_surface(
    db_session: Session, tmp_path: Path, gates
):
    """AC6 / R3: templates exist, runner does not, design named a surface."""
    workspace, ticket, _repo = _templates_only_ready_ticket(db_session, tmp_path)

    assert _hold(db_session, ticket) is True

    db_session.refresh(ticket)
    reason = _hold_reason(db_session, ticket)
    assert ticket.state is TicketState.BLOCKED
    assert ticket.block_kind is BlockKind.HUMAN_ACTION
    assert workspace.slug in reason, reason
    assert RUNNER_TOKEN in reason, reason
    assert "nothing to photograph" in reason, reason
    assert "nothing to launch" not in reason, reason
    assert D1_FIX in reason, reason
    assert "review.yaml" not in reason, reason
    assert reason.startswith(f"Workspace {workspace.slug} needs ") or (
        f"Workspace {workspace.slug} needs " in reason
    ), reason
    assert "Fix these and the ticket resumes by itself" in reason, reason


def test_both_halves_declared_do_not_hold_after_design_names_a_surface(
    db_session: Session, tmp_path: Path, gates
):
    repo = _git_init(tmp_path / "repo")
    _declare_instance(repo)
    _declare_capture_runner(repo)
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, done=("ui-design",), stage="implement")
    _name_a_surface(db_session, ticket)

    declared, missing = workspace_declarations(db_session, workspace, ticket)
    assert missing == []
    assert any("visual-qa" in item for item in declared), declared
    assert _hold(db_session, ticket) is False


def test_a_no_change_reason_ticket_is_not_held_for_a_missing_runner(
    db_session: Session, tmp_path: Path, gates
):
    repo = _git_init(tmp_path / "repo")
    _declare_instance(repo)
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, done=("ui-design",), stage="implement")
    execute_tool(
        db_session,
        "loregarden_record_ux_answers",
        {"ticket_id": ticket.external_id, "no_change_reason": "Adds a server-side validator only"},
    )

    assert _hold(db_session, ticket) is False


def test_an_undecided_ticket_with_templates_and_no_runner_is_not_held(
    db_session: Session, tmp_path: Path, gates
):
    """Keeps test_an_undecided_ticket_is_not_held_on_declarations' timing."""
    repo = _git_init(tmp_path / "repo")
    _declare_instance(repo)
    ticket = _ticket(db_session, _workspace(db_session, str(repo)))

    assert _hold(db_session, ticket) is False


def test_a_missing_template_keeps_launch_wording(db_session: Session, tmp_path: Path, gates):
    repo = _git_init(tmp_path / "repo")
    _declare_capture_runner(repo)
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, done=("ui-design",), stage="implement")
    _name_a_surface(db_session, ticket)

    assert _hold(db_session, ticket) is True
    reason = _hold_reason(db_session, ticket)
    assert "nothing to launch" in reason, reason
    assert ".loregarden/instances.yaml" in reason, reason
    assert "photograph" not in reason, reason


def test_both_halves_missing_names_launch_or_photograph(db_session: Session, tmp_path: Path, gates):
    repo = _git_init(tmp_path / "repo")
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, done=("ui-design",), stage="implement")
    _name_a_surface(db_session, ticket)

    assert _hold(db_session, ticket) is True
    reason = _hold_reason(db_session, ticket)
    assert ".loregarden/instances.yaml" in reason, reason
    assert RUNNER_TOKEN in reason, reason
    assert "launch or photograph" in reason, reason


def test_the_doctor_warns_when_the_primary_has_templates_and_no_runner(
    db_session: Session, tmp_path: Path, gates
):
    repo = _git_init(tmp_path / "repo")
    _declare_instance(repo)
    workspace = _workspace(db_session, str(repo))

    finding = _doctor(db_session, workspace, repo)

    assert finding.status is DoctorStatus.WARN, finding.finding
    assert RUNNER_TOKEN in finding.finding, finding.finding
    assert "nothing to photograph" in finding.finding, finding.finding
    assert D1_FIX in finding.remediation, finding.remediation
    assert "review.yaml" not in finding.finding


def test_the_doctor_passes_when_the_primary_declares_both_halves(
    db_session: Session, tmp_path: Path, gates
):
    repo = _git_init(tmp_path / "repo")
    _declare_instance(repo)
    _declare_capture_runner(repo)

    workspace = _workspace(db_session, str(repo))
    declared, missing = workspace_declarations(db_session, workspace, None)
    finding = _doctor(db_session, workspace, repo)

    assert missing == []
    assert any("visual-qa" in item for item in declared), declared
    assert finding.status is DoctorStatus.PASS, finding.finding


# ---- R4 / AC6: environment fault ----------------------------------------------------


def _declare_runner_on_lane_ticket(session: Session, ticket: Ticket) -> None:
    workspace = session.get(Workspace, ticket.workspace_id)
    _declare_capture_runner(Path(workspace.repo_path))


def test_server_confirmed_missing_runner_not_captured_does_not_spend_review_reroute_budget(
    db_session: Session, ticket: Ticket
):
    """AC6 / R4: live 93 prose; the server re-read finds the runner missing."""
    _record_not_captured(db_session, ticket, LIVE_93_MISSING)

    ok, _ = _reconcile_review(db_session, ticket, _members(db_session, ticket))

    db_session.refresh(ticket)
    fault = visual_qa_environment_fault(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)
    assert ok is False
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0
    assert ticket.state is TicketState.BLOCKED
    assert ticket.block_kind is BlockKind.HUMAN_ACTION
    assert "nothing to photograph" in fault, fault
    assert "nothing to launch" not in fault, fault
    assert RUNNER_TOKEN in fault, fault
    assert "Playwright" not in fault, "the fault names the server re-read, not the lane prose"


def test_unconfirmed_not_captured_still_charges_review_reroute_budget(
    db_session: Session, ticket: Ticket
):
    """AC6 / R4: the runner is present, so the non-capture is the lane's rework."""
    _declare_runner_on_lane_ticket(db_session, ticket)
    _record_not_captured(db_session, ticket, LIVE_93_MISSING)

    ok, _ = _reconcile_review(db_session, ticket, _members(db_session, ticket))

    db_session.refresh(ticket)
    assert ok is True
    assert ticket.state is not TicketState.BLOCKED
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1
    assert visual_qa_environment_fault(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID) == ""


def test_magic_words_in_the_lane_missing_list_do_not_exempt_when_the_runner_is_present(
    db_session: Session, ticket: Ticket
):
    """Kills the mutant that keys the exemption on the lane's free-text missing list."""
    _declare_runner_on_lane_ticket(db_session, ticket)
    _record_not_captured(db_session, ticket, [RUNNER_TOKEN, ".loregarden/instances.yaml"])

    assert visual_qa_environment_fault(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID) == ""


def test_a_launch_fault_prose_record_is_not_treated_as_a_missing_runner(
    db_session: Session, ticket: Ticket
):
    """Near miss from live 159: launch PATH/venv, runner present, not this defect."""
    _declare_runner_on_lane_ticket(db_session, ticket)
    _record_not_captured(db_session, ticket, LIVE_159_MISSING)

    fault = visual_qa_environment_fault(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert "visual-qa" not in fault
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0


def _surface_ticket(session: Session, repo: Path, surface: VisualReviewSurface) -> Ticket:
    stages = [
        WorkflowStageDef(
            key=REVIEW,
            name="Visual review",
            order=1,
            agent_id=VISUAL_QA_AGENT_ID,
            review_surface=surface,
        ),
        WorkflowStageDef(key="done", name="Done", order=2, terminal=True),
    ]
    template = WorkflowTemplate(
        slug=f"asset-{uuid4()}",
        name="Asset",
        stages_json=json.dumps([stage.model_dump(mode="json") for stage in stages]),
        transitions_json="[]",
    )
    session.add(template)
    session.commit()
    workspace = Workspace(
        slug=f"asset-{uuid4().hex[:8]}",
        name="Asset",
        repo_path=str(repo),
        workflow_template_id=template.id,
    )
    session.add(workspace)
    session.commit()
    ticket = Ticket(
        external_id=f"asset-{uuid4().hex[:8]}",
        workspace_id=workspace.id,
        title="Sprites",
        state=TicketState.IN_PROGRESS,
        workflow_stage_key=REVIEW,
        workflow_stage_status=StageStatus.RUNNING,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=REVIEW,
            stages_json=initial_stages_json(stages),
        )
    )
    session.commit()
    return ticket


def test_a_rendered_asset_surface_stands_aside_when_the_browser_runner_is_missing(
    db_session: Session, tmp_path: Path
):
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    ticket = _surface_ticket(db_session, repo, VisualReviewSurface.RENDERED_ASSET)
    workspace = db_session.get(Workspace, ticket.workspace_id)
    execute_tool(
        db_session,
        "loregarden_record_visual_qa_result",
        {
            "ticket_id": ticket.external_id,
            "workspace_slug": workspace.slug,
            "surface": "rendered_asset",
            "instance_template": "",
            "outcome": "not_captured",
            "viewports": [],
            "reference": None,
            "implementation": None,
            "fidelity": "not_claimed",
            "compared_regions": [],
            "severities": [],
            "accepted_differences": [],
            "console_errors": [],
            "baseline": None,
            "decided_copy_compared": [],
            "accepted_limits": [],
            "holds": [],
            "evidence_capture_ids": [],
            "not_captured": {"workspace_slug": workspace.slug, "missing": LIVE_93_MISSING},
        },
    )

    assert visual_qa_environment_fault(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID) == ""


def test_a_terminal_surface_stands_aside_when_the_browser_runner_is_missing(
    db_session: Session, tmp_path: Path
):
    """Same stand-aside as rendered_asset: a missing browser runner is not why this lane looked."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    ticket = _surface_ticket(db_session, repo, VisualReviewSurface.TERMINAL)
    workspace = db_session.get(Workspace, ticket.workspace_id)
    execute_tool(
        db_session,
        "loregarden_record_visual_qa_result",
        {
            "ticket_id": ticket.external_id,
            "workspace_slug": workspace.slug,
            "surface": "terminal",
            "instance_template": "",
            "outcome": "not_captured",
            "viewports": [],
            "reference": None,
            "implementation": None,
            "fidelity": "not_claimed",
            "compared_regions": [],
            "severities": [],
            "accepted_differences": [],
            "console_errors": [],
            "baseline": None,
            "decided_copy_compared": [],
            "accepted_limits": [],
            "holds": [],
            "evidence_capture_ids": [],
            "not_captured": {"workspace_slug": workspace.slug, "missing": LIVE_93_MISSING},
        },
    )

    assert visual_qa_environment_fault(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID) == ""


# ---- R2 / AC8: one reader, every consumer -------------------------------------------


def test_workspace_declarations_consumers_are_the_census():
    """AC8: a new caller left on the template-only reading fails this census."""
    found: set[str] = set()
    root = OWN_CHECKOUT_ROOT / "server" / "loregarden"
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "workspace_declarations" not in text:
            continue
        if path.name == "visual_qa_result.py" and "def workspace_declarations" in text:
            # The definition lives here; callers in this file still count.
            if text.count("workspace_declarations(") <= 1:
                continue
        if "workspace_declarations(" in text:
            found.add(str(path.relative_to(OWN_CHECKOUT_ROOT)))
    assert found == KNOWN_DECLARATION_CONSUMERS, found


def test_the_browser_lane_hold_recites_a_missing_capture_runner(
    db_session: Session, ticket: Ticket
):
    detail = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert RUNNER_TOKEN in detail, detail


def test_declaration_gap_doctor_and_environment_fault_share_the_missing_runner(
    db_session: Session, tmp_path: Path, gates, ticket: Ticket
):
    """Each production consumer sees the runner on `missing`, not a second check."""
    workspace, held, repo = _templates_only_ready_ticket(db_session, tmp_path)
    assert RUNNER_TOKEN in _missing(db_session, workspace, held)
    finding = _doctor(db_session, workspace, repo)
    assert RUNNER_TOKEN in finding.finding

    _record_not_captured(db_session, ticket, LIVE_93_MISSING)
    fault = visual_qa_environment_fault(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)
    assert RUNNER_TOKEN in fault, fault


# ---- R5 / AC4: identification -------------------------------------------------------


def _spent_ticket(
    session: Session, tmp_path: Path, *, runner: bool, title: str | None = None
) -> Ticket:
    repo = tmp_path / f"repo-{uuid4().hex[:6]}"
    repo.mkdir()
    _declare_instance(repo)
    if runner:
        _declare_capture_runner(repo)
    workspace = _workspace(session, str(repo))
    ticket = _ticket(session, workspace, stage=REVIEW, done=("ui-design", "implement"))
    ticket.workflow_stage_status = StageStatus.RUNNING
    session.add(ticket)
    session.commit()
    _record_not_captured_for(session, ticket, workspace.slug)
    _charge_review(session, ticket, title=title)
    return ticket


def _record_not_captured_for(session: Session, ticket: Ticket, slug: str) -> None:
    execute_tool(
        session,
        "loregarden_record_visual_qa_result",
        {
            "ticket_id": ticket.external_id,
            "workspace_slug": slug,
            "surface": "web_page",
            "instance_template": "",
            "outcome": "not_captured",
            "viewports": [],
            "reference": None,
            "implementation": None,
            "fidelity": "not_claimed",
            "compared_regions": [],
            "severities": [],
            "accepted_differences": [],
            "console_errors": [],
            "baseline": None,
            "decided_copy_compared": [],
            "accepted_limits": [],
            "holds": [],
            "evidence_capture_ids": [],
            "not_captured": {"workspace_slug": slug, "missing": LIVE_93_MISSING},
        },
    )


def test_identification_keys_on_kind_and_target_stage_not_title(
    db_session: Session, tmp_path: Path
):
    ticket = _spent_ticket(
        db_session, tmp_path, runner=False, title="lane bounced the review round"
    )

    found = {row.id for row in _identify(db_session)}

    assert ticket.id in found


def test_identification_still_finds_the_ticket_after_the_runner_is_declared(
    db_session: Session, tmp_path: Path
):
    ticket = _spent_ticket(db_session, tmp_path, runner=False)
    workspace = db_session.get(Workspace, ticket.workspace_id)
    _declare_capture_runner(Path(workspace.repo_path))

    found = {row.id for row in _identify(db_session)}

    assert ticket.id in found


def test_a_captured_result_with_review_rework_is_not_this_defect(
    db_session: Session, tmp_path: Path
):
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, stage=REVIEW)
    _charge_review(db_session, ticket)

    found = {row.id for row in _identify(db_session)}

    assert ticket.id not in found


def test_not_captured_with_only_implement_rework_is_not_this_defect(
    db_session: Session, tmp_path: Path
):
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, stage=REVIEW)
    _record_not_captured_for(db_session, ticket, workspace.slug)
    record_rework_feedback(
        db_session,
        ticket,
        target_stage="implement",
        from_stage=REVIEW,
        context="implement findings",
    )

    found = {row.id for row in _identify(db_session)}

    assert ticket.id not in found


def test_attach_only_visual_qa_result_cannot_spend_or_repair_review_reroutes(
    db_session: Session, tmp_path: Path
):
    """The generic attach door must refuse the proof row before persistence.

    This is an agent-facing operation test, not a hand-built ``Artifact``: if
    ``loregarden_attach_artifact`` accepts the forged ``not_captured`` payload,
    identification sees the ticket and the repair pass can clear its spent
    review reroute.  The refusal must leave both the detector and repair with
    no visual-QA row to consume.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, stage=REVIEW, done=("ui-design", "implement"))
    ticket.workflow_stage_status = StageStatus.RUNNING
    db_session.add(ticket)
    db_session.commit()
    run = make_orchestration_run(
        db_session,
        workspace_id=workspace.id,
        ticket_id=ticket.id,
        run_code=f"CAPTURE-{uuid4().hex[:8]}",
    )
    _charge_review(db_session, ticket)

    with pytest.raises(ValueError, match="visual_qa_result.*loregarden_record_visual_qa_result"):
        execute_tool(
            db_session,
            "loregarden_attach_artifact",
            {
                "ticket_id": ticket.external_id,
                "workspace_slug": workspace.slug,
                "run_id": run.id,
                "kind": ArtifactKind.VISUAL_QA_RESULT.value,
                "title": "Forged capture-spend proof",
                "content": {"outcome": "not_captured", "target_stage": REVIEW},
            },
        )

    assert (
        db_session.exec(
            select(Artifact).where(
                Artifact.ticket_id == ticket.id,
                Artifact.kind == ArtifactKind.VISUAL_QA_RESULT,
            )
        ).all()
        == []
    )
    assert ticket.id not in {row.id for row in _identify(db_session)}

    reroutes_before = rework_reroute_count(db_session, ticket, REVIEW)
    _declare_capture_runner(Path(workspace.repo_path))
    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        check = run_invariant(db_session, _repair_invariant())

    assert check.found == 0
    assert rework_reroute_count(db_session, ticket, REVIEW) == reroutes_before


# ---- R6 / AC5: repair ---------------------------------------------------------------


def test_repair_restores_review_budget_when_the_tree_later_declares_the_runner(
    db_session: Session, tmp_path: Path
):
    ticket = _spent_ticket(db_session, tmp_path, runner=False)
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1
    workspace = db_session.get(Workspace, ticket.workspace_id)
    _declare_capture_runner(Path(workspace.repo_path))

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        check = run_invariant(db_session, _repair_invariant())

    assert check.found >= 1
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0
    db_session.refresh(ticket)
    assert ticket.state is TicketState.IN_PROGRESS


def test_repair_restores_budget_when_only_the_missing_entry_file_later_appears(
    db_session: Session, tmp_path: Path
):
    """AC5: declaring capture can be committing the entry the script already names.

    Repair currently dates `package.json`. Adding the missing entry file
    declares the runner without rewriting that package, so the budget stays
    spent.
    """
    repo = tmp_path / f"repo-{uuid4().hex[:6]}"
    repo.mkdir()
    _declare_instance(repo)
    _declare_capture_runner(repo, write_entry=False)
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, stage=REVIEW, done=("ui-design", "implement"))
    ticket.workflow_stage_status = StageStatus.RUNNING
    db_session.add(ticket)
    db_session.commit()
    _record_not_captured_for(db_session, ticket, workspace.slug)
    _charge_review(db_session, ticket)
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1
    _declared, missing = workspace_declarations(db_session, workspace, ticket)
    assert ENTRY_TOKEN in missing, missing

    entry = Path(workspace.repo_path) / "client" / "scripts" / "visual-qa.mjs"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text("console.log('visual-qa')\n", encoding="utf-8")
    _declared, missing = workspace_declarations(db_session, workspace, ticket)
    assert missing == [], missing

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        check = run_invariant(db_session, _repair_invariant())

    assert check.found >= 1
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0


def test_repair_resumes_a_ticket_blocked_on_the_review_cap_from_those_rounds(
    db_session: Session, tmp_path: Path
):
    ticket = _spent_ticket(db_session, tmp_path, runner=False)
    ticket.state = TicketState.BLOCKED
    ticket.block_kind = BlockKind.WORK
    ticket.blocking_issues = "review rework cap"
    db_session.add(ticket)
    db_session.commit()
    workspace = db_session.get(Workspace, ticket.workspace_id)
    _declare_capture_runner(Path(workspace.repo_path))

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        run_invariant(db_session, _repair_invariant())

    db_session.refresh(ticket)
    assert ticket.state is TicketState.IN_PROGRESS
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0


def test_repair_resumes_a_ticket_paused_on_the_production_review_loop_copy(
    db_session: Session, tmp_path: Path
):
    """AC5/AC11: the cap writes 'Rework loop:', not the words 'rework cap'."""
    ticket = _spent_ticket(db_session, tmp_path, runner=False)
    ticket.state = TicketState.BLOCKED
    ticket.block_kind = BlockKind.WORK
    ticket.blocking_issues = (
        "Rework loop: 'review' has been rerouted 3× from 'review' without passing. "
        "Paused for a human — see the accumulated rework feedback before re-running."
    )
    db_session.add(ticket)
    db_session.commit()
    workspace = db_session.get(Workspace, ticket.workspace_id)
    _declare_capture_runner(Path(workspace.repo_path))

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        run_invariant(db_session, _repair_invariant())

    db_session.refresh(ticket)
    assert ticket.state is TicketState.IN_PROGRESS
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0


def test_repair_leaves_a_done_ticket_alone(db_session: Session, tmp_path: Path):
    ticket = _spent_ticket(db_session, tmp_path, runner=False)
    ticket.state = TicketState.DONE
    db_session.add(ticket)
    db_session.commit()
    workspace = db_session.get(Workspace, ticket.workspace_id)
    _declare_capture_runner(Path(workspace.repo_path))

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        run_invariant(db_session, _repair_invariant())

    db_session.refresh(ticket)
    assert ticket.state is TicketState.DONE
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1


def test_repair_leaves_a_launch_fault_ticket_blocked(db_session: Session, tmp_path: Path):
    """159-shaped: runner present, not_captured names PATH/venv, stays blocked."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _declare_instance(repo)
    _declare_capture_runner(repo)
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, stage=REVIEW, state=TicketState.BLOCKED)
    ticket.block_kind = BlockKind.HUMAN_ACTION
    ticket.blocking_issues = LIVE_159_MISSING[0]
    db_session.add(ticket)
    db_session.commit()
    _record_not_captured_for(db_session, ticket, workspace.slug)
    _charge_review(db_session, ticket)

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        run_invariant(db_session, _repair_invariant())

    db_session.refresh(ticket)
    assert ticket.state is TicketState.BLOCKED
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1


def test_repair_does_not_restore_budget_while_the_runner_is_still_missing(
    db_session: Session, tmp_path: Path
):
    """Kills the mutant that restores every identified spend before the runner lands."""
    ticket = _spent_ticket(db_session, tmp_path, runner=False)
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        run_invariant(db_session, _repair_invariant())

    assert rework_reroute_count(db_session, ticket, REVIEW) == 1


def test_repair_does_not_restore_budget_for_an_unconfirmed_miss_on_a_declared_runner(
    db_session: Session, tmp_path: Path
):
    """A workspace that already declared capture: this spend is the lane's, not the gap."""
    ticket = _spent_ticket(db_session, tmp_path, runner=True)
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        run_invariant(db_session, _repair_invariant())

    assert rework_reroute_count(db_session, ticket, REVIEW) == 1


def _move_mtime(path: Path, *, seconds: int = 2) -> None:
    stamped = path.stat()
    os.utime(path, (stamped.st_atime, stamped.st_mtime + seconds))


@pytest.mark.parametrize("package", ["client", "."])
def test_repair_keeps_spent_count_when_package_json_mtime_moves_on_a_declared_runner(
    db_session: Session, tmp_path: Path, package: str
):
    """AC10: a later package.json mtime is not the runner appearing after the spend."""
    repo = tmp_path / f"repo-{uuid4().hex[:6]}"
    repo.mkdir()
    _declare_instance(repo)
    _declare_capture_runner(repo, package=package)
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, stage=REVIEW, done=("ui-design", "implement"))
    ticket.workflow_stage_status = StageStatus.RUNNING
    db_session.add(ticket)
    db_session.commit()
    _record_not_captured_for(db_session, ticket, workspace.slug)
    _charge_review(db_session, ticket)
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1
    declared, missing = workspace_declarations(db_session, workspace, ticket)
    assert missing == [], missing
    assert declared, declared

    package_json = repo / "package.json" if package == "." else repo / "client" / "package.json"
    _move_mtime(package_json)

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        check = run_invariant(db_session, _repair_invariant())

    assert check.found == 0
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1


def test_linux_birth_time_keeps_the_fraction_and_the_offset():
    """A same-second birth must still sort after the spend, whichever `stat` printed it."""
    read = workspace_hold_invariant_module._seconds_from_linux_birth
    assert read("2027-01-01 02:27:09.121498011 +0000") == pytest.approx(1798770429.121498, abs=1e-6)
    assert read("2026-12-31 21:27:09.121498011 -0500") == read(
        "2027-01-01 02:27:09.121498011 +0000"
    )
    with pytest.raises(ValueError):
        read("-")


def _strip_capture_stamp(session: Session, ticket: Ticket) -> None:
    """Live not_captured rows predate the stamp; repair must still date them."""
    row = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id)
        .where(Artifact.kind == ArtifactKind.VISUAL_QA_RESULT)
        .order_by(Artifact.created_at.desc())
    ).first()
    assert row is not None
    payload = json.loads(row.content_json or "{}")
    payload.pop("capture_declared_when_recorded", None)
    row.content_json = json.dumps(payload)
    session.add(row)
    session.commit()


@pytest.mark.parametrize("package", ["client", "."])
def test_repair_keeps_spent_count_when_an_unstamped_declared_runner_package_mtime_moves(
    db_session: Session, tmp_path: Path, package: str
):
    """AC10: every live not_captured row is unstamped; a later mtime is not appearance."""
    repo = tmp_path / f"repo-{uuid4().hex[:6]}"
    repo.mkdir()
    _declare_instance(repo)
    _declare_capture_runner(repo, package=package)
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, stage=REVIEW, done=("ui-design", "implement"))
    ticket.workflow_stage_status = StageStatus.RUNNING
    db_session.add(ticket)
    db_session.commit()
    _record_not_captured_for(db_session, ticket, workspace.slug)
    _charge_review(db_session, ticket)
    _strip_capture_stamp(db_session, ticket)
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1
    declared, missing = workspace_declarations(db_session, workspace, ticket)
    assert missing == [], missing
    assert declared, declared

    package_json = repo / "package.json" if package == "." else repo / "client" / "package.json"
    _move_mtime(package_json)

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        check = run_invariant(db_session, _repair_invariant())

    assert check.found == 0
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1


def test_repair_restores_budget_when_an_unstamped_missing_runner_later_appears(
    db_session: Session, tmp_path: Path
):
    """AC10: historical unstamped spend still restores once the runner appears."""
    ticket = _spent_ticket(db_session, tmp_path, runner=False)
    _strip_capture_stamp(db_session, ticket)
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1
    workspace = db_session.get(Workspace, ticket.workspace_id)
    _declare_capture_runner(Path(workspace.repo_path))

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        check = run_invariant(db_session, _repair_invariant())

    assert check.found >= 1
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0


def test_repair_restores_budget_when_an_unstamped_missing_entry_file_later_appears(
    db_session: Session, tmp_path: Path
):
    """AC10: an unstamped spend still restores when only the entry file lands later."""
    repo = tmp_path / f"repo-{uuid4().hex[:6]}"
    repo.mkdir()
    _declare_instance(repo)
    _declare_capture_runner(repo, write_entry=False)
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, stage=REVIEW, done=("ui-design", "implement"))
    ticket.workflow_stage_status = StageStatus.RUNNING
    db_session.add(ticket)
    db_session.commit()
    _record_not_captured_for(db_session, ticket, workspace.slug)
    _charge_review(db_session, ticket)
    _strip_capture_stamp(db_session, ticket)
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1
    _declared, missing = workspace_declarations(db_session, workspace, ticket)
    assert ENTRY_TOKEN in missing, missing

    entry = Path(workspace.repo_path) / "client" / "scripts" / "visual-qa.mjs"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text("console.log('visual-qa')\n", encoding="utf-8")

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        check = run_invariant(db_session, _repair_invariant())

    assert check.found >= 1
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0


def test_repair_restores_budget_when_an_unstamped_git_tree_later_commits_the_runner(
    db_session: Session, tmp_path: Path
):
    """AC10: 93-shaped — package.json already existed; the script and entry land later."""
    repo = _git_init(tmp_path / f"repo-{uuid4().hex[:6]}")
    _declare_instance(repo)
    client = repo / "client"
    client.mkdir()
    (client / "package.json").write_text(
        json.dumps({"name": "fixture", "scripts": {}}), encoding="utf-8"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "package without visual-qa")
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, stage=REVIEW, done=("ui-design", "implement"))
    ticket.workflow_stage_status = StageStatus.RUNNING
    db_session.add(ticket)
    db_session.commit()
    _record_not_captured_for(db_session, ticket, workspace.slug)
    _charge_review(db_session, ticket)
    _strip_capture_stamp(db_session, ticket)
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1

    _declare_capture_runner(repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "declare visual-qa")

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        check = run_invariant(db_session, _repair_invariant())

    assert check.found >= 1
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0


def test_repair_restores_budget_when_an_unstamped_git_script_later_names_the_entry(
    db_session: Session, tmp_path: Path
):
    """AC10: a visual-qa script that names no entry is not the runner appearing."""
    repo = _git_init(tmp_path / f"repo-{uuid4().hex[:6]}")
    _declare_instance(repo)
    client = repo / "client"
    (client / "scripts").mkdir(parents=True)
    (client / "scripts" / "visual-qa.mjs").write_text(
        "console.log('visual-qa')\n", encoding="utf-8"
    )
    (client / "package.json").write_text(
        json.dumps({"name": "fixture", "scripts": {"visual-qa": "playwright test"}}),
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "playwright visual-qa is not a capture runner")
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, stage=REVIEW, done=("ui-design", "implement"))
    ticket.workflow_stage_status = StageStatus.RUNNING
    db_session.add(ticket)
    db_session.commit()
    _record_not_captured_for(db_session, ticket, workspace.slug)
    _charge_review(db_session, ticket)
    _strip_capture_stamp(db_session, ticket)
    _declared, missing = workspace_declarations(db_session, workspace, ticket)
    assert RUNNER_TOKEN in missing, missing

    _declare_capture_runner(repo)
    _git(repo, "add", "-A")
    later = (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()
    committed = subprocess.run(
        ["git", "commit", "-q", "-m", "declare visual-qa"],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_AUTHOR_DATE": later, "GIT_COMMITTER_DATE": later},
    )
    assert committed.returncode == 0, committed.stderr

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        check = run_invariant(db_session, _repair_invariant())

    assert check.found >= 1
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0


@pytest.mark.parametrize("package", ["client", "."])
def test_repair_keeps_spent_count_when_an_unstamped_git_declared_runner_package_mtime_moves(
    db_session: Session, tmp_path: Path, package: str
):
    """AC10: on a git copy, a later package.json mtime is still not the runner appearing."""
    repo = _git_init(tmp_path / f"repo-{uuid4().hex[:6]}")
    _declare_instance(repo)
    _declare_capture_runner(repo, package=package)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "declare visual-qa")
    workspace = _workspace(db_session, str(repo))
    ticket = _ticket(db_session, workspace, stage=REVIEW, done=("ui-design", "implement"))
    ticket.workflow_stage_status = StageStatus.RUNNING
    db_session.add(ticket)
    db_session.commit()
    _record_not_captured_for(db_session, ticket, workspace.slug)
    _charge_review(db_session, ticket)
    _strip_capture_stamp(db_session, ticket)
    package_json = repo / "package.json" if package == "." else repo / "client" / "package.json"
    _move_mtime(package_json)

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        check = run_invariant(db_session, _repair_invariant())

    assert check.found == 0
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1


def test_repair_leaves_an_unrelated_human_action_block_blocked(db_session: Session, tmp_path: Path):
    """AC11: declaring the runner does not resume a hold the gap did not cause."""
    ticket = _spent_ticket(db_session, tmp_path, runner=False)
    ticket.state = TicketState.BLOCKED
    ticket.block_kind = BlockKind.HUMAN_ACTION
    ticket.blocking_issues = "missing production credentials"
    db_session.add(ticket)
    db_session.commit()
    workspace = db_session.get(Workspace, ticket.workspace_id)
    _declare_capture_runner(Path(workspace.repo_path))

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        run_invariant(db_session, _repair_invariant())

    db_session.refresh(ticket)
    assert ticket.state is TicketState.BLOCKED
    assert ticket.block_kind is BlockKind.HUMAN_ACTION
    assert ticket.blocking_issues == "missing production credentials"


@pytest.mark.parametrize(
    "issues",
    [
        "missing production credentials for visual-qa capture",
        "Provide the visual-qa login for staging",
        "operator must confirm there is nothing to photograph until the account is approved",
    ],
)
def test_repair_leaves_an_unrelated_human_action_that_mentions_capture_blocked(
    db_session: Session, tmp_path: Path, issues: str
):
    """AC11: a hold whose reason is not the gap or the cap stays, even if the copy names capture."""
    ticket = _spent_ticket(db_session, tmp_path, runner=False)
    ticket.state = TicketState.BLOCKED
    ticket.block_kind = BlockKind.HUMAN_ACTION
    ticket.blocking_issues = issues
    db_session.add(ticket)
    db_session.commit()
    workspace = db_session.get(Workspace, ticket.workspace_id)
    _declare_capture_runner(Path(workspace.repo_path))

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        run_invariant(db_session, _repair_invariant())

    db_session.refresh(ticket)
    assert ticket.state is TicketState.BLOCKED
    assert ticket.block_kind is BlockKind.HUMAN_ACTION
    assert ticket.blocking_issues == issues


def test_repair_resumes_a_ticket_blocked_on_the_missing_capture_runner(
    db_session: Session, tmp_path: Path
):
    """AC11: a HUMAN_ACTION hold for the missing runner resumes when it is declared."""
    ticket = _spent_ticket(db_session, tmp_path, runner=False)
    workspace = db_session.get(Workspace, ticket.workspace_id)
    ticket.state = TicketState.BLOCKED
    ticket.block_kind = BlockKind.HUMAN_ACTION
    ticket.blocking_issues = (
        f"{ticket.external_id}'s visual QA lane recorded not_captured: {workspace.slug} "
        f"is missing {RUNNER_TOKEN}, so there is nothing to photograph for a visual review."
    )
    db_session.add(ticket)
    db_session.commit()
    _declare_capture_runner(Path(workspace.repo_path))

    with patch.object(workspace_hold_invariant_module, "schedule_interrupted_resumes"):
        run_invariant(db_session, _repair_invariant())

    db_session.refresh(ticket)
    assert ticket.state is TicketState.IN_PROGRESS
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0


def test_the_repair_invariant_is_registered_and_scheduled():
    invariant = _repair_invariant()
    assert invariant in INVARIANTS
    assert invariant.name == "spent_review_reroutes_on_a_missing_capture_runner"
    assert invariant.repair is not None
    assert invariant.reentry is InvariantReentry.DEFECT
    assert invariant.prevented_by.endswith(
        "test_server_confirmed_missing_runner_not_captured_does_not_spend_review_reroute_budget"
    )
    assert invariant.name in [step.name for step in PERIODIC_STEPS]


# ---- R7 / AC9: copy order -----------------------------------------------------------


def _ticket_worktree_without_primary_runner(
    session: Session, git_repo: Path, tmp_path: Path, *, worktree_has_runner: bool
) -> tuple[Workspace, Ticket, Path]:
    _declare_instance(git_repo)
    worktree = tmp_path / "ticket-tree"
    _git(git_repo, "worktree", "add", "-q", "-b", "ticket/cap", str(worktree))
    _declare_instance(worktree)
    if worktree_has_runner:
        _declare_capture_runner(worktree)
    workspace = _workspace(session, str(git_repo))
    ticket = _ticket(session, workspace, done=("ui-design",), stage="implement")
    _name_a_surface(session, ticket)
    run = make_agent_run(session, workspace_id=workspace.id, ticket_id=ticket.id)
    session.add(
        Worktree(
            workspace_id=workspace.id,
            agent_run_id=run.id,
            ticket_id=ticket.id,
            worktree_path=str(worktree),
            branch="ticket/cap",
        )
    )
    session.commit()
    return workspace, ticket, worktree


def test_a_ticket_whose_worktree_declares_the_runner_is_not_held_when_primary_does_not(
    db_session: Session, git_repo: Path, tmp_path: Path, gates
):
    workspace, ticket, _worktree = _ticket_worktree_without_primary_runner(
        db_session, git_repo, tmp_path, worktree_has_runner=True
    )

    declared, missing = workspace_declarations(db_session, workspace, ticket)
    assert missing == []
    assert any("visual-qa" in item for item in declared), declared
    assert _hold(db_session, ticket) is False


def test_the_doctor_warns_on_the_primary_even_when_a_ticket_worktree_has_the_runner(
    db_session: Session, git_repo: Path, tmp_path: Path, gates
):
    workspace, _ticket_row, _worktree = _ticket_worktree_without_primary_runner(
        db_session, git_repo, tmp_path, worktree_has_runner=True
    )

    finding = _doctor(db_session, workspace, git_repo)

    assert finding.status is DoctorStatus.WARN, finding.finding
    assert RUNNER_TOKEN in finding.finding, finding.finding


def test_a_ticket_worktree_without_the_runner_falls_back_to_the_primary(
    db_session: Session, git_repo: Path, tmp_path: Path, gates
):
    """ticket_template_file falls back when the ticket tree lacks the copy."""
    _declare_instance(git_repo)
    _declare_capture_runner(git_repo)
    worktree = tmp_path / "ticket-tree"
    _git(git_repo, "worktree", "add", "-q", "-b", "ticket/norunner", str(worktree))
    _declare_instance(worktree)
    workspace = _workspace(db_session, str(git_repo))
    ticket = _ticket(db_session, workspace, done=("ui-design",), stage="implement")
    _name_a_surface(db_session, ticket)
    run = make_agent_run(db_session, workspace_id=workspace.id, ticket_id=ticket.id)
    db_session.add(
        Worktree(
            workspace_id=workspace.id,
            agent_run_id=run.id,
            ticket_id=ticket.id,
            worktree_path=str(worktree),
            branch="ticket/norunner",
        )
    )
    db_session.commit()

    declared, missing = workspace_declarations(db_session, workspace, ticket)
    assert missing == []
    assert any("visual-qa" in item for item in declared), declared
    assert _hold(db_session, ticket) is False


def test_a_ticket_reads_the_runner_its_integration_branch_commits(
    db_session: Session, git_repo: Path, gates
):
    """Same walk as instances.yaml: integration branch before the primary checkout."""
    _declare_instance(git_repo)
    workspace = _workspace(db_session, str(git_repo))
    root = Ticket(
        external_id=f"root-{uuid4().hex[:8]}",
        workspace_id=workspace.id,
        title="Tree root",
        work_item_type=WorkItemType.FEATURE,
        state=TicketState.IN_PROGRESS,
    )
    db_session.add(root)
    db_session.commit()
    db_session.refresh(root)
    ticket = _ticket(db_session, workspace, done=("ui-design",), stage="implement")
    ticket.parent_ticket_id = root.id
    db_session.add(ticket)
    db_session.commit()
    _name_a_surface(db_session, ticket)
    branch = f"integration/{root.external_id}"
    _git(git_repo, "checkout", "-q", "-b", branch)
    _declare_capture_runner(git_repo)
    _git(git_repo, "add", "client")
    _git(git_repo, "commit", "-q", "-m", "declare capture")
    _git(git_repo, "checkout", "-q", "-")
    assert not (git_repo / "client" / "package.json").exists()

    declared, missing = workspace_declarations(db_session, workspace, ticket)
    finding = _doctor(db_session, workspace, git_repo)

    assert missing == []
    assert any("visual-qa" in item for item in declared), declared
    assert _hold(db_session, ticket) is False
    assert finding.status is DoctorStatus.WARN, finding.finding


def test_environment_fault_reads_the_ticket_tree_not_the_primary(
    db_session: Session, git_repo: Path, tmp_path: Path
):
    _declare_instance(git_repo)
    worktree = tmp_path / "ticket-tree"
    _git(git_repo, "worktree", "add", "-q", "-b", "ticket/fault", str(worktree))
    _declare_instance(worktree)
    _declare_capture_runner(worktree)
    workspace = _workspace(db_session, str(git_repo))
    ticket = _ticket(db_session, workspace, stage=REVIEW)
    ticket.workflow_stage_status = StageStatus.RUNNING
    db_session.add(ticket)
    db_session.commit()
    run = make_agent_run(db_session, workspace_id=workspace.id, ticket_id=ticket.id)
    db_session.add(
        Worktree(
            workspace_id=workspace.id,
            agent_run_id=run.id,
            ticket_id=ticket.id,
            worktree_path=str(worktree),
            branch="ticket/fault",
        )
    )
    db_session.commit()
    _record_not_captured_for(db_session, ticket, workspace.slug)

    assert visual_qa_environment_fault(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID) == ""


def test_a_package_json_symlink_outside_the_copy_does_not_declare_capture(
    db_session: Session, tmp_path: Path
):
    """AC1: scripts.visual-qa is read from the copy, not from a symlink that leaves it."""
    other = tmp_path / "other-workspace"
    other.mkdir()
    (other / "package.json").write_text(
        json.dumps({"scripts": {"visual-qa": "node scripts/visual-qa.mjs"}}),
        encoding="utf-8",
    )
    (other / "scripts").mkdir()
    (other / "scripts" / "visual-qa.mjs").write_text("ok\n", encoding="utf-8")

    for package in ("client", "."):
        repo = tmp_path / f"repo-{package.replace('.', 'root')}"
        repo.mkdir()
        _declare_instance(repo)
        package_dir = repo if package == "." else repo / package
        package_dir.mkdir(parents=True, exist_ok=True)
        (package_dir / "scripts").mkdir()
        (package_dir / "scripts" / "visual-qa.mjs").write_text("ok\n", encoding="utf-8")
        (package_dir / "package.json").symlink_to(other / "package.json")

        declared, missing = workspace_declarations(
            db_session, _workspace(db_session, str(repo)), None
        )

        assert missing, f"{package}/package.json symlink declared {declared}"
        assert not any("visual-qa" in item for item in declared), declared
