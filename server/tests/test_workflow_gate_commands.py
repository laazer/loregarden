"""Workflow-level gate commands: stored on the workflow, run on every handoff.

A workflow's `gate_commands` run on leaving any of its stages, after the
workspace profile's commands and before the stage's own, and only while the
workspace's gates are switched on. They live on the Studio draft and the
published template, travel through publish and restore, resolve from the
version a ticket is pinned to, and a draft whose list differs from its
template's is drifted.
"""

import json
import stat

import pytest
from loregarden.config import settings
from loregarden.db.migration_utils import table_columns
from loregarden.db.versions import REGISTRY, workflow_gate_commands
from loregarden.models.domain import (
    StudioWorkflow,
    StudioWorkflowCreate,
    StudioWorkflowStage,
    StudioWorkflowUpdate,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.services.gates.gate_runner import collect_gate_commands, run_transition_gates
from loregarden.services.gates.workflow_gates import workflow_gate_commands_for
from loregarden.services.orchestration_profile import GatesConfig, OrchestrationProfile
from loregarden.services.studio_drift import detect_drift
from loregarden.services.studio_service import StudioService
from sqlalchemy import create_engine, text
from sqlmodel import Session, select

SLUG = "wf-gates"
MIGRATION_ID = "20261210_workflow_gate_commands"


def _profile(*commands: str, enabled: bool = True) -> OrchestrationProfile:
    return OrchestrationProfile(
        slug="demo", gates=GatesConfig(enabled=enabled, commands=list(commands))
    )


def _stages() -> list[StudioWorkflowStage]:
    return [
        StudioWorkflowStage(key="plan", name="Plan", order=1, agent_id="planner"),
        StudioWorkflowStage(key="verify", name="Verify", order=2, agent_id="verifier"),
        StudioWorkflowStage(key="done", name="Done", order=3, terminal=True),
    ]


def _draft(db_session: Session) -> StudioWorkflow:
    return db_session.exec(select(StudioWorkflow).where(StudioWorkflow.slug == SLUG)).one()


def _template(db_session: Session) -> WorkflowTemplate:
    template = db_session.get(WorkflowTemplate, _draft(db_session).published_template_id)
    assert template is not None
    return template


def _published(db_session: Session, gate_commands: list[str]) -> WorkflowTemplate:
    svc = StudioService(db_session)
    svc.create_workflow(
        StudioWorkflowCreate(slug=SLUG, name=SLUG, stages=_stages(), gate_commands=gate_commands)
    )
    svc.publish_workflow(SLUG)
    return _template(db_session)


# --- the migration -----------------------------------------------------------


@pytest.fixture(name="legacy_conn")
def legacy_conn_fixture(tmp_path):
    """Both tables as they stood before the migration: no gate column."""
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as conn:
        for table in ("studio_workflows", "workflow_templates"):
            conn.execute(
                text(
                    f"CREATE TABLE {table} (id VARCHAR PRIMARY KEY, slug VARCHAR NOT NULL, "
                    "stages_json VARCHAR NOT NULL DEFAULT '[]')"
                )
            )
            conn.execute(text(f"INSERT INTO {table} (id, slug) VALUES ('row1', 'old')"))  # noqa: S608 - constant
        yield conn
    engine.dispose()


def test_migration_is_registered_after_the_worktree_setup_migration():
    entry = next(item for item in REGISTRY.registered() if item.id == MIGRATION_ID)
    assert entry.after == "20261210_workspace_worktree_setup"


def test_migration_adds_the_column_to_both_tables_and_old_rows_read_empty(legacy_conn):
    workflow_gate_commands.m_workflow_gate_commands(legacy_conn)
    for table in ("studio_workflows", "workflow_templates"):
        assert "gate_commands_json" in table_columns(legacy_conn, table)
        stored = legacy_conn.execute(
            text(f"SELECT gate_commands_json FROM {table} WHERE id = 'row1'")  # noqa: S608 - constant
        ).scalar_one()
        assert json.loads(stored) == []


def test_migration_run_twice_is_a_no_op(legacy_conn):
    workflow_gate_commands.m_workflow_gate_commands(legacy_conn)
    before = {t: table_columns(legacy_conn, t) for t in ("studio_workflows", "workflow_templates")}
    workflow_gate_commands.m_workflow_gate_commands(legacy_conn)
    after = {t: table_columns(legacy_conn, t) for t in ("studio_workflows", "workflow_templates")}
    assert after == before


# --- collect_gate_commands: order, dedupe, disabled --------------------------


def test_levels_run_workspace_then_workflow_then_stage():
    stage = WorkflowStageDef(key="implement", name="Implement", gate_commands=["stage-cmd"])
    commands = collect_gate_commands(
        _profile("ws-cmd"),
        from_stage="implement",
        to_stage="review",
        stage_def=stage,
        workflow_commands=["wf-cmd"],
    )
    assert commands == ["ws-cmd", "wf-cmd", "stage-cmd"]


def test_a_command_listed_at_two_levels_runs_once_at_the_first():
    stage = WorkflowStageDef(
        key="implement", name="Implement", gate_commands=["wf-cmd", "ws-cmd", "stage-cmd"]
    )
    commands = collect_gate_commands(
        _profile("ws-cmd"),
        from_stage="implement",
        to_stage="review",
        stage_def=stage,
        workflow_commands=["ws-cmd", "wf-cmd"],
    )
    assert commands == ["ws-cmd", "wf-cmd", "stage-cmd"]


def test_workflow_commands_run_without_a_stage_definition():
    commands = collect_gate_commands(
        _profile(), from_stage="plan", to_stage="verify", workflow_commands=["wf-cmd"]
    )
    assert commands == ["wf-cmd"]


def test_workflow_commands_do_not_run_while_workspace_gates_are_off():
    stage = WorkflowStageDef(key="implement", name="Implement", gate_commands=["stage-cmd"])
    commands = collect_gate_commands(
        _profile("ws-cmd", enabled=False),
        from_stage="implement",
        to_stage="review",
        stage_def=stage,
        workflow_commands=["wf-cmd"],
    )
    assert commands == []


# --- publish, restore, drift --------------------------------------------------


def test_create_trims_blank_and_repeated_commands(db_session: Session):
    view = StudioService(db_session).create_workflow(
        StudioWorkflowCreate(
            slug=SLUG, name=SLUG, stages=_stages(), gate_commands=[" lint ", "", "lint", "test"]
        )
    )
    assert view.gate_commands == ["lint", "test"]


def test_publish_carries_the_workflow_gates_to_the_template(db_session: Session):
    template = _published(db_session, ["lint", "test"])
    assert json.loads(template.gate_commands_json) == ["lint", "test"]
    view = StudioService(db_session).get_workflow(template.slug)
    assert view is not None
    assert view.gate_commands == ["lint", "test"]


def test_an_update_without_gate_commands_keeps_them(db_session: Session):
    _published(db_session, ["lint"])
    view = StudioService(db_session).update_workflow(SLUG, StudioWorkflowUpdate(name="renamed"))
    assert view.gate_commands == ["lint"]


def test_restoring_a_version_restores_its_workflow_gates(db_session: Session):
    svc = StudioService(db_session)
    first = _published(db_session, ["lint"])
    first_version = first.version
    svc.update_workflow(SLUG, StudioWorkflowUpdate(gate_commands=["lint", "test"]))
    svc.publish_workflow(SLUG)
    assert json.loads(_template(db_session).gate_commands_json) == ["lint", "test"]

    restored = svc.restore_workflow_version(SLUG, first_version)
    assert restored.gate_commands == ["lint"]
    assert json.loads(_template(db_session).gate_commands_json) == ["lint"]


def test_a_freshly_published_draft_with_workflow_gates_is_not_drifted(db_session: Session):
    """The control for the next test: equal lists are not drift."""
    _published(db_session, ["lint"])
    assert detect_drift(db_session, _draft(db_session)).drifted is False


def test_a_draft_whose_workflow_gates_changed_is_drifted(db_session: Session):
    _published(db_session, ["lint"])
    StudioService(db_session).update_workflow(
        SLUG, StudioWorkflowUpdate(gate_commands=["lint", "test"])
    )
    drift = detect_drift(db_session, _draft(db_session))
    assert drift.drifted is True
    assert drift.draft_gate_commands == ["lint", "test"]
    assert drift.template_gate_commands == ["lint"]
    assert drift.stages_changed == {}


# --- a real transition --------------------------------------------------------


def _ticket_on(db_session: Session, template: WorkflowTemplate, version: int | None) -> Ticket:
    ws = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    ticket = Ticket(
        external_id="wf-gates-ticket",
        workspace_id=ws.id,
        title="Mid-workflow",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key="plan",
    )
    db_session.add(ticket)
    db_session.flush()
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            template_version=version,
            current_stage_key="plan",
            stages_json="[]",
        )
    )
    db_session.commit()
    return ticket


def test_a_ticket_resolves_the_workflow_gates_of_its_pinned_version(db_session: Session):
    """A publish that adds a workflow gate does not reach a ticket pinned before
    it, exactly as a stage gate added then would not."""
    svc = StudioService(db_session)
    template = _published(db_session, ["lint"])
    ticket = _ticket_on(db_session, template, template.version)
    svc.update_workflow(SLUG, StudioWorkflowUpdate(gate_commands=["lint", "test"]))
    svc.publish_workflow(SLUG)

    assert workflow_gate_commands_for(db_session, ticket) == ["lint"]


def test_a_ticket_with_no_workflow_has_no_workflow_gates(db_session: Session):
    ticket = Ticket(id="loose", external_id="loose-1", workspace_id="ws", title="Loose")
    assert workflow_gate_commands_for(db_session, ticket) == []


def test_a_transition_runs_the_workflow_command(db_session: Session, tmp_path, monkeypatch):
    """End to end: the command stored on the template runs on a handoff whose
    stage lists no gate of its own."""
    monkeypatch.setattr(settings, "docker_capacity_enabled", False)
    gate = tmp_path / "wf-gate.sh"
    gate.write_text('#!/bin/sh\ntouch "$(dirname "$0")/wf-ran"\n', encoding="utf-8")
    gate.chmod(gate.stat().st_mode | stat.S_IEXEC)
    template = _published(db_session, [str(gate)])
    ticket = _ticket_on(db_session, template, None)
    ws = Workspace(slug="demo", name="Demo", repo_path=str(tmp_path))

    result = run_transition_gates(
        db_session,
        _profile(),
        ws,
        ticket,
        from_stage="plan",
        to_stage="verify",
        stage_def=WorkflowStageDef(key="plan", name="Plan"),
    )

    assert result.ok, result.message
    assert result.commands == (str(gate),)
    assert (tmp_path / "wf-ran").is_file()
