"""A handoff for every boundary a workflow runs, and the counters it declares.

lg-tickets-reach-2974. blob-sprite-studio-187 and -188 both blocked at `plan`
on the handoff:

- 187: the template runs `plan → ui-design → spec`, blobert's frozen gate knows
  only `planner → spec`, and the planner's prompt said "use the frozen catalog
  for your pair" without naming one. It wrote the catalog's pair, not the
  template's. Nothing told it `planner → ui-design-decision` was its own, and
  the writer's check for "a pair the template runs" read one `agent_id` per
  stage, so a classify stage's other routes and a verify stage's default
  verifier had no handoff the writer would store at all.
- 188: `declared 0/3, computed 3/3`. The writer put the strict proven count in
  the field the gate recounts; #1127 split them a day after these runs. The
  3/3 test below keeps it split.

The enumeration derives each template's boundaries from the raw stage fields
itself, not from `handoff_pairs`, so a rule that drops a candidate agent fails
here rather than agreeing with itself.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

from loregarden.agents.stage_context import build_orchestration_context
from loregarden.core.workflow_loader import get_template_stages
from loregarden.models.domain import (
    AgentRun,
    ClassifyRoute,
    ParallelAgentSpec,
    Ticket,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services.handoff_pairs import template_runs_pair
from loregarden.services.handoff_store import latest_handoff_doc
from loregarden.services.handoff_writer import write_handoff
from loregarden.services.workflow_state import initial_stages_json
from sqlmodel import Session, select
from tests.worktree_helpers import make_repo

# blobert's gate at the time of the block, reduced to the two audits that
# refused these tickets: the frozen pair table (an unknown pair returns before
# the checklist is read) and `_audit_handoff_required_counters`.
_BLOBERT_SHAPED_GATE = textwrap.dedent(
    """
    import pathlib, yaml

    VALID_PAIRS = {
        ("planner", "spec"), ("spec", "test_designer"), ("test_designer", "test_breaker"),
        ("test_breaker", "implementation"), ("implementation", "static_qa"),
        ("static_qa", "learning"), ("learning", "ac_gatekeeper"),
    }

    def run(inputs):
        pair = (inputs["from_agent"], inputs["to_agent"])
        if pair not in VALID_PAIRS:
            return {"status": "FAIL", "message": "unknown pair",
                    "violations": [{"rule": "handoff_pair_unknown",
                                    "message": f"Pair {pair} is not in the frozen pair table"}]}
        p = pathlib.Path(inputs["checkpoints_dir"]) / inputs["ticket_id"] / "handoff-latest.yaml"
        handoff = yaml.safe_load(p.read_text())["handoff"]
        required = [c for c in handoff["checklist"] if c.get("required", True)]
        met = sum(1 for c in required
                  if c.get("status") == "complete" and str(c.get("evidence", "")).strip())
        declared = (handoff.get("required_items_met"), handoff.get("total_required_items"))
        if declared != (met, len(required)):
            return {"status": "FAIL", "message": "counters",
                    "violations": [{"rule": "handoff_counter_mismatch",
                                    "message": f"declared {declared[0]}/{declared[1]}, "
                                               f"computed {met}/{len(required)}"}]}
        return {"status": "PASS", "message": "ok"}
    """
)

_CHECKLIST = [
    {"item_key": "handed_off", "item": "Handed off", "status": "complete", "evidence": "y"}
]

# blob-sprite-studio-188's planner checklist, verbatim in shape: three required
# items, all complete, all with attestation evidence (run_5ac182).
_BLOB_188_CHECKLIST = [
    {
        "item_key": "planner_ticket_decomposed",
        "item": "Ticket decomposed into execution plan tasks",
        "status": "complete",
        "evidence_type": "attestation",
        "evidence": "Plan artifact decomposes eight sequential, single-run tasks.",
    },
    {
        "item_key": "planner_dependencies_clear",
        "item": "Dependencies clear (acyclic or documented WARN)",
        "status": "complete",
        "evidence_type": "attestation",
        "evidence": "Dependencies are linear; prerequisite tickets are done.",
    },
    {
        "item_key": "planner_timeline_estimated",
        "item": "Timeline estimated",
        "status": "complete",
        "evidence_type": "attestation",
        "evidence": "Plan artifact Estimated Effort: medium-large.",
    },
]


def _repo(tmp_path: Path) -> Path:
    repo = make_repo(tmp_path, name="repo")
    gates = repo / "ci" / "scripts" / "gates"
    gates.mkdir(parents=True)
    (gates / "__init__.py").write_text("", encoding="utf-8")
    (gates / "handoff_validation_check.py").write_text(_BLOBERT_SHAPED_GATE, encoding="utf-8")
    return repo


def _workspace(session: Session, repo: Path) -> Workspace:
    ws = Workspace(slug="wsx", name="WSX", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _ticket_pinned_to(
    session: Session, ws: Workspace, template: WorkflowTemplate, stages: list[WorkflowStageDef]
) -> Ticket:
    ticket = Ticket(external_id=f"pairs-{template.slug}", workspace_id=ws.id, title=template.slug)
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            template_version=template.version,
            current_stage_key=stages[0].key,
            stages_json=initial_stages_json(stages),
        )
    )
    session.commit()
    return ticket


def _dispatchable(stage: WorkflowStageDef) -> list[str]:
    """Every agent the stage can run, read straight off the template's fields."""
    agents = [stage.agent_id] if stage.agent_id else []
    agents += [route.agent_id for route in stage.classify_routes if route.agent_id]
    agents += [member.agent_id for member in stage.parallel_agents if member.agent_id]
    if not agents and stage.stage_type == "verify":
        agents = ["verifier"]
    return list(dict.fromkeys(agents))


def _finishing_boundaries(stages: list[WorkflowStageDef]):
    """(from stage, next agent stage) for every stage whose agent writes a handoff."""
    chain = [s for s in sorted(stages, key=lambda s: s.order) if _dispatchable(s)]
    for here, nxt in zip(chain, chain[1:], strict=False):
        if here.stage_type != "parallel":
            yield here, nxt


def test_every_seeded_transition_has_a_handoff_the_writer_stores(db_session, tmp_path):
    """AC2. Every template the database ships with, every boundary a finishing
    agent crosses, every agent that can finish that stage: a handoff to the next
    stage is stored, whatever the gate's frozen pair table knows."""
    templates = db_session.exec(select(WorkflowTemplate)).all()
    assert templates, "the seed must ship templates, or this test checks nothing"
    ws = _workspace(db_session, _repo(tmp_path))

    refused: list[str] = []
    checked = 0
    for template in templates:
        stages = get_template_stages(template)
        boundaries = list(_finishing_boundaries(stages))
        if not boundaries:
            continue
        ticket = _ticket_pinned_to(db_session, ws, template, stages)
        for here, nxt in boundaries:
            to_agent = _dispatchable(nxt)[0]
            for from_agent in _dispatchable(here):
                checked += 1
                result = write_handoff(
                    db_session,
                    ticket_id=ticket.external_id,
                    workspace_slug="wsx",
                    from_agent=from_agent,
                    to_agent=to_agent,
                    checklist=_CHECKLIST,
                )
                if result["status"] != "PASS" or not result["artifact_id"]:
                    refused.append(
                        f"{template.slug}: {here.key}({from_agent}) → {nxt.key}({to_agent}): "
                        f"{result['status']} {result.get('violations')}"
                    )
    assert checked > len(templates), "too few boundaries enumerated to mean anything"
    assert refused == []


def _blob_187_stages() -> list[WorkflowStageDef]:
    """studio-blobert-editor-tdd as blob-sprite-studio-187/188 pin it."""
    return [
        WorkflowStageDef(key="plan", name="Plan", order=1, agent_id="planner"),
        WorkflowStageDef(key="ui-design", name="UI", order=2, agent_id="ui-design-decision"),
        WorkflowStageDef(key="spec", name="Spec", order=3, agent_id="spec"),
        WorkflowStageDef(key="test-design", name="Tests", order=4, agent_id="test_designer"),
        WorkflowStageDef(
            key="implement",
            name="Implement",
            order=5,
            stage_type="classify",
            agent_id="implementation_backend",
            classify_routes=[
                ClassifyRoute(agent_id="implementation_frontend"),
                ClassifyRoute(agent_id="implementation_backend", default=True),
            ],
        ),
        WorkflowStageDef(key="verify", name="Verify", order=6, stage_type="verify"),
        WorkflowStageDef(
            key="review",
            name="Review",
            order=7,
            stage_type="parallel",
            agent_id="architecture_reviewer",
            parallel_agents=[
                ParallelAgentSpec(agent_id="architecture_reviewer"),
                ParallelAgentSpec(agent_id="static_qa"),
            ],
        ),
        WorkflowStageDef(
            key="ac_gate", name="AC", order=8, stage_type="gate", agent_id="ac_gatekeeper"
        ),
        WorkflowStageDef(key="learning", name="Learning", order=9, agent_id="learning"),
        WorkflowStageDef(key="done", name="Done", order=10, terminal=True),
    ]


def test_the_template_runs_the_pairs_187_needed_and_not_the_catalogs():
    stages = _blob_187_stages()
    assert template_runs_pair(stages, "planner", "ui-design-decision")
    # The pair the planner wrote: known to the gate, not run by this workflow.
    assert not template_runs_pair(stages, "planner", "spec")
    # A classify route other than the stage's `agent_id`, both into and out of it.
    assert template_runs_pair(stages, "test_designer", "implementation_frontend")
    assert template_runs_pair(stages, "implementation_frontend", "verifier")
    # The parallel stage is transparent: the verifier may hand past the reviewers.
    assert template_runs_pair(stages, "verifier", "static_qa")
    assert template_runs_pair(stages, "verifier", "ac_gatekeeper")
    assert template_runs_pair(stages, "ac_gatekeeper", "learning")
    assert not template_runs_pair(stages, "planner", "ac_gatekeeper")
    assert not template_runs_pair(stages, "learning", "ac_gatekeeper")


def _planner_prompt(stages: list[WorkflowStageDef], agent_id: str = "planner") -> str:
    ticket = Ticket(external_id="blob-187", title="t", workspace_id="ws", workflow_stage_key="plan")
    run = AgentRun(
        run_code="run_x",
        ticket_id="t",
        workspace_id="ws",
        agent_id=agent_id,
        skill_name="",
        stage_key="plan",
    )
    return build_orchestration_context(ticket=ticket, run=run, stage_def=stages[0], stages=stages)


def test_the_planner_is_told_its_pair_from_the_workflow():
    """187's cause: the prompt named no pair, so the agent took the catalog's."""
    text = _planner_prompt(_blob_187_stages())
    assert "- `planner` → `ui-design-decision` (to stage `ui-design`)" in text
    assert "`planner` → `spec`" not in text


def test_a_repair_turn_is_told_the_stages_pair_not_its_own():
    text = _planner_prompt(_blob_187_stages(), agent_id="repair")
    assert "- `planner` → `ui-design-decision` (to stage `ui-design`)" in text
    assert "`repair` →" not in text


def test_a_parallel_reviewer_and_the_last_stage_get_no_pair():
    stages = _blob_187_stages()
    for key, agent in (("review", "static_qa"), ("learning", "learning")):
        stage = next(s for s in stages if s.key == key)
        run = AgentRun(
            run_code="run_x",
            ticket_id="t",
            workspace_id="ws",
            agent_id=agent,
            skill_name="",
            stage_key=key,
        )
        ticket = Ticket(external_id="b", title="t", workspace_id="ws", workflow_stage_key=key)
        text = build_orchestration_context(ticket=ticket, run=run, stage_def=stage, stages=stages)
        assert "Your handoff pair" not in text, key


def test_three_passed_checks_render_three_of_three(isolated_db, tmp_path):
    """AC3, 188's checklist. The gate recounts `required_items_met` from the
    exported YAML; declaring anything but 3/3 here is `handoff_counter_mismatch`."""
    stages = [
        WorkflowStageDef(key="plan", name="Plan", order=1, agent_id="planner"),
        WorkflowStageDef(key="spec", name="Spec", order=2, agent_id="spec"),
    ]
    with Session(isolated_db) as s:
        ws = _workspace(s, _repo(tmp_path))
        template = WorkflowTemplate(
            slug="plan-spec",
            name="plan-spec",
            version=1,
            stages_json=json.dumps([st.model_dump() for st in stages]),
            transitions_json="[]",
        )
        s.add(template)
        s.commit()
        s.refresh(template)
        ticket = _ticket_pinned_to(s, ws, template, stages)
        result = write_handoff(
            s,
            ticket_id=ticket.external_id,
            workspace_slug="wsx",
            from_agent="planner",
            to_agent="spec",
            checklist=_BLOB_188_CHECKLIST,
        )
        doc = latest_handoff_doc(s, ticket.id)

    assert result["status"] == "PASS", result.get("violations")
    assert (result["required_items_met"], result["total_required_items"]) == (3, 3)
    assert doc is not None
    assert (doc["handoff"]["required_items_met"], doc["handoff"]["total_required_items"]) == (3, 3)
