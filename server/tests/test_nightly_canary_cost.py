"""What a nightly canary costs: a night that can only repeat its last pass is skipped,
and a canary that runs does so on a cheap model its own ticket pins.

The dispatch is a fake (`_Dispatch`), as in `test_nightly_canary`: nothing here
queues a lane or spawns an agent.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from loregarden.agents import cli_adapters
from loregarden.agents.cli_adapters import resolve_cli_invocation
from loregarden.config import settings
from loregarden.models.domain import (
    CanaryStatus,
    DoctorStatus,
    Ticket,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
    WorkspaceCanaryRun,
)
from loregarden.services import canary_findings, canary_fingerprint, canary_history, nightly_canary
from loregarden.services.cli_settings import get_ticket_orchestration_runtime
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.testing.factories import DEFAULT_CRITERIA
from sqlmodel import Session, select
from tests.test_nightly_canary import (  # noqa: F401 - fixtures used by name
    NIGHT,
    _Dispatch,
    _workspace,
    canary_on_fixture,
    profile_fixture,
)


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session, git_repo: Path) -> Workspace:
    return _workspace(db_session, str(git_repo))


def _night(offset: int) -> str:
    return (date.fromisoformat(NIGHT) + timedelta(days=offset)).isoformat()


def _start(session: Session, workspace: Workspace, night: str, dispatch: _Dispatch):
    run = nightly_canary.start_canary(session, workspace, night, dispatch=dispatch)
    assert run is not None
    return run


def _settle(session: Session, run: WorkspaceCanaryRun, status: CanaryStatus) -> None:
    """Give ``run`` a verdict without running anything: only the row is read."""
    run.status = status
    session.add(run)
    session.commit()


def _passed_night(session: Session, workspace: Workspace, offset: int = 0) -> WorkspaceCanaryRun:
    run = _start(session, workspace, _night(offset), _Dispatch())
    assert run.status is CanaryStatus.RUNNING and run.input_fingerprint
    _settle(session, run, CanaryStatus.PASSED)
    return run


# ---- skipping ----------------------------------------------------------------


def test_a_night_whose_inputs_match_the_last_pass_is_skipped_at_no_cost(
    db_session: Session, workspace: Workspace, profile
):
    passed = _passed_night(db_session, workspace)
    tickets_before = len(db_session.exec(select(Ticket)).all())
    dispatch = _Dispatch()

    run = _start(db_session, workspace, _night(1), dispatch)

    assert run.status is CanaryStatus.SKIPPED
    assert dispatch.queued == [], "a skipped night queues nothing"
    assert len(db_session.exec(select(Ticket)).all()) == tickets_before, "and creates no ticket"
    assert run.input_fingerprint == passed.input_fingerprint
    assert passed.night in run.cause and run.total_tokens == 0 and run.runs == 0
    assert run.finished_at is not None
    assert nightly_canary.start_canary(db_session, workspace, _night(1), dispatch=dispatch) is None


def _change_workspace_pin(session: Session, workspace: Workspace) -> None:
    workspace.claude_model = "claude-opus-5"
    session.add(workspace)
    session.commit()


def _change_workflow(session: Session, workspace: Workspace) -> None:
    template = session.get(WorkflowTemplate, workspace.workflow_template_id)
    stages = [
        WorkflowStageDef(
            key="implement",
            name="Implement",
            order=1,
            agent_id="backend_implementer",
            timeout_seconds=900,
        ),
        WorkflowStageDef(key="done", name="Done", order=2, terminal=True),
    ]
    template.stages_json = json.dumps([stage.model_dump(mode="json") for stage in stages])
    session.add(template)
    session.commit()


def _change_profile(_session: Session, _workspace: Workspace, profile) -> None:
    profile.gates.commands = ["true"]


def _change_canary_model(_session: Session, _workspace: Workspace, monkeypatch) -> None:
    monkeypatch.setattr(settings, "nightly_canary_claude_model", "claude-sonnet-5")


@pytest.mark.parametrize(
    ("change", "component"),
    [
        (_change_workspace_pin, "workspace"),
        (_change_workflow, "workflow"),
        (_change_profile, "profile"),
        (_change_canary_model, "canary_runtime"),
    ],
)
def test_a_changed_input_runs_the_canary_and_names_what_moved(
    db_session: Session, workspace: Workspace, profile, monkeypatch, change, component
):
    passed = _passed_night(db_session, workspace)
    extra = {"_change_profile": (profile,), "_change_canary_model": (monkeypatch,)}
    change(db_session, workspace, *extra.get(change.__name__, ()))
    dispatch = _Dispatch()

    run = _start(db_session, workspace, _night(1), dispatch)

    assert run.status is CanaryStatus.RUNNING
    assert dispatch.queued == [run.canary_ticket_id]
    assert canary_fingerprint.changed_inputs(passed.input_fingerprint, run.input_fingerprint) == [
        component
    ]


def test_a_changed_agent_definition_moves_the_fingerprint(
    db_session: Session, workspace: Workspace, profile, monkeypatch
):
    before = canary_fingerprint.pipeline_fingerprint(db_session, workspace, profile)
    real = canary_fingerprint.studio_agent_config

    def edited(session, agent_id):
        config = real(session, agent_id) or {}
        return {**config, "role_body": "an edited role"}

    monkeypatch.setattr(canary_fingerprint, "studio_agent_config", edited)
    after = canary_fingerprint.pipeline_fingerprint(db_session, workspace, profile)

    assert canary_fingerprint.changed_inputs(before, after) == ["agents"]


def test_a_gate_script_edit_moves_the_fingerprint_and_bytecode_does_not(tmp_path: Path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "gate.sh").write_text("exit 0\n", encoding="utf-8")
    before = canary_fingerprint._directory_digest(scripts)

    (scripts / "__pycache__").mkdir()
    (scripts / "__pycache__" / "gate.cpython-311.pyc").write_bytes(b"\0")
    (scripts / ".DS_Store").write_bytes(b"\0")
    assert canary_fingerprint._directory_digest(scripts) == before

    (scripts / "gate.sh").write_text("exit 1\n", encoding="utf-8")
    assert canary_fingerprint._directory_digest(scripts) != before


def test_a_failed_last_canary_runs_even_with_unchanged_inputs(
    db_session: Session, workspace: Workspace, profile
):
    failed = _start(db_session, workspace, _night(0), _Dispatch())
    _settle(db_session, failed, CanaryStatus.FAILED)
    dispatch = _Dispatch()

    run = _start(db_session, workspace, _night(1), dispatch)

    assert run.input_fingerprint == failed.input_fingerprint, "the inputs did not change"
    assert run.status is CanaryStatus.RUNNING and dispatch.queued == [run.canary_ticket_id]


def test_an_unchanged_workspace_still_runs_at_the_staleness_bound(
    db_session: Session, workspace: Workspace, profile, monkeypatch
):
    monkeypatch.setattr(settings, "nightly_canary_max_skip_days", 3)
    _passed_night(db_session, workspace)

    statuses = [_start(db_session, workspace, _night(n), _Dispatch()).status for n in (1, 2, 3)]

    assert statuses == [CanaryStatus.SKIPPED, CanaryStatus.SKIPPED, CanaryStatus.RUNNING]


def test_a_pass_without_a_fingerprint_is_no_reason_to_skip(
    db_session: Session, workspace: Workspace, profile
):
    legacy = _passed_night(db_session, workspace)
    legacy.input_fingerprint = ""  # a row written before fingerprints
    db_session.add(legacy)
    db_session.commit()

    run = _start(db_session, workspace, _night(1), _Dispatch())

    assert run.status is CanaryStatus.RUNNING


def test_an_unreadable_input_runs_the_canary_and_records_no_fingerprint(
    db_session: Session, workspace: Workspace, profile, caplog, monkeypatch
):
    _passed_night(db_session, workspace)

    def unreadable(root: Path) -> str:
        raise canary_fingerprint.FingerprintUnavailable(f"{root} could not be read: denied")

    monkeypatch.setattr(canary_fingerprint, "_directory_digest", unreadable)

    run = _start(db_session, workspace, _night(1), _Dispatch())

    assert run.status is CanaryStatus.RUNNING and run.input_fingerprint == ""
    assert "could not be fingerprinted" in caplog.text


def test_a_skipped_night_is_accounted_for_in_the_doctor_and_the_history(
    db_session: Session, workspace: Workspace, profile, canary_on
):
    _passed_night(db_session, workspace)
    _start(db_session, workspace, _night(1), _Dispatch())

    finding = canary_findings.check_nightly_canary(db_session, workspace, Path(workspace.repo_path))
    [history] = canary_history.workspace_canaries(db_session, [workspace], 7)

    assert finding.status is DoctorStatus.PASS
    assert f"{_night(1)} canary" in finding.finding and "skipped" in finding.finding
    assert [night.status for night in history.nights] == [
        CanaryStatus.SKIPPED,
        CanaryStatus.PASSED,
    ]
    # The next night is not missed: the skipped night is a row.
    assert nightly_canary.record_missed_nights(db_session, workspace, _night(2)) == []


# ---- the canary's model ------------------------------------------------------


def _claude_invocation(ticket: Ticket, workspace: Workspace, tmp_path: Path):
    """The stage run's invocation, built the way `CliAgentExecutor` builds it."""
    runtime = get_ticket_orchestration_runtime(ticket)
    prompt_file = tmp_path / "prompt.md"
    prompt_file.write_text("p", encoding="utf-8")
    return resolve_cli_invocation(
        agent_id="backend_implementer",
        prompt="p",
        prompt_file=prompt_file,
        skill_name="",
        workspace_root=tmp_path,
        workspace=workspace,
        ticket_adapter=runtime.cli_adapter,
        ticket_claude_model=runtime.claude_model,
        ticket_codex_model=runtime.codex_model,
        ticket_claude_effort=runtime.claude_effort,
        stage_model="opus",
        agent_model="opus",
        # The provider the dispatch chose (`choice_for_run`); pytest forces `local`.
        selected_adapter="claude",
    )


def test_a_canary_runs_on_the_cheap_model_and_a_real_ticket_does_not(
    db_session: Session, workspace: Workspace, profile, monkeypatch, tmp_path
):
    for name in ("LOREGARDEN_CLAUDE_MODEL", "LOREGARDEN_CLAUDE_EFFORT", "LOREGARDEN_CLI_COMMAND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli_adapters, "permission_bypass_enabled", lambda: True)
    workspace.cli_adapter = "claude"
    workspace.claude_model = "claude-opus-5"
    workspace.claude_effort = "high"
    db_session.add(workspace)
    db_session.commit()
    run = _start(db_session, workspace, _night(0), _Dispatch())
    canary = db_session.get(Ticket, run.canary_ticket_id)
    tickets = TicketService(db_session)
    milestone = tickets.create_ticket(
        workspace_slug=workspace.slug, title="Real work", work_item_type=WorkItemType.MILESTONE
    )
    real = tickets.create_ticket(
        workspace_slug=workspace.slug,
        title="A real ticket",
        work_item_type=WorkItemType.FEATURE,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=milestone.id,
    )

    cheap = _claude_invocation(canary, workspace, tmp_path)
    normal = _claude_invocation(real, workspace, tmp_path)

    assert (cheap.model, cheap.effort) == ("sonnet", "low")
    assert (normal.model, normal.effort) == ("opus", "high"), "the stage pin, untouched"
    assert real.orchestration_runtime_json == "{}"
    root = db_session.get(Ticket, run.canary_root_ticket_id)
    assert root.orchestration_runtime_json == "{}", "only the ticket that runs carries the pin"
