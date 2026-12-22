"""An edge a workspace transition script does not model is visible, never quiet (lg-milestone-that-2831).

A transition script passes an edge whose name it does not recognise with none of
its gates run. That was logged at `info`, which reaches no handler, so a stage
renamed in the workflow builder could switch a workspace's gates off with no
trace: blobert's lint gate keyed on `implementation` while the template said
`implement`, and blob-sprite-studio-185 crossed every transition unlinted.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest
from loregarden.config import settings
from loregarden.models.domain import (
    DomainEvent,
    EventType,
    GateOutcome,
    Ticket,
    TransitionScriptVerdict,
    WorkflowInstance,
    WorkflowTemplate,
)
from loregarden.models.domain.studio_drift import UngatedEdgeReason
from loregarden.services.gates.gate_runner import DEFAULT_TRANSITION_SCRIPT, run_transition_gates
from loregarden.services.orchestration_profile import GatesConfig, OrchestrationProfile
from loregarden.services.studio_gate_coverage import edges, gate_coverage
from loregarden.testing.factories import make_ticket, make_workspace
from sqlmodel import Session, select

#: argparse's `choices=` refusal, the way blobert's script answered an edge it
#: did not model.
REJECTS_EVERY_EDGE = """\
    import sys
    sys.stderr.write("error: argument --transition: invalid choice: 'x'\\n")
    sys.exit(2)
    """
ACCEPTS_EVERY_EDGE = "import sys; sys.exit(0)\n"


@pytest.fixture(autouse=True)
def _no_gate_lease(monkeypatch):
    """The gate's capacity lease is not under test (`test_gate_capacity.py`)."""
    monkeypatch.setattr(settings, "docker_capacity_enabled", False)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


def _script(root: Path, body: str) -> None:
    path = root / DEFAULT_TRANSITION_SCRIPT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body), encoding="utf-8")


def _gate(session, root: Path, *, commands: list[str] | None = None):
    workspace = make_workspace(session, slug="edges", repo_path=str(root))
    ticket = make_ticket(session, workspace_id=workspace.id)
    profile = OrchestrationProfile(
        slug="edges", gates=GatesConfig(enabled=True, commands=commands or [])
    )
    return run_transition_gates(
        session, profile, workspace, ticket, from_stage="implement", to_stage="verify"
    )


def test_an_unmodeled_edge_is_recorded_as_unmodeled_and_said(session, tmp_path):
    _script(tmp_path, REJECTS_EVERY_EDGE)

    result = _gate(session, tmp_path, commands=["true"])

    assert (result.ok, result.outcome) == (True, GateOutcome.PASSED)
    assert result.transition_script is TransitionScriptVerdict.UNMODELED
    assert "does not model implement_to_verify" in result.message


def test_an_unmodeled_edge_with_nothing_else_is_skipped_naming_why(session, tmp_path):
    _script(tmp_path, REJECTS_EVERY_EDGE)

    result = _gate(session, tmp_path)

    assert result.outcome is GateOutcome.SKIPPED
    assert "does not model implement_to_verify" in result.message


def test_a_modeled_edge_is_recorded_as_modeled(session, tmp_path):
    _script(tmp_path, ACCEPTS_EVERY_EDGE)

    result = _gate(session, tmp_path)

    assert result.transition_script is TransitionScriptVerdict.MODELED
    assert "does not model" not in result.message


def test_no_script_is_not_configured(session, tmp_path):
    result = _gate(session, tmp_path, commands=["true"])

    assert result.transition_script is TransitionScriptVerdict.NOT_CONFIGURED


# --- the builder's drift check ---


@pytest.fixture(name="template")
def template_fixture(session, tmp_path, monkeypatch):
    """A published template that workspace `edges` runs, with a transition script."""
    monkeypatch.setattr(settings, "repo_root", tmp_path / "loregarden")
    profiles = tmp_path / "loregarden" / "agent_context" / "orchestration"
    profiles.mkdir(parents=True)
    (profiles / "edges.yaml").write_text("slug: edges\ngates:\n  enabled: true\n")
    root = tmp_path / "repo"
    _script(root, ACCEPTS_EVERY_EDGE)
    workspace = make_workspace(session, slug="edges", repo_path=str(root))
    template = WorkflowTemplate(
        slug="studio-edges",
        name="Edges",
        stages_json="[]",
        transitions_json=json.dumps([{"from": "plan", "to": "implement"}]),
    )
    session.add(template)
    session.commit()
    ticket = make_ticket(session, workspace_id=workspace.id)
    session.add(WorkflowInstance(ticket_id=ticket.id, template_id=template.id))
    session.commit()
    return template


def _record(session, template, verdict: TransitionScriptVerdict) -> None:
    """A gate evaluation of plan -> implement in the workspace running `template`."""
    instance = session.exec(
        select(WorkflowInstance).where(WorkflowInstance.template_id == template.id)
    ).one()
    ticket = session.get(Ticket, instance.ticket_id)
    session.add(
        DomainEvent(
            type=EventType.GATE_EVALUATED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload_json=json.dumps(
                {"from_stage": "plan", "to_stage": "implement", "transition_script": verdict.value}
            ),
        )
    )
    session.commit()


def test_a_draft_edge_the_template_lacks_is_flagged_new(session, template):
    renamed = edges(json.dumps([{"from": "plan", "to": "implementation"}]))

    ungated, unreadable = gate_coverage(session, template, renamed)

    assert [(e.workspace_slug, e.from_stage, e.to_stage, e.reason) for e in ungated] == [
        ("edges", "plan", "implementation", UngatedEdgeReason.NEW_EDGE)
    ]
    assert unreadable == []


def test_an_edge_last_recorded_unmodeled_is_flagged(session, template):
    _record(session, template, TransitionScriptVerdict.UNMODELED)

    ungated, _ = gate_coverage(session, template, edges(template.transitions_json))

    assert [e.reason for e in ungated] == [UngatedEdgeReason.LAST_UNMODELED]


def test_an_edge_the_script_modeled_since_is_not_flagged(session, template):
    _record(session, template, TransitionScriptVerdict.UNMODELED)
    _record(session, template, TransitionScriptVerdict.MODELED)

    ungated, _ = gate_coverage(session, template, edges(template.transitions_json))

    assert ungated == []


def test_an_edge_with_no_recorded_verdict_is_not_flagged(session, template):
    """Evaluations from before the verdict was recorded carry none; flagging
    them would warn on every publish."""
    ungated, _ = gate_coverage(session, template, edges(template.transitions_json))

    assert ungated == []


def test_a_workspace_with_gates_off_is_not_flagged(session, template, tmp_path):
    profiles = tmp_path / "loregarden" / "agent_context" / "orchestration"
    (profiles / "edges.yaml").write_text("slug: edges\ngates:\n  enabled: false\n")
    renamed = edges(json.dumps([{"from": "plan", "to": "implementation"}]))

    ungated, _ = gate_coverage(session, template, renamed)

    assert ungated == []


def test_a_workspace_with_no_script_is_not_flagged(session, template, tmp_path):
    (tmp_path / "repo" / DEFAULT_TRANSITION_SCRIPT).unlink()
    renamed = edges(json.dumps([{"from": "plan", "to": "implementation"}]))

    ungated, _ = gate_coverage(session, template, renamed)

    assert ungated == []


def test_an_unreadable_profile_is_reported_not_swallowed(session, template, tmp_path):
    profiles = tmp_path / "loregarden" / "agent_context" / "orchestration"
    (profiles / "edges.yaml").write_text("gates: [unclosed\n")

    ungated, unreadable = gate_coverage(session, template, edges(template.transitions_json))

    assert ungated == []
    assert len(unreadable) == 1 and unreadable[0].startswith("edges: ")
