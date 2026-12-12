import json
import re
from pathlib import Path
from unittest import mock

from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.agents.stage_context import build_orchestration_context, gate_prep_target
from loregarden.models.domain import (
    AgentRun,
    ClassifyRoute,
    MemoryBriefingAssembly,
    Ticket,
    WorkflowStageDef,
    Workspace,
)
from loregarden.services.review_kit import REVIEW_KEY, ingest_review_kit
from loregarden.services.seed import seed_database
from loregarden.services.workspace_paths import resolve_agent_context_dir
from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool


def test_build_orchestration_context_names_the_real_stage_key():
    ticket = Ticket(
        external_id="03-wire-cli-agent-runner",
        title="Wire CLI agent runner",
        workspace_id="ws",
        workflow_stage_key="testing",
    )
    run = AgentRun(
        run_code="run_test",
        ticket_id="ticket",
        workspace_id="ws",
        agent_id="static_qa",
        skill_name="",
        stage_key="testing",
    )
    stage = WorkflowStageDef(
        key="testing",
        name="Testing",
        agent_id="static_qa",
        skill_name="",
        order=7,
    )
    text = build_orchestration_context(ticket=ticket, run=run, stage_def=stage)
    assert "authoritative for this run" in text
    assert "`testing`" in text
    # The "Legacy workflow alias" line used to render STATIC_QA here. It mapped
    # real stage keys onto a vocabulary that existed in no template and, after
    # lg-workflow-integrity-101 deleted the STRICT stage enum it pointed at, in
    # no document either — every prompt carried an alias for a naming scheme
    # with no definition. What the context owes an agent is the key the control
    # plane will actually accept (lg-workflow-integrity-102).
    assert "Legacy workflow alias" not in text
    assert "STATIC_QA" not in text


def test_build_orchestration_context_does_not_imply_ticket_markdown():
    """The context must not send agents hunting for a ticket file.

    It used to say "even if the project_board ticket markdown WORKFLOW STATE section
    shows a different legacy Stage", which presupposed a ticket file that no longer
    exists for any modern ticket. Agents grepped for it, found the legacy
    project_board/ tree, and burned turns reconciling the contradiction.
    """
    ticket = Ticket(
        external_id="82-show-child-tickets",
        title="Show child tickets",
        workspace_id="ws",
        workflow_stage_key="implement",
    )
    run = AgentRun(
        run_code="run_test",
        ticket_id="ticket",
        workspace_id="ws",
        agent_id="backend_implementer",
        stage_key="implement",
    )
    stage = WorkflowStageDef(key="implement", name="Implement", order=7)
    text = build_orchestration_context(ticket=ticket, run=run, stage_def=stage)

    assert "ticket markdown" not in text.lower()
    assert "update the ticket file" not in text.lower()
    assert "no markdown file" in text.lower()


def test_cli_prompt_includes_orchestration_context():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    with Session(engine) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        assert ticket
        run = AgentRun(
            run_code="run_prompt",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="static_qa",
            skill_name="",
            stage_key="testing",
        )
        executor = CliAgentExecutor(session)
        agent = {"role_file": "agents/9_static_qa/static_qa_v1.md"}
        workspace = session.get(Workspace, ticket.workspace_id)
        stage_def = executor._resolve_stage_def(ticket, run)
        prompt = executor._build_prompt(
            ticket,
            run,
            agent,
            resolve_agent_context_dir(workspace),
            workspace,
            stage_def,
            assembly_source=MemoryBriefingAssembly.DISPATCH,
        )
        assert "Loregarden run context (authoritative for this run)" in prompt
        assert "Legacy workflow alias" not in prompt


def test_prompt_block_order_is_declarative(tmp_path):
    """The prompt is assembled from ordered blocks (S2), each dropping out when
    empty, so a new section is one entry rather than another conditional threaded
    through the assembly."""
    # The helpers moved to agents.prompt_blocks so the chat rails render a role
    # body the same way a stage does; the block contract is unchanged.
    from loregarden.agents.prompt_blocks import raw_block, titled_block

    assert titled_block("## T", "") == []
    assert titled_block("## T", "body") == ["", "## T", "body"]
    # The cap applies to the body, never to the title.
    assert titled_block("## T", "abcdef", cap=3) == ["", "## T", "abc"]
    assert raw_block("") == []
    assert raw_block("body") == ["", "body"]


def test_inherited_context_section_reaches_the_stage_prompt(tmp_path, monkeypatch):
    """#5: an earlier stage's checkpoint shows up without the agent searching."""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    from loregarden.services.memory_service import AgentMemoryService
    from loregarden.services.memory_store import ObsidianMemoryStore

    memory = AgentMemoryService(obsidian=ObsidianMemoryStore(tmp_path), graph_sqlite_base=None)

    with Session(engine) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        workspace = session.get(Workspace, ticket.workspace_id)
        memory.append_checkpoint(
            ticket_id=ticket.external_id,
            workspace_slug=workspace.slug,
            run_id="run_earlier",
            entry="Assumed the runner streams stdout line-by-line.",
        )
        monkeypatch.setattr(
            "loregarden.agents.inherited_wisdom.AgentMemoryService.from_settings",
            classmethod(lambda cls: memory),
        )

        run = AgentRun(
            run_code="run_wisdom",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="static_qa",
            skill_name="",
            stage_key="testing",
        )
        executor = CliAgentExecutor(session)
        prompt = executor._build_prompt(
            ticket,
            run,
            {"role_file": "agents/9_static_qa/static_qa_v1.md"},
            resolve_agent_context_dir(workspace),
            workspace,
            executor._resolve_stage_def(ticket, run),
            assembly_source=MemoryBriefingAssembly.DISPATCH,
        )

    assert "## Inherited context (already decided — do not re-derive)" in prompt
    assert "streams stdout line-by-line" in prompt
    # Sits with the ticket's own context, ahead of the reference modules.
    assert prompt.index("Inherited context") < prompt.index("## Loregarden control-plane module")
    assert prompt.index("## Acceptance Criteria") < prompt.index("Inherited context")


def test_gate_prep_targets_the_last_authoring_stage_before_a_human_gate():
    """Only the implementer is briefed — not planning, spec, or the reviews in between."""
    stages = [
        WorkflowStageDef(key="plan", name="Planning", agent_id="planner", order=1),
        WorkflowStageDef(
            key="implement",
            name="Implementation",
            agent_id="core_simulation",
            stage_type="classify",
            order=6,
        ),
        WorkflowStageDef(key="script_review", name="Script Review", stage_type="parallel", order=7),
        WorkflowStageDef(key="ac_gate", name="AC Gate", agent_id="ac", stage_type="gate", order=8),
        WorkflowStageDef(
            key="playtest", name="Playtest", order=9, checklist=["{{playtest_scenes}}"]
        ),
        WorkflowStageDef(key="done", name="Done", order=10, terminal=True),
    ]

    assert gate_prep_target(stages, "implement").key == "playtest"
    assert gate_prep_target(stages, "plan") is None
    assert gate_prep_target(stages, "script_review") is None
    assert gate_prep_target(stages, "playtest") is None
    assert gate_prep_target(stages, "done") is None


def test_gate_prep_brief_tells_the_implementer_to_build_what_the_gate_runs():
    stages = [
        WorkflowStageDef(
            key="implement", name="Implementation", agent_id="core_simulation", order=1
        ),
        WorkflowStageDef(
            key="playtest", name="Playtest", order=2, checklist=["{{playtest_scenes}}"]
        ),
    ]
    ticket = Ticket(
        external_id="gate-prep",
        workspace_id="ws",
        title="Dash",
        workflow_stage_key="implement",
    )
    run = AgentRun(
        ticket_id="t", workspace_id="ws", agent_id="core_simulation", stage_key="implement"
    )

    text = build_orchestration_context(ticket=ticket, run=run, stage_def=stages[0], stages=stages)

    assert "last stage before the `playtest` human gate" in text
    assert "sign-off, not a build step" in text


def test_gate_prep_brief_example_kit_is_one_the_server_accepts(tmp_path: Path):
    """The kit the implementer is shown must survive `loregarden_attach_evidence`.

    An example that drifts from the schema teaches every agent to send a kit
    that is refused whole, so the review page stays empty — the state this
    brief exists to end.
    """
    stages = [
        WorkflowStageDef(key="implement", name="Implementation", agent_id="dev", order=1),
        WorkflowStageDef(
            key="playtest", name="Playtest", order=2, checklist=["{{playtest_scenes}}"]
        ),
    ]
    ticket = Ticket(external_id="kit", workspace_id="ws", title="t", workflow_stage_key="implement")
    run = AgentRun(ticket_id="t", workspace_id="ws", agent_id="dev", stage_key="implement")
    text = build_orchestration_context(ticket=ticket, run=run, stage_def=stages[0], stages=stages)

    assert "`loregarden_attach_evidence`" in text
    block = re.search(r"```json\n(.*?)\n```", text, re.DOTALL)
    assert block is not None, "the brief carries no example kit"
    example = json.loads(block.group(1))
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 16)
    for item in example[REVIEW_KEY]["screenshots"]:
        item["path"] = str(shot)

    with mock.patch(
        "loregarden.services.review_kit.captures_root", return_value=tmp_path / "captures"
    ):
        stored = ingest_review_kit("0123abcd-ticket", example)

    kit = stored[REVIEW_KEY]
    assert [len(kit[part]) for part in ("screenshots", "links", "requests")] == [1, 1, 1]


def test_gate_prep_brief_absent_without_a_downstream_human_gate():
    stages = [
        WorkflowStageDef(key="implement", name="Implementation", agent_id="dev", order=1),
        WorkflowStageDef(key="done", name="Done", order=2, terminal=True),
    ]
    ticket = Ticket(
        external_id="no-gate", workspace_id="ws", title="t", workflow_stage_key="implement"
    )
    run = AgentRun(ticket_id="t", workspace_id="ws", agent_id="dev", stage_key="implement")

    text = build_orchestration_context(ticket=ticket, run=run, stage_def=stages[0], stages=stages)

    assert "human gate" not in text


def test_stage_brief_reaches_the_stage_it_was_written_for():
    stage = WorkflowStageDef(
        key="script_review",
        name="Script Review",
        agent_id="static_qa",
        stage_brief="Hunt regressions in the adjacent systems this change touches.",
    )
    ticket = Ticket(
        external_id="brief", workspace_id="ws", title="t", workflow_stage_key="script_review"
    )
    run = AgentRun(
        ticket_id="t", workspace_id="ws", agent_id="static_qa", stage_key="script_review"
    )

    text = build_orchestration_context(ticket=ticket, run=run, stage_def=stage, stages=[stage])

    assert "What this workflow wants from this stage" in text
    assert "Hunt regressions in the adjacent systems this change touches." in text


def test_no_brief_section_when_the_template_wrote_none():
    stage = WorkflowStageDef(key="implement", name="Implementation", agent_id="dev")
    ticket = Ticket(
        external_id="no-brief", workspace_id="ws", title="t", workflow_stage_key="implement"
    )
    run = AgentRun(ticket_id="t", workspace_id="ws", agent_id="dev", stage_key="implement")

    text = build_orchestration_context(ticket=ticket, run=run, stage_def=stage, stages=[stage])

    assert "What this workflow wants from this stage" not in text


def _pruning_stages() -> list[WorkflowStageDef]:
    return [
        WorkflowStageDef(key="implement", name="Implement", agent_id="dev", order=1),
        WorkflowStageDef(key="review", name="Review", agent_id="reviewer", order=2),
        WorkflowStageDef(key="playtest", name="Playtest", agent_id="qa", order=3, optional=True),
        WorkflowStageDef(key="done", name="Done", order=4, terminal=True, optional=True),
    ]


def _run_and_ticket(stage_key: str) -> tuple[Ticket, AgentRun]:
    ticket = Ticket(
        external_id="200-prune-context",
        title="Prune context",
        workspace_id="ws",
        workflow_stage_key=stage_key,
    )
    run = AgentRun(
        run_code="run_prune",
        ticket_id="ticket",
        workspace_id="ws",
        agent_id="dev",
        skill_name="",
        stage_key=stage_key,
    )
    return ticket, run


def test_context_offers_the_downstream_stages_an_agent_may_prune():
    """An affordance nothing names is one no agent uses.

    `loregarden_skip_stage` refuses every required stage, so without the key
    list a caller can only guess — and most guesses are refused.
    """
    stages = _pruning_stages()
    ticket, run = _run_and_ticket("implement")

    text = build_orchestration_context(ticket=ticket, run=run, stage_def=stages[0], stages=stages)

    assert "won't-do" in text
    assert "`playtest` (Playtest)" in text
    # Required stages, and the terminal stage, are not on offer.
    assert "`review`" not in text.split("### Stages you may declare won't-do")[1]
    assert "`done`" not in text.split("### Stages you may declare won't-do")[1]


def test_context_omits_the_pruning_section_when_nothing_downstream_is_prunable():
    stages = _pruning_stages()
    ticket, run = _run_and_ticket("playtest")

    text = build_orchestration_context(ticket=ticket, run=run, stage_def=stages[2], stages=stages)

    assert "Stages you may declare won't-do" not in text


def test_context_lists_the_specialists_a_reject_may_name():
    """`reroute_to_agent` is a guess without the roster, and a guessed name is
    discarded — so the stages that choose between agents are listed, and the
    ones with a fixed agent are not."""
    stages = [
        WorkflowStageDef(key="test-break", name="Break", agent_id="test_breaker", order=1),
        WorkflowStageDef(
            key="implement",
            name="Implement",
            stage_type="classify",
            order=2,
            classify_routes=[
                ClassifyRoute(agent_id="frontend_implementer", specialties=["frontend"]),
                ClassifyRoute(agent_id="backend_implementer", specialties=["backend"]),
            ],
        ),
        WorkflowStageDef(key="review", name="Review", agent_id="reviewer", order=3),
    ]
    ticket, run = _run_and_ticket("implement")

    text = build_orchestration_context(ticket=ticket, run=run, stage_def=stages[1], stages=stages)

    section = text.split("### Valid `reroute_to_agent` values for this workflow")[1]
    assert "- `implement`: `backend_implementer`, `frontend_implementer`" in section
    assert "test_breaker" not in section
    assert "reviewer" not in section
