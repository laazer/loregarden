"""A review stage dispatches the lenses a ticket's diff calls for (lg-adopt-from-3448).

`visual_qa` ran on every ticket, and 203 of its 223 runs in 30 days were on
tickets that changed no UI file. A lane may now declare `dispatch_when_paths` on
the template; a lane with none runs always, and a lane left out is written on
the stage beside the ones that ran, so a ticket with fewer reviewers never reads
as fully reviewed.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.db.versions import blobert_language_lane_dispatch_paths as blobert
from loregarden.db.versions import visual_qa_dispatch_paths as loregarden_tdd
from loregarden.models.domain import (
    AgentRun,
    ExternalHarness,
    ParallelAgentSpec,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.external_harness import (
    begin_external_stage,
    finish_external_stage,
    start_external_orchestration,
)
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.review_dispatch import members_called_for, skip_reason
from loregarden.services.review_relens import decide_lenses
from loregarden.services.workflow_state import initial_stages_json, parse_stage_notes
from sqlmodel import Session, select

STAGE = "review"
ARCH = "architecture_reviewer"
UI_PREFIX = "client/src/pages"


def _report(status: str) -> str:
    return (
        "<<<LOREGARDEN_STAGE_REPORT>>>\n"
        f'{{"status": "{status}", "confidence": 0.9}}\n'
        "<<<END_STAGE_REPORT>>>\n"
    )


def _review_stage(*, ui_trigger: bool = True) -> WorkflowStageDef:
    return WorkflowStageDef(
        key=STAGE,
        name="Review",
        order=2,
        stage_type="parallel",
        parallel_agents=[
            ParallelAgentSpec(agent_id=ARCH),
            ParallelAgentSpec(
                agent_id=VISUAL_QA_AGENT_ID,
                dispatch_when_paths=[UI_PREFIX] if ui_trigger else [],
            ),
        ],
    )


def _repo(root):
    root.mkdir(parents=True, exist_ok=True)
    for args in (
        ["init", "-b", "main"],
        ["config", "user.email", "test@example.com"],
        ["config", "user.name", "Test"],
    ):
        run_git(args, cwd=root, check=True, capture_output=True)
    (root / "README.md").write_text("# review dispatch\n", encoding="utf-8")
    run_git(["add", "."], cwd=root, check=True, capture_output=True)
    run_git(["commit", "-m", "init"], cwd=root, check=True, capture_output=True)
    return root


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, tmp_path) -> Ticket:
    """A ticket parked on a two-lane review stage whose visual lane has a trigger."""
    workspace = Workspace(
        slug=f"review-dispatch-{uuid4()}",
        name="Review dispatch",
        repo_path=str(_repo(tmp_path / "review-dispatch-repo")),
    )
    db_session.add(workspace)
    db_session.commit()
    db_session.refresh(workspace)
    stages = [
        WorkflowStageDef(
            key="implement", name="Implement", order=1, agent_id="backend_implementer"
        ),
        _review_stage(),
        WorkflowStageDef(key="done", name="Done", order=3, terminal=True),
    ]
    template = WorkflowTemplate(
        slug=f"review-dispatch-tpl-{uuid4()}",
        name="Review dispatch template",
        stages_json=json.dumps([stage.model_dump(mode="json") for stage in stages]),
        transitions_json=json.dumps(
            [
                {"from": "implement", "to": STAGE, "when": "pass"},
                {"from": STAGE, "to": "done", "when": "pass"},
                {"from": STAGE, "to": "implement", "when": "reject"},
            ]
        ),
    )
    db_session.add(template)
    db_session.commit()
    db_session.refresh(template)
    ticket = Ticket(
        external_id=f"review-dispatch-{uuid4()}",
        workspace_id=workspace.id,
        title="Review only what the diff calls for",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key=STAGE,
        workflow_stage_status=StageStatus.PENDING,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=STAGE,
            stages_json=initial_stages_json(stages),
        )
    )
    db_session.commit()
    return ticket


def _implemented(
    session: Session, ticket: Ticket, changed: list[str] | None, *, stage_key: str = "implement"
) -> None:
    """A settled earlier run. ``changed=None`` means it recorded nothing."""
    when = datetime.now(timezone.utc) - timedelta(hours=1)
    run = AgentRun(
        run_code=f"{stage_key}-{uuid4()}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        skill_name="",
        stage_key=stage_key,
        status=RunStatus.SUCCEEDED,
        created_at=when,
    )
    if changed is not None:
        run.changed_paths_json = json.dumps(changed)
        run.changed_paths_recorded_at = when
    session.add(run)
    session.commit()


def _decisions(session: Session, ticket: Ticket, stage_def: WorkflowStageDef):
    return {d.spec.agent_id: d for d in decide_lenses(session, ticket, stage_def, STAGE)}


# -- AC1: the trigger decides, both ways ------------------------------------------


def test_a_diff_touching_no_trigger_path_skips_the_lane_naming_the_trigger_set(
    db_session: Session, ticket: Ticket
):
    _implemented(db_session, ticket, ["server/loregarden/services/x.py"])

    decisions = _decisions(db_session, ticket, _review_stage())

    assert decisions[VISUAL_QA_AGENT_ID].rerun is False
    assert UI_PREFIX in decisions[VISUAL_QA_AGENT_ID].reason
    assert "dispatch_when_paths" in decisions[VISUAL_QA_AGENT_ID].reason
    assert decisions[ARCH].rerun is True


def test_a_diff_touching_one_trigger_path_dispatches_the_lane(db_session: Session, ticket: Ticket):
    _implemented(db_session, ticket, ["server/x.py", f"{UI_PREFIX}/Board.tsx"])

    assert _decisions(db_session, ticket, _review_stage())[VISUAL_QA_AGENT_ID].rerun is True


def test_a_prefix_matches_a_directory_not_a_sibling_sharing_its_spelling(
    db_session: Session, ticket: Ticket
):
    _implemented(db_session, ticket, [f"{UI_PREFIX}-legacy/Old.tsx"])

    assert _decisions(db_session, ticket, _review_stage())[VISUAL_QA_AGENT_ID].rerun is False


def test_an_unrecorded_diff_dispatches_the_lane(db_session: Session, ticket: Ticket):
    """Every unknown dispatches: an unrecorded run may have touched the UI."""
    _implemented(db_session, ticket, ["server/x.py"])
    _implemented(db_session, ticket, None, stage_key="verify")

    assert _decisions(db_session, ticket, _review_stage())[VISUAL_QA_AGENT_ID].rerun is True


def test_a_ticket_with_no_run_on_record_dispatches_the_lane(db_session: Session, ticket: Ticket):
    """No run is no evidence of what changed, so it is unknown, not an empty diff."""
    assert _decisions(db_session, ticket, _review_stage())[VISUAL_QA_AGENT_ID].rerun is True


def test_the_stage_s_own_runs_do_not_move_the_answer(db_session: Session, ticket: Ticket):
    """A reviewer's own writes would otherwise flip a lane to outstanding mid-stage."""
    _implemented(db_session, ticket, ["server/x.py"])
    _implemented(db_session, ticket, [f"{UI_PREFIX}/Fix.tsx"], stage_key=STAGE)

    assert members_called_for(db_session, ticket, _review_stage(), STAGE) == [
        ParallelAgentSpec(agent_id=ARCH)
    ]


# -- AC2: declared on the template; no declaration keeps today's behaviour ---------


def test_a_lane_with_no_trigger_is_dispatched_whatever_the_diff(
    db_session: Session, ticket: Ticket
):
    _implemented(db_session, ticket, ["server/x.py"])

    decisions = _decisions(db_session, ticket, _review_stage(ui_trigger=False))

    assert all(decision.rerun for decision in decisions.values())


def test_the_trigger_is_read_from_the_stored_template_stage(db_session: Session, ticket: Ticket):
    instance = db_session.exec(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == ticket.id)
    ).one()
    stored = db_session.get(WorkflowTemplate, instance.template_id)
    stages = [WorkflowStageDef.model_validate(raw) for raw in json.loads(stored.stages_json)]
    review = next(stage for stage in stages if stage.key == STAGE)

    lanes = {spec.agent_id: spec.dispatch_when_paths for spec in review.parallel_agents}
    assert lanes == {ARCH: [], VISUAL_QA_AGENT_ID: [UI_PREFIX]}


@pytest.mark.parametrize(
    ("slug", "migrate", "paths"),
    [
        (
            loregarden_tdd.TEMPLATE,
            loregarden_tdd.m_visual_qa_dispatch_paths,
            loregarden_tdd.VISUAL_QA_DISPATCH_PATHS,
        ),
    ],
)
def test_the_migration_declares_the_trigger_on_visual_qa_alone_and_is_idempotent(
    db_session: Session, slug, migrate, paths
):
    lanes = [{"agent_id": agent} for agent in (ARCH, "static_qa", VISUAL_QA_AGENT_ID)]
    existing = db_session.exec(
        select(WorkflowTemplate).where(WorkflowTemplate.slug == slug)
    ).first()
    template = existing or WorkflowTemplate(slug=slug, name=slug, transitions_json="[]")
    template.stages_json = json.dumps(
        [{"key": STAGE, "name": "Review", "stage_type": "parallel", "parallel_agents": lanes}]
    )
    template.version = 7
    db_session.add(template)
    db_session.commit()

    connection = db_session.connection()
    migrate(connection)
    migrate(connection)
    db_session.commit()
    db_session.refresh(template)

    stored = json.loads(template.stages_json)[0]["parallel_agents"]
    assert {lane["agent_id"]: lane.get("dispatch_when_paths") for lane in stored} == {
        ARCH: None,
        "static_qa": None,
        VISUAL_QA_AGENT_ID: paths,
    }
    assert template.version == 8


# -- AC1 + AC3 through both drivers -------------------------------------------------


def _note(session: Session, ticket: Ticket) -> str:
    instance = session.exec(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == ticket.id)
    ).one()
    session.refresh(instance)
    return parse_stage_notes(instance).get(STAGE, "")


def test_the_external_driver_opens_no_skipped_lane_and_settles_without_it(
    db_session: Session, ticket: Ticket
):
    _implemented(db_session, ticket, ["server/x.py"])
    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CLAUDE_CODE)

    stage = begin_external_stage(db_session, orch_run, stage_key=STAGE)
    assert [run.agent_id for run in stage.runs] == [ARCH]

    # AC3: the skipped lane is on the stage, beside the one that ran, with why.
    note = _note(db_session, ticket)
    assert f"{ARCH}: ran" in note
    assert f"{VISUAL_QA_AGENT_ID}: skipped" in note
    assert UI_PREFIX in note

    # A resume asks the diff again rather than opening the lane it left out.
    again = begin_external_stage(db_session, orch_run, stage_key=STAGE)
    assert [run.agent_id for run in again.runs] == [ARCH]

    finished = finish_external_stage(
        db_session, db_session.get(AgentRun, stage.runs[0].agent_run_id), transcript=_report("pass")
    )
    assert finished.stage_finalized
    assert finished.outstanding_members == 0
    assert OrchestrationService(db_session).stage_status(ticket, STAGE) == StageStatus.DONE


def test_the_builtin_driver_runs_only_the_lanes_the_diff_calls_for(
    db_session: Session, ticket: Ticket, monkeypatch
):
    from loregarden.agents.executors.cli import CliAgentExecutor

    _implemented(db_session, ticket, ["server/x.py"])
    executed: list[str] = []

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        executed.append(run.agent_id)
        run.status = RunStatus.SUCCEEDED
        run.stdout = _report("pass")
        self.session.add(run)
        self.session.commit()
        return run

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)
    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CLAUDE_CODE)
    builtin = BuiltinOrchestrator(db_session)

    ok, _ = builtin._execute_parallel_stage(ticket, orch_run, _review_stage(), STAGE)

    assert ok is True
    assert executed == [ARCH]
    assert f"{VISUAL_QA_AGENT_ID}: skipped" in _note(db_session, ticket)
    assert OrchestrationService(db_session).stage_status(ticket, STAGE) == StageStatus.DONE
    assert (
        db_session.exec(
            select(AgentRun).where(
                AgentRun.ticket_id == ticket.id, AgentRun.agent_id == VISUAL_QA_AGENT_ID
            )
        ).first()
        is None
    )


def test_a_builtin_resume_does_not_open_the_lane_the_diff_left_out(
    db_session: Session, ticket: Ticket
):
    _implemented(db_session, ticket, ["server/x.py"])
    stage_def = _review_stage()

    pending = BuiltinOrchestrator(db_session)._incomplete_parallel_specs(
        ticket, stage_def, STAGE, stage_def.parallel_agents
    )

    assert [spec.agent_id for spec in pending] == [ARCH]


def test_blobert_s_migration_declares_its_two_language_lanes_and_nothing_else(
    db_session: Session,
):
    lanes = [
        {"agent_id": agent}
        for agent in (
            blobert.GDSCRIPT_REVIEWER,
            "static_qa",
            ARCH,
            blobert.PYTHON_REVIEWER,
            "security_reviewer",
        )
    ]
    existing = db_session.exec(
        select(WorkflowTemplate).where(WorkflowTemplate.slug == blobert.TEMPLATE)
    ).first()
    template = existing or WorkflowTemplate(
        slug=blobert.TEMPLATE, name="blobert", transitions_json="[]"
    )
    template.stages_json = json.dumps(
        [
            {
                "key": blobert.SCRIPT_REVIEW_STAGE,
                "name": "Script review",
                "stage_type": "parallel",
                "parallel_agents": lanes,
            }
        ]
    )
    template.version = 10
    db_session.add(template)
    db_session.commit()

    connection = db_session.connection()
    blobert.m_blobert_language_lane_dispatch_paths(connection)
    blobert.m_blobert_language_lane_dispatch_paths(connection)
    db_session.commit()
    db_session.refresh(template)

    stored = json.loads(template.stages_json)[0]["parallel_agents"]
    assert {lane["agent_id"]: lane.get("dispatch_when_paths") for lane in stored} == {
        blobert.GDSCRIPT_REVIEWER: blobert.GDSCRIPT_DISPATCH_PATHS,
        "static_qa": None,
        ARCH: None,
        blobert.PYTHON_REVIEWER: blobert.PYTHON_DISPATCH_PATHS,
        "security_reviewer": None,
    }
    assert template.version == 11  # one republication for both lanes


@pytest.mark.parametrize(
    ("changed", "gdscript", "python"),
    [
        (["scripts/absorption/essence_accumulator.gd"], True, False),
        (["scenes/levels/sandbox/absorption_prototypes_3d.tscn"], True, False),
        (["project.godot"], True, False),
        (["asset_generation/python/src/model_registry/schema.py"], False, True),
        (["asset_generation/web/backend/app.py"], False, True),
        (
            ["asset_generation/web/frontend/src/components/Preview/CreaturePreview.tsx"],
            False,
            False,
        ),
        (["native/cartoon_terrain/crates/terrain_core/tests/slice_map_fixture.rs"], False, False),
        (["tests/ci/test_hooks.py"], True, True),
    ],
)
def test_blobert_s_language_lanes_follow_the_files_their_language_lives_in(
    changed, gdscript, python
):
    """Paths from blobert's own recorded rounds, plus the one overlap a prefix cannot split."""
    gd_lane = ParallelAgentSpec(
        agent_id=blobert.GDSCRIPT_REVIEWER, dispatch_when_paths=blobert.GDSCRIPT_DISPATCH_PATHS
    )
    py_lane = ParallelAgentSpec(
        agent_id=blobert.PYTHON_REVIEWER, dispatch_when_paths=blobert.PYTHON_DISPATCH_PATHS
    )
    assert (skip_reason(gd_lane, set(changed)) == "") is gdscript
    assert (skip_reason(py_lane, set(changed)) == "") is python
