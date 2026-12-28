"""Evidence artifacts: proof of behaviour, bound to the commit it proves (S1)."""

import pytest
from loregarden.mcp.tools import execute_tool, tool_names
from loregarden.models.domain import (
    AgentRun,
    Artifact,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
    Worktree,
    WorktreeState,
)
from loregarden.services.evidence import EVIDENCE_KINDS, evidence_for_commit, has_evidence
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from sqlmodel import Session, SQLModel, create_engine, select


@pytest.fixture()
def session_and_ticket(tmp_path, git_repo):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    SQLModel.metadata.create_all(engine)
    session = Session(engine)
    # Committed before the ticket that names it: a flush orders statements by
    # mapper relationship, and these are joined by a bare foreign key column, so
    # one flush can emit the ticket first.
    session.add(Workspace(id="ws", slug="ws", name="WS", repo_path=str(git_repo)))
    session.commit()
    ticket = Ticket(
        id="t1",
        external_id="42-evidence",
        workspace_id="ws",
        title="Evidence",
        work_item_type=WorkItemType.TASK,
    )
    session.add(ticket)
    session.commit()
    yield session, ticket
    session.close()
    engine.dispose()


def test_evidence_tool_is_registered_and_auto_approved():
    from loregarden.agents.executors.permission_bridge import AUTO_APPROVED_MCP_TOOLS

    assert "loregarden_attach_evidence" in tool_names()
    # Writes only to the artifacts table, same trust level as attach_artifact.
    assert "loregarden_attach_evidence" in AUTO_APPROVED_MCP_TOOLS


def test_evidence_is_stamped_with_the_current_head(session_and_ticket, git_repo):
    session, ticket = session_and_ticket
    svc = OrchestrationCallbackService(session)
    from loregarden.services.evidence import resolve_head_sha

    head = resolve_head_sha(session, ticket)
    assert head  # a real sha, not empty

    svc.attach_artifact(
        ticket,
        kind="evidence",
        title="POST /tickets returns 201",
        content={"status": 201},
        evidence_kind="real_surface",
        commit_sha=head,
    )
    stored = session.exec(select(Artifact).where(Artifact.kind == "evidence")).first()
    assert stored.commit_sha == head
    assert stored.evidence_kind == "real_surface"


def test_evidence_is_scoped_to_the_commit_it_proves(session_and_ticket, git_repo):
    """Evidence captured before the last edit proves nothing about the new code."""
    session, ticket = session_and_ticket
    svc = OrchestrationCallbackService(session)
    svc.attach_artifact(
        ticket,
        kind="evidence",
        title="old proof",
        content={},
        evidence_kind="real_surface",
        commit_sha="oldsha",
    )

    assert has_evidence(session, ticket, commit_sha="oldsha") is True
    assert has_evidence(session, ticket, commit_sha="newsha") is False
    assert len(evidence_for_commit(session, ticket)) == 1


def test_evidence_can_be_narrowed_by_kind(session_and_ticket):
    session, ticket = session_and_ticket
    svc = OrchestrationCallbackService(session)
    svc.attach_artifact(
        ticket,
        kind="evidence",
        title="tests",
        content={},
        evidence_kind="test_red_green",
        commit_sha="sha1",
    )
    # The floor is present but the ceiling is not — what a two-artifact gate asks.
    assert has_evidence(session, ticket, commit_sha="sha1", evidence_kind="test_red_green")
    assert not has_evidence(session, ticket, commit_sha="sha1", evidence_kind="real_surface")


def test_unknown_evidence_kind_is_rejected(session_and_ticket):
    """A free-form kind would make a gate's question unanswerable."""
    session, ticket = session_and_ticket
    from loregarden.models.domain import OrchestrationRun

    session.add(
        OrchestrationRun(
            id="orun",
            run_code="orun_1",
            ticket_id=ticket.id,
            workspace_id="ws",
        )
    )
    session.commit()

    with pytest.raises(ValueError, match="Unknown evidence_kind"):
        execute_tool(
            session,
            "loregarden_attach_evidence",
            {
                "run_id": "orun",
                "evidence_kind": "vibes",
                "title": "trust me",
            },
        )


def test_evidence_kinds_cover_floor_ceiling_verdict_and_full_suite():
    assert set(EVIDENCE_KINDS) == {
        "test_red_green",
        "real_surface",
        "verify_verdict",
        "full_suite_green",
    }


# --- full_suite_green_at_head: the reuse predicate ---------------------------


def test_full_suite_reuse_true_when_green_at_head_and_tree_clean(session_and_ticket, git_repo):
    session, ticket = session_and_ticket
    from loregarden.services.evidence import full_suite_green_at_head, resolve_head_sha

    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind="evidence",
        title="full suite green",
        content={},
        evidence_kind="full_suite_green",
        commit_sha=resolve_head_sha(session, ticket),
    )
    assert full_suite_green_at_head(session, ticket, git_repo) is True


def test_full_suite_reuse_false_without_evidence(session_and_ticket, git_repo):
    session, ticket = session_and_ticket
    from loregarden.services.evidence import full_suite_green_at_head

    assert full_suite_green_at_head(session, ticket, git_repo) is False


def test_full_suite_reuse_false_when_evidence_is_for_an_earlier_commit(
    session_and_ticket, git_repo
):
    session, ticket = session_and_ticket
    from loregarden.services.evidence import full_suite_green_at_head

    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind="evidence",
        title="stale full suite",
        content={},
        evidence_kind="full_suite_green",
        commit_sha="an-earlier-commit",
    )
    assert full_suite_green_at_head(session, ticket, git_repo) is False


def test_full_suite_reuse_false_when_tree_is_dirty(session_and_ticket, git_repo):
    """Uncommitted edits leave HEAD unchanged but move the tree off what was
    tested, so the proof no longer covers the current state."""
    session, ticket = session_and_ticket
    from loregarden.services.evidence import full_suite_green_at_head, resolve_head_sha

    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind="evidence",
        title="full suite green",
        content={},
        evidence_kind="full_suite_green",
        commit_sha=resolve_head_sha(session, ticket),
    )
    (git_repo / "uncommitted_change.txt").write_text("drift", encoding="utf-8")
    assert full_suite_green_at_head(session, ticket, git_repo) is False


# --- Two-artifact gate: proof required before a stage advances (#2) ---------


def _gate_stage(required):
    from loregarden.models.domain import WorkflowStageDef

    return WorkflowStageDef(
        key="implement",
        name="Implement",
        agent_id="backend",
        order=1,
        required_evidence=required,
    )


def _orchestrator(session):
    from loregarden.services.builtin_orchestrator import BuiltinOrchestrator

    return BuiltinOrchestrator(session)


def test_stage_without_a_requirement_is_unaffected(session_and_ticket):
    """Templates that never asked for proof keep advancing as before."""
    session, ticket = session_and_ticket
    detail = _orchestrator(session).gates._missing_evidence_detail(ticket, _gate_stage([]))
    assert detail == ""


def test_missing_proof_names_what_is_missing(session_and_ticket):
    session, ticket = session_and_ticket
    stage = _gate_stage(["test_red_green", "real_surface"])
    detail = _orchestrator(session).gates._missing_evidence_detail(ticket, stage)
    assert "test_red_green" in detail and "real_surface" in detail
    # The message has to tell the agent how to satisfy it, since this reason is
    # what gets handed back for the retry.
    assert "loregarden_attach_evidence" in detail


def test_green_tests_alone_do_not_satisfy_a_two_artifact_stage(session_and_ticket):
    """The floor without the ceiling is the case this gate exists to catch."""
    session, ticket = session_and_ticket
    from loregarden.services.evidence import resolve_head_sha

    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind="evidence",
        title="tests go green",
        content={},
        evidence_kind="test_red_green",
        commit_sha=resolve_head_sha(session, ticket),
    )
    stage = _gate_stage(["test_red_green", "real_surface"])
    detail = _orchestrator(session).gates._missing_evidence_detail(ticket, stage)
    assert "real_surface" in detail
    assert "test_red_green" not in detail


def test_both_artifacts_for_this_commit_let_the_stage_pass(session_and_ticket):
    session, ticket = session_and_ticket
    from loregarden.services.evidence import resolve_head_sha

    svc = OrchestrationCallbackService(session)
    head = resolve_head_sha(session, ticket)
    for kind in ("test_red_green", "real_surface"):
        svc.attach_artifact(
            ticket,
            kind="evidence",
            title=kind,
            content={},
            evidence_kind=kind,
            commit_sha=head,
        )
    stage = _gate_stage(["test_red_green", "real_surface"])
    assert _orchestrator(session).gates._missing_evidence_detail(ticket, stage) == ""


def test_proof_from_an_earlier_commit_does_not_count(session_and_ticket):
    """Evidence carried over from a previous commit says nothing about this one."""
    session, ticket = session_and_ticket
    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind="evidence",
        title="stale proof",
        content={},
        evidence_kind="real_surface",
        commit_sha="a-commit-from-before",
    )
    stage = _gate_stage(["real_surface"])
    detail = _orchestrator(session).gates._missing_evidence_detail(ticket, stage)
    assert "real_surface" in detail


def test_missing_proof_is_not_a_transition_gate_failure(session_and_ticket):
    """R10. Missing required evidence is a collect_signals input, not a
    GateDecision failure after DONE. Command gates still fail on their own.
    The requirement still holds at derive time (test_stage_verdict.py)."""
    from loregarden.models.domain import (
        OrchestrationRun,
        StageStatus,
        WorkflowInstance,
        WorkflowStageDef,
        WorkflowTemplate,
    )
    from loregarden.services.gates.gate_recovery import GateDecision
    from loregarden.services.orchestration_profile import resolve_orchestration_profile
    from loregarden.services.workflow_state import initial_stages_json

    session, ticket = session_and_ticket
    stages = [
        WorkflowStageDef(
            key="implement",
            name="Implement",
            agent_id="backend",
            order=1,
            required_evidence=["real_surface"],
        ),
        WorkflowStageDef(key="review", name="Review", agent_id="reviewer", order=2),
    ]
    template = WorkflowTemplate(id="tpl", slug="tpl", name="tpl", stages_json="[]")
    session.add(template)
    session.commit()
    instance = WorkflowInstance(
        ticket_id=ticket.id,
        template_id=template.id,
        current_stage_key="implement",
        stages_json=initial_stages_json(stages),
    )
    orch_run = OrchestrationRun(run_code="orun_1", ticket_id=ticket.id, workspace_id="ws")
    session.add(instance)
    session.add(orch_run)
    session.commit()

    ticket.workflow_stage_key = "implement"
    ticket.workflow_stage_status = StageStatus.RUNNING
    workspace = session.get(Workspace, "ws")
    profile = resolve_orchestration_profile(workspace)
    profile.gates.enabled = False

    decision = _orchestrator(session).gates.run_gates_with_autofix(
        ticket,
        profile,
        stages[0],
        instance,
        stages,
        orch_run,
        from_stage="implement",
        to_stage="review",
    )
    assert decision is GateDecision.PASS
    assert "real_surface" not in (ticket.blocking_issues or "")


def test_verify_blocks_until_it_records_a_verdict(session_and_ticket):
    """The whole point of turning this on: a verify that advances without
    recording what it found is the unverified pass it was added to prevent."""
    from loregarden.models.domain import WorkflowStageDef

    session, ticket = session_and_ticket
    stage = WorkflowStageDef(
        key="verify",
        name="Verify",
        agent_id="verifier",
        order=8,
        stage_type="verify",
        required_evidence=["verify_verdict"],
    )
    orchestrator = _orchestrator(session)

    detail = orchestrator.gates._missing_evidence_detail(ticket, stage)
    assert "verify_verdict" in detail

    from loregarden.services.evidence import resolve_head_sha

    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind="evidence",
        title="confirmed against the running app",
        content={"checked": "POST /api/tickets"},
        evidence_kind="verify_verdict",
        commit_sha=resolve_head_sha(session, ticket),
    )
    assert orchestrator.gates._missing_evidence_detail(ticket, stage) == ""


def test_a_verdict_from_an_earlier_commit_does_not_carry_over(session_and_ticket):
    """Re-running verify after new edits must not pass on the old verdict."""
    from loregarden.models.domain import WorkflowStageDef

    session, ticket = session_and_ticket
    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind="evidence",
        title="verdict from before the fix",
        content={},
        evidence_kind="verify_verdict",
        commit_sha="an-earlier-commit",
    )
    stage = WorkflowStageDef(
        key="verify",
        name="Verify",
        agent_id="verifier",
        order=8,
        stage_type="verify",
        required_evidence=["verify_verdict"],
    )
    assert "verify_verdict" in _orchestrator(session).gates._missing_evidence_detail(ticket, stage)


def _light_heavy_stages():
    """triage routes light work past planning; implement must show it working."""
    from loregarden.models.domain import ClassifyRoute, WorkflowStageDef

    return [
        WorkflowStageDef(
            key="triage",
            name="Triage",
            order=1,
            stage_type="classify",
            classify_routes=[
                ClassifyRoute(
                    specialties=["typo"], agent_id="ticket_scoper", to_stage="test-design"
                ),
                ClassifyRoute(agent_id="ticket_scoper", default=True),
            ],
        ),
        WorkflowStageDef(key="test-design", name="TD", agent_id="test_designer", order=5),
        WorkflowStageDef(
            key="implement",
            name="Implement",
            agent_id="backend",
            order=7,
            required_evidence=["real_surface"],
        ),
    ]


def _implement_stage(stages):
    return next(s for s in stages if s.key == "implement")


def test_heavy_work_must_show_the_change_working(session_and_ticket):
    session, ticket = session_and_ticket
    ticket.title = "Add auth token rotation with schema migration"
    stages = _light_heavy_stages()

    detail = _orchestrator(session).gates._missing_evidence_detail(
        ticket, _implement_stage(stages), stages
    )
    assert "real_surface" in detail


def test_light_work_is_exempt_from_capturing_a_real_surface(session_and_ticket):
    """Triage already judged the ticket trivial; demanding a captured run for a
    typo costs more than the proof is worth."""
    session, ticket = session_and_ticket
    ticket.title = "Fix typo in the settings header"
    stages = _light_heavy_stages()

    assert (
        _orchestrator(session).gates._missing_evidence_detail(
            ticket, _implement_stage(stages), stages
        )
        == ""
    )


def test_heavy_work_passes_once_the_capture_is_recorded(session_and_ticket):
    session, ticket = session_and_ticket
    ticket.title = "Add auth token rotation"
    stages = _light_heavy_stages()
    from loregarden.services.evidence import resolve_head_sha

    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind="evidence",
        title="POST /api/tokens returns 201",
        content={"status": 201},
        evidence_kind="real_surface",
        commit_sha=resolve_head_sha(session, ticket),
    )
    assert (
        _orchestrator(session).gates._missing_evidence_detail(
            ticket, _implement_stage(stages), stages
        )
        == ""
    )


def test_without_template_context_the_requirement_still_applies(session_and_ticket):
    """The waiver needs the template to judge lightness. Absent it, require the
    evidence rather than skipping the check."""
    session, ticket = session_and_ticket
    ticket.title = "Fix typo in the settings header"
    stages = _light_heavy_stages()

    detail = _orchestrator(session).gates._missing_evidence_detail(
        ticket, _implement_stage(stages), None
    )
    assert "real_surface" in detail


# --- resolve_head_sha: ticket checkout, not shared workspace root (AC3) ------


def test_resolve_head_sha_reads_ticket_worktree_not_shared_checkout(tmp_path):
    """AC3 / AC1: stamp against the ACTIVE ticket worktree HEAD, not workspace.repo_path.

    Worktree execution is the default path. resolve_head_sha that asks only
    resolve_workspace_root stamps the shared checkout the ticket never wrote to
    — observed on lg-initiatives-cross-741 (worktree e9c262a0 vs stamped a9e43ea2).

    Fixture mirrors test_rework_convergence's two-repo divergence, but asserts the
    ticket-scoped path (ACTIVE Worktree.worktree_path), not the run-scoped one.
    Must fail while resolve_head_sha still calls resolve_workspace_root.
    """
    from loregarden.services.evidence import resolve_head_sha
    from tests.worktree_helpers import git, make_repo

    shared = make_repo(tmp_path, name="shared")
    worktree_dir = make_repo(tmp_path, name="ticket-worktree")
    (worktree_dir / "only-here.txt").write_text("x", encoding="utf-8")
    git(worktree_dir, "add", "-A")
    git(worktree_dir, "commit", "-q", "-m", "work the shared checkout never saw")

    shared_head = git(shared, "rev-parse", "HEAD").stdout.strip()
    worktree_head = git(worktree_dir, "rev-parse", "HEAD").stdout.strip()
    assert shared_head != worktree_head, (
        "fixture must diverge before the behaviour assert — otherwise a "
        "workspace-root body can pass without exercising the worktree path"
    )

    engine = create_engine(f"sqlite:///{tmp_path / 'evidence-wt.sqlite'}")
    SQLModel.metadata.create_all(engine)
    session = Session(engine)

    workspace = Workspace(slug="ev-wt", name="EV-WT", repo_path=str(shared))
    session.add(workspace)
    session.commit()
    session.refresh(workspace)

    ticket = Ticket(
        external_id="ev-wt-1",
        workspace_id=workspace.id,
        title="Evidence worktree stamp",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)

    # Worktree.agent_run_id is NOT NULL — seed a run before the ACTIVE row.
    run = AgentRun(
        run_code="ev_wt_run",
        workspace_id=workspace.id,
        ticket_id=ticket.id,
        agent_id="test_designer",
        stage_key="test-design",
    )
    session.add(run)
    session.commit()
    session.refresh(run)

    worktree = Worktree(
        workspace_id=workspace.id,
        agent_run_id=run.id,
        ticket_id=ticket.id,
        worktree_path=str(worktree_dir),
        state=WorktreeState.ACTIVE,  # resolve_ticket_root only accepts ACTIVE
    )
    session.add(worktree)
    session.commit()
    session.refresh(worktree)

    assert resolve_head_sha(session, ticket) == worktree_head, (
        "resolve_head_sha returned the shared checkout HEAD; stamp/gate must "
        "follow resolve_ticket_root (ACTIVE worktree) so evidence binds to the "
        "checkout the ticket actually advanced"
    )

    # Optional attach-path check: Artifact.commit_sha must use the same SHA.
    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind="evidence",
        title="stamped at ticket worktree HEAD",
        content={},
        evidence_kind="real_surface",
        commit_sha=resolve_head_sha(session, ticket),
    )
    stored = session.exec(select(Artifact).where(Artifact.kind == "evidence")).first()
    assert stored is not None
    assert stored.commit_sha == worktree_head

    session.close()


def test_resolve_head_sha_ignores_non_active_worktree_and_falls_back_to_shared(tmp_path):
    """AC1 fallback: CLEANUP (or otherwise non-ACTIVE) must not stamp the old tree.

    A wrong fix that drops the ACTIVE filter would keep stamping a retired
    worktree after release. Locks the resolve_ticket_root fallback to
    workspace.repo_path when no usable ACTIVE row exists.
    """
    from loregarden.services.evidence import resolve_head_sha
    from tests.worktree_helpers import git, make_repo

    shared = make_repo(tmp_path, name="shared")
    retired = make_repo(tmp_path, name="retired-worktree")
    (retired / "only-here.txt").write_text("x", encoding="utf-8")
    git(retired, "add", "-A")
    git(retired, "commit", "-q", "-m", "retired tree")

    shared_head = git(shared, "rev-parse", "HEAD").stdout.strip()
    retired_head = git(retired, "rev-parse", "HEAD").stdout.strip()
    assert shared_head != retired_head

    engine = create_engine(f"sqlite:///{tmp_path / 'evidence-cleanup.sqlite'}")
    SQLModel.metadata.create_all(engine)
    session = Session(engine)

    workspace = Workspace(slug="ev-cu", name="EV-CU", repo_path=str(shared))
    session.add(workspace)
    session.commit()
    session.refresh(workspace)

    ticket = Ticket(
        external_id="ev-cu-1",
        workspace_id=workspace.id,
        title="Evidence cleanup fallback",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)

    run = AgentRun(
        run_code="ev_cu_run",
        workspace_id=workspace.id,
        ticket_id=ticket.id,
        agent_id="test_breaker",
        stage_key="test-break",
    )
    session.add(run)
    session.commit()
    session.refresh(run)

    session.add(
        Worktree(
            workspace_id=workspace.id,
            agent_run_id=run.id,
            ticket_id=ticket.id,
            worktree_path=str(retired),
            state=WorktreeState.CLEANUP,
        )
    )
    session.commit()

    assert resolve_head_sha(session, ticket) == shared_head
    session.close()


def test_resolve_head_sha_returns_empty_when_workspace_row_missing(tmp_path):
    """AC1: no Workspace row → "" (cannot stamp a commit that does not exist)."""
    from types import SimpleNamespace

    from loregarden.services.evidence import resolve_head_sha

    engine = create_engine(f"sqlite:///{tmp_path / 'evidence-nows.sqlite'}")
    SQLModel.metadata.create_all(engine)
    session = Session(engine)

    # FK would refuse a Ticket row pointing at a missing workspace; the helper
    # only reads ticket.workspace_id, so a stand-in is enough to hit the miss.
    orphan = SimpleNamespace(workspace_id="missing-workspace-id")
    assert resolve_head_sha(session, orphan) == ""
    session.close()
