"""Behavioral tests for shipping studio-sprite-batch, studio-blobert-editor-tdd,
and the sprite-artist agent as built-in seeds (lg-hive-office-2779).
"""

import copy
import json
from unittest.mock import patch

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.core.workflow_loader import get_template_stages
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Skill,
    StageStatus,
    StudioAgent,
    StudioAgentVersion,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowTemplate,
    WorkflowTemplateVersion,
    WorkItemType,
    Workspace,
)
from loregarden.services.orchestration import ApprovalService, OrchestrationService
from loregarden.services.seed import seed_database
from loregarden.services.studio_agent_config import load_role_body
from loregarden.services.studio_service import _studio_stage_from
from loregarden.services.studio_workflow_validation import validate_workflow_definition
from loregarden.services.workflow_state import parse_stage_map
from sqlmodel import Session, select

SPRITE_BATCH_SLUG = "studio-sprite-batch"
EDITOR_TDD_SLUG = "studio-blobert-editor-tdd"
SPRITE_ARTIST_SLUG = "sprite-artist"

EXPECTED_SPRITE_BATCH_STAGES = [
    ("brief", "ui-design-decision"),
    ("generate", "sprite-artist"),
    ("check", "static_qa"),
    ("visual-review", "visual_qa"),
    ("approval", ""),
    ("export", "sprite-artist"),
    ("learning", "learning"),
    ("done", ""),
]

EXPECTED_SPRITE_BATCH_TRANSITIONS = [
    ("brief", "generate", ""),
    ("generate", "check", ""),
    ("check", "visual-review", "pass"),
    ("check", "generate", "reject"),
    ("visual-review", "approval", "pass"),
    ("visual-review", "generate", "reject"),
    ("approval", "export", "pass"),
    ("approval", "generate", "reject"),
    ("export", "learning", ""),
    ("learning", "done", ""),
]

EXPECTED_EDITOR_TDD_STAGES = [
    ("plan", "planner"),
    ("ui-design", "ui-design-decision"),
    ("spec", "spec"),
    ("test-design", "test_designer"),
    ("implement", "implementation_backend"),
    ("verify", "verifier"),
    ("review", "architecture_reviewer"),
    ("ac_gate", "ac_gatekeeper"),
    ("learning", "learning"),
    ("done", ""),
]

EXPECTED_EDITOR_TDD_TRANSITIONS = [
    ("plan", "ui-design", ""),
    ("ui-design", "spec", ""),
    ("spec", "test-design", ""),
    ("test-design", "implement", ""),
    ("test-design", "spec", "reject"),
    ("implement", "verify", ""),
    ("verify", "review", "pass"),
    ("verify", "implement", "reject"),
    ("review", "ac_gate", "pass"),
    ("review", "implement", "reject"),
    ("ac_gate", "learning", "pass"),
    ("ac_gate", "implement", "reject"),
    ("learning", "done", ""),
]


def _validate_template_graph(
    session: Session,
    stages_raw: list[dict],
    transitions: list[dict],
) -> None:
    """Run every publish validator and reference check on a template's stages/transitions."""
    stages = [_studio_stage_from(item) for item in stages_raw]
    stage_keys = {stage.key for stage in stages}

    for tr in transitions:
        src = str(tr.get("from", ""))
        dst = str(tr.get("to", ""))
        if src not in stage_keys:
            raise ValueError(f"Transition source '{src}' is not a stage key")
        if dst not in stage_keys:
            raise ValueError(f"Transition target '{dst}' is not a stage key")

    agent_slugs = {row.slug for row in session.exec(select(StudioAgent)).all()}
    skill_slugs = {row.slug for row in session.exec(select(Skill)).all()}

    for stage in stages:
        for agent_id in (
            [stage.agent_id]
            + [route.agent_id for route in stage.classify_routes]
            + [pa.agent_id for pa in stage.parallel_agents]
        ):
            if agent_id and agent_id not in agent_slugs:
                raise ValueError(f"Unknown agent_id '{agent_id}' on stage '{stage.key}'")
        for skill_name in [stage.skill_name] + [
            route.skill_name for route in stage.classify_routes
        ]:
            if skill_name and skill_name not in skill_slugs:
                raise ValueError(f"Unknown skill_name '{skill_name}' on stage '{stage.key}'")

    validate_workflow_definition(session, stages, transitions)


def _setup_sprite_batch_at_approval(session: Session):
    """Seed a fresh DB, create a studio-sprite-batch ticket at approval, and enter the gate."""
    seed_database(session)
    template = session.exec(
        select(WorkflowTemplate).where(WorkflowTemplate.slug == SPRITE_BATCH_SLUG)
    ).first()
    assert template is not None, f"Missing seeded template {SPRITE_BATCH_SLUG}"
    ws = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    assert ws is not None

    stages = get_template_stages(template)
    ticket = Ticket(
        external_id="sprite-approval-dry-run",
        workspace_id=ws.id,
        title="Sprite batch approval dry run",
        description="Exercise enter_human_gate, approve -> export, reject -> generate",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key="approval",
        workflow_stage_status=StageStatus.PENDING,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)

    done_before_approval = {"brief", "generate", "check", "visual-review"}
    stage_entries = [
        {
            "key": s.key,
            "status": (
                StageStatus.DONE.value
                if s.key in done_before_approval
                else StageStatus.PENDING.value
            ),
        }
        for s in stages
    ]
    instance = WorkflowInstance(
        ticket_id=ticket.id,
        template_id=template.id,
        template_version=template.version,
        current_stage_key="approval",
        stages_json=json.dumps(stage_entries),
    )
    session.add(instance)
    session.commit()

    OrchestrationService(session).enter_human_gate(ticket, stage_key="approval")

    session.refresh(ticket)
    session.refresh(instance)
    approvals = session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.kind == ApprovalKind.WORKFLOW_GATE,
            Approval.stage_key == "approval",
        )
    ).all()
    return ticket, instance, stages, approvals


# ---------------------------------------------------------------------------
# AC1: Fresh empty database seeding
# ---------------------------------------------------------------------------


def test_seed_database_on_empty_db_creates_sprite_workflows_and_agent(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)

        for slug in (SPRITE_BATCH_SLUG, EDITOR_TDD_SLUG):
            tpl = session.exec(
                select(WorkflowTemplate).where(WorkflowTemplate.slug == slug)
            ).first()
            assert tpl is not None, f"Expected WorkflowTemplate '{slug}' to be seeded"
            assert tpl.built_in is True
            assert tpl.source_path == f"agent_context/workflows/{slug}.yaml"
            versions = session.exec(
                select(WorkflowTemplateVersion).where(WorkflowTemplateVersion.template_id == tpl.id)
            ).all()
            assert len(versions) == 1

        artist = session.exec(
            select(StudioAgent).where(StudioAgent.slug == SPRITE_ARTIST_SLUG)
        ).first()
        assert artist is not None, "Expected StudioAgent 'sprite-artist' to be seeded"
        assert artist.built_in is True
        assert artist.timeout == 3600
        assert artist.default_model == ""
        assert artist.role_body.strip()
        assert "You are the Sprite Artist." in artist.role_body
        artist_versions = session.exec(
            select(StudioAgentVersion).where(StudioAgentVersion.agent_id == artist.id)
        ).all()
        assert len(artist_versions) == 1

        # Break-pass: second seed_database call on a fresh DB must be idempotent.
        seed_database(session)
        for slug in (SPRITE_BATCH_SLUG, EDITOR_TDD_SLUG):
            tpl = session.exec(select(WorkflowTemplate).where(WorkflowTemplate.slug == slug)).one()
            versions = session.exec(
                select(WorkflowTemplateVersion).where(WorkflowTemplateVersion.template_id == tpl.id)
            ).all()
            assert tpl.version == 1
            assert len(versions) == 1


# ---------------------------------------------------------------------------
# AC2: Live Studio-made rows and version pins stay untouched
# ---------------------------------------------------------------------------


def _seed_studio_live_rows(
    session: Session,
    custom_tools: str,
    custom_checks: str,
) -> tuple[WorkflowTemplate, WorkflowTemplate, StudioAgent, WorkflowInstance]:
    ws = Workspace(
        slug="loregarden",
        name="loregarden",
        repo_path=".",
        ticket_prefix="lg",
    )
    session.add(ws)
    session.commit()
    session.refresh(ws)

    sprite_tpl = WorkflowTemplate(
        slug=SPRITE_BATCH_SLUG,
        name="Sprite Batch (Studio Live)",
        description="Operator-edited in Studio",
        stages_json=json.dumps([{"key": "custom-stage", "name": "Custom", "order": 0}]),
        transitions_json="[]",
        gate_commands_json="[]",
        source_path="studio:sprite-batch",
        built_in=False,
        version=4,
    )
    editor_tpl = WorkflowTemplate(
        slug=EDITOR_TDD_SLUG,
        name="Blobert Editor TDD (Studio Live)",
        description="Operator-edited in Studio",
        stages_json=json.dumps([{"key": "custom-editor", "name": "Custom", "order": 0}]),
        transitions_json="[]",
        gate_commands_json="[]",
        source_path="studio:blobert-editor-tdd",
        built_in=False,
        version=1,
    )
    artist = StudioAgent(
        slug=SPRITE_ARTIST_SLUG,
        name="Sprite Artist (Studio Live)",
        description="Operator-tuned agent",
        role_body="Custom Studio sprite artist prompt.",
        default_model="",
        timeout=3600,
        mcp_enabled=True,
        mcp_tools_json=custom_tools,
        handoff_checks_json=custom_checks,
        version=1,
        built_in=False,
    )
    session.add_all([sprite_tpl, editor_tpl, artist])
    session.commit()
    for row in (sprite_tpl, editor_tpl, artist):
        session.refresh(row)

    for v in range(1, 5):
        session.add(
            WorkflowTemplateVersion(
                template_id=sprite_tpl.id,
                version=v,
                snapshot_json=json.dumps({"version": v}),
                created_by="studio-ui",
            )
        )
    session.add(
        WorkflowTemplateVersion(
            template_id=editor_tpl.id,
            version=1,
            snapshot_json=json.dumps({"version": 1}),
            created_by="studio-ui",
        )
    )
    session.add(
        StudioAgentVersion(
            agent_id=artist.id,
            version=1,
            snapshot_json=json.dumps({"version": 1}),
            created_by="studio-ui",
        )
    )

    pinned_ticket = Ticket(
        external_id="lg-pinned-v4-test",
        workspace_id=ws.id,
        title="Pinned to studio-sprite-batch v4",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key="custom-stage",
        workflow_stage_status=StageStatus.PENDING,
    )
    session.add(pinned_ticket)
    session.commit()
    session.refresh(pinned_ticket)

    pinned_instance = WorkflowInstance(
        ticket_id=pinned_ticket.id,
        template_id=sprite_tpl.id,
        template_version=4,
        current_stage_key="custom-stage",
        stages_json=json.dumps([{"key": "custom-stage", "status": StageStatus.PENDING.value}]),
    )
    session.add(pinned_instance)
    session.commit()
    for row in (sprite_tpl, editor_tpl, artist):
        session.refresh(row)
    return sprite_tpl, editor_tpl, artist, pinned_instance


def test_seed_database_preserves_existing_studio_rows_and_version_pins(isolated_db):
    custom_tools = json.dumps([f"loregarden_tool_{i}" for i in range(12)])
    custom_checks = json.dumps(
        [
            {"name": "sprite_sheet_present", "required": True},
            {"name": "palette_verified", "required": True},
        ]
    )

    with Session(isolated_db) as session:
        sprite_tpl, editor_tpl, artist, pinned_instance = _seed_studio_live_rows(
            session, custom_tools, custom_checks
        )
        before_sprite = sprite_tpl.model_dump()
        before_editor = editor_tpl.model_dump()
        before_artist = artist.model_dump()

        # Run seed_database twice to verify both seeders and reconcile_builtin_mcp_tools
        # leave non-built-in Studio rows completely untouched.
        seed_database(session)
        seed_database(session)

        for row in (sprite_tpl, editor_tpl, artist, pinned_instance):
            session.refresh(row)

        assert sprite_tpl.model_dump() == before_sprite
        assert editor_tpl.model_dump() == before_editor
        assert artist.model_dump() == before_artist
        assert json.loads(artist.mcp_tools_json) == json.loads(custom_tools)
        assert json.loads(artist.handoff_checks_json) == json.loads(custom_checks)
        assert pinned_instance.template_version == 4

        sprite_versions = session.exec(
            select(WorkflowTemplateVersion).where(
                WorkflowTemplateVersion.template_id == sprite_tpl.id
            )
        ).all()
        editor_versions = session.exec(
            select(WorkflowTemplateVersion).where(
                WorkflowTemplateVersion.template_id == editor_tpl.id
            )
        ).all()
        artist_versions = session.exec(
            select(StudioAgentVersion).where(StudioAgentVersion.agent_id == artist.id)
        ).all()
        assert len(sprite_versions) == 4
        assert len(editor_versions) == 1
        assert len(artist_versions) == 1

        # Break-pass: every assertion above is "unchanged", which a seed_database that
        # did nothing at all would satisfy just as well. Prove both seeders really ran
        # in this session and skipped these slugs because they already existed.
        assert (
            session.exec(select(WorkflowTemplate).where(WorkflowTemplate.slug == "spike")).first()
            is not None
        ), "seed_database seeded no built-in template: the skip above proves nothing"
        seeded_builtin_agents = [
            row.slug for row in session.exec(select(StudioAgent)).all() if row.built_in
        ]
        assert seeded_builtin_agents, (
            "seed_builtin_agents created no built-in agent: the sprite-artist skip "
            "above proves nothing"
        )
        assert SPRITE_ARTIST_SLUG not in seeded_builtin_agents


# ---------------------------------------------------------------------------
# AC3: Every reference resolves and Studio publish validators pass
# ---------------------------------------------------------------------------


def test_seeded_sprite_workflows_resolve_and_pass_publish_validators(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        for slug in (SPRITE_BATCH_SLUG, EDITOR_TDD_SLUG):
            tpl = session.exec(
                select(WorkflowTemplate).where(WorkflowTemplate.slug == slug)
            ).first()
            assert tpl is not None, f"Missing seeded template '{slug}'"
            stages_raw = json.loads(tpl.stages_json)
            transitions = json.loads(tpl.transitions_json)
            _validate_template_graph(session, stages_raw, transitions)


def test_publish_validator_scan_catches_planted_unknown_agent_and_dangling_transition(
    isolated_db,
):
    """Break-pass: prove the validator scan actually fails on a planted defect."""
    with Session(isolated_db) as session:
        seed_database(session)
        tpl = session.exec(
            select(WorkflowTemplate).where(WorkflowTemplate.slug == SPRITE_BATCH_SLUG)
        ).first()
        assert tpl is not None, f"Missing seeded template '{SPRITE_BATCH_SLUG}'"
        stages_raw = json.loads(tpl.stages_json)
        transitions = json.loads(tpl.transitions_json)

        bad_stages = [dict(s) for s in stages_raw]
        bad_stages[0]["agent_id"] = "nonexistent-planted-agent"
        with pytest.raises(ValueError, match="nonexistent-planted-agent"):
            _validate_template_graph(session, bad_stages, transitions)

        bad_transitions = list(transitions) + [
            {"from": "approval", "to": "dangling-planted-stage", "when": "pass"}
        ]
        with pytest.raises(ValueError, match="dangling-planted-stage"):
            _validate_template_graph(session, stages_raw, bad_transitions)


def test_reference_scan_covers_routes_parallel_agents_skills_and_transition_sources(
    isolated_db,
):
    """Break-pass: the planted-defect test above plants only a stage-level agent_id and a
    dangling transition *target*. Four of the reference kinds AC3 names go unexercised, so
    a scan that had stopped reading classify_routes, parallel_agents, skill_names or a
    transition's `from` would report both templates clean and every AC3 test would pass.
    """
    with Session(isolated_db) as session:
        seed_database(session)
        tpl = session.exec(
            select(WorkflowTemplate).where(WorkflowTemplate.slug == EDITOR_TDD_SLUG)
        ).first()
        assert tpl is not None, f"Missing seeded template '{EDITOR_TDD_SLUG}'"
        stages_raw = json.loads(tpl.stages_json)
        transitions = json.loads(tpl.transitions_json)
        index = {stage["key"]: position for position, stage in enumerate(stages_raw)}

        # The corpus really carries each reference kind: a scan over stages that had none
        # of them would be vacuously clean.
        assert stages_raw[index["implement"]].get("classify_routes")
        assert stages_raw[index["review"]].get("parallel_agents")
        assert any(stage.get("skill_name") for stage in stages_raw)
        assert transitions

        planted = [
            ("classify_routes", "planted-route-agent"),
            ("parallel_agents", "planted-parallel-agent"),
            ("skill_name", "planted-unknown-skill"),
        ]
        for field, value in planted:
            bad_stages = copy.deepcopy(stages_raw)
            if field == "classify_routes":
                bad_stages[index["implement"]]["classify_routes"][0]["agent_id"] = value
            elif field == "parallel_agents":
                bad_stages[index["review"]]["parallel_agents"][0]["agent_id"] = value
            else:
                bad_stages[index["plan"]]["skill_name"] = value
            with pytest.raises(ValueError, match=value):
                _validate_template_graph(session, bad_stages, transitions)

        bad_transitions = list(transitions) + [
            {"from": "planted-missing-source", "to": "done", "when": "pass"}
        ]
        with pytest.raises(ValueError, match="planted-missing-source"):
            _validate_template_graph(session, stages_raw, bad_transitions)


# ---------------------------------------------------------------------------
# AC4, AC5, AC6: Agentless approval stage dry-run (enter_human_gate + resolve)
# ---------------------------------------------------------------------------


def test_approval_stage_enter_human_gate_raises_signoff_without_agent_run(isolated_db):
    with Session(isolated_db) as session:
        ticket, instance, stages, approvals = _setup_sprite_batch_at_approval(session)

        assert len(approvals) == 1
        approval = approvals[0]
        assert approval.status == ApprovalStatus.PENDING
        assert approval.kind == ApprovalKind.WORKFLOW_GATE
        assert approval.stage_key == "approval"
        assert ticket.workflow_stage_key == "approval"
        assert ticket.workflow_stage_status == StageStatus.AWAITING
        assert parse_stage_map(instance, stages)["approval"] == StageStatus.AWAITING

        runs = session.exec(select(AgentRun).where(AgentRun.ticket_id == ticket.id)).all()
        assert runs == []

        # Break-pass: re-entering enter_human_gate while already AWAITING must not
        # create a duplicate workflow_gate approval.
        OrchestrationService(session).enter_human_gate(ticket, stage_key="approval")
        approvals_after = session.exec(
            select(Approval).where(
                Approval.ticket_id == ticket.id,
                Approval.kind == ApprovalKind.WORKFLOW_GATE,
                Approval.stage_key == "approval",
            )
        ).all()
        assert len(approvals_after) == 1


def test_approving_sprite_batch_approval_gate_advances_to_export(isolated_db):
    with Session(isolated_db) as session:
        ticket, instance, stages, approvals = _setup_sprite_batch_at_approval(session)
        assert len(approvals) == 1

        with patch("loregarden.services.runs.run_service.schedule_orchestration") as resume:
            ApprovalService(session).resolve(approvals[0].id, approved=True)
        resume.assert_called_once()

        session.refresh(ticket)
        session.refresh(instance)
        session.refresh(approvals[0])
        assert approvals[0].status == ApprovalStatus.APPROVED
        assert parse_stage_map(instance, stages)["approval"] == StageStatus.DONE

        # The resumed orchestration takes the stage's pass route from here.
        OrchestrationService(session).advance_stage(ticket)
        session.refresh(ticket)
        session.refresh(instance)
        assert ticket.workflow_stage_key == "export"
        assert parse_stage_map(instance, stages)["export"] == StageStatus.PENDING


def test_rejecting_sprite_batch_approval_gate_reroutes_to_generate(isolated_db):
    with Session(isolated_db) as session:
        ticket, instance, stages, approvals = _setup_sprite_batch_at_approval(session)
        assert len(approvals) == 1

        with patch("loregarden.services.runs.run_service.schedule_orchestration"):
            ApprovalService(session).resolve(
                approvals[0].id,
                approved=False,
                response_text="Sprite silhouette needs rework",
            )

        session.refresh(ticket)
        session.refresh(instance)
        session.refresh(approvals[0])
        stage_map = parse_stage_map(instance, stages)

        assert approvals[0].status == ApprovalStatus.REJECTED
        assert ticket.workflow_stage_key == "generate"
        assert stage_map["generate"] == StageStatus.PENDING
        assert "sprite silhouette needs rework" in ticket.blocking_issues.lower()


# ---------------------------------------------------------------------------
# AC7: Shipped templates match the live census in spec artifact b9335a24
# ---------------------------------------------------------------------------


def test_shipped_templates_match_live_census(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)

        sprite_tpl = session.exec(
            select(WorkflowTemplate).where(WorkflowTemplate.slug == SPRITE_BATCH_SLUG)
        ).first()
        assert sprite_tpl is not None
        sprite_stages = json.loads(sprite_tpl.stages_json)
        sprite_transitions = json.loads(sprite_tpl.transitions_json)

        assert [(s["key"], s.get("agent_id", "")) for s in sprite_stages] == (
            EXPECTED_SPRITE_BATCH_STAGES
        )
        assert [
            (t["from"], t["to"], t.get("when", "")) for t in sprite_transitions
        ] == EXPECTED_SPRITE_BATCH_TRANSITIONS

        by_key = {s["key"]: s for s in sprite_stages}
        approval_stage = by_key["approval"]
        assert approval_stage.get("agent_id", "") == ""
        assert approval_stage.get("exit_actions_enabled") is True
        exit_actions = approval_stage.get("exit_actions") or []
        assert len(exit_actions) == 1
        assert exit_actions[0]["requirement"]["kind"] == "operator_judgment"

        visual_stage = by_key["visual-review"]
        assert visual_stage.get("review_surface") == "rendered_asset"

        editor_tpl = session.exec(
            select(WorkflowTemplate).where(WorkflowTemplate.slug == EDITOR_TDD_SLUG)
        ).first()
        assert editor_tpl is not None
        editor_stages = json.loads(editor_tpl.stages_json)
        editor_transitions = json.loads(editor_tpl.transitions_json)

        assert [(s["key"], s.get("agent_id", "")) for s in editor_stages] == (
            EXPECTED_EDITOR_TDD_STAGES
        )
        assert [
            (t["from"], t["to"], t.get("when", "")) for t in editor_transitions
        ] == EXPECTED_EDITOR_TDD_TRANSITIONS

        editor_by_key = {s["key"]: s for s in editor_stages}
        assert editor_by_key["plan"].get("skill_name") == "plan"
        assert editor_by_key["test-design"].get("skill_name") == "test-break-pass"

        impl_routes = editor_by_key["implement"].get("classify_routes") or []
        route_agents = {r.get("agent_id") for r in impl_routes}
        assert {"implementation_frontend", "implementation_backend"} <= route_agents

        review_parallel = editor_by_key["review"].get("parallel_agents") or []
        parallel_agents = {p.get("agent_id") for p in review_parallel}
        assert {
            "architecture_reviewer",
            "static_qa",
            "security_reviewer",
            "visual_qa",
        } <= parallel_agents


# ---------------------------------------------------------------------------
# AC8: sprite-artist registry entry and role file contract
# ---------------------------------------------------------------------------


def test_sprite_artist_registry_entry_and_role_file_contract():
    assert SPRITE_ARTIST_SLUG in AGENTS, "Expected 'sprite-artist' in agents/registry.py AGENTS"
    cfg = AGENTS[SPRITE_ARTIST_SLUG]
    assert cfg.get("role_file") == "agents/misc_agents/sprite_artist_v1.md"
    assert cfg.get("timeout") == 3600
    assert "cli" not in cfg
    assert not cfg.get("model")

    text, description = load_role_body(cfg["role_file"])
    assert text.strip(), f"Missing or empty role file: {cfg['role_file']}"
    assert description
    assert "You are the Sprite Artist." in text
    assert "memory_protocol_v1.md" in text
    assert "blocked_kind" in text
    h1_lines = [line for line in text.splitlines() if line.startswith("# ")]
    assert len(h1_lines) <= 1, f"Expected at most one '# ' heading, got {len(h1_lines)}"
