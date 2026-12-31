"""A transition-gate evaluation becomes commit-stamped `static_gates_green` evidence.

Recorded by the code that watched the gate return, for the exact commit it
judged, with a status that says whether it passed, failed or could not run.
"""

from __future__ import annotations

import json
from unittest import mock

import pytest
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import (
    Artifact,
    EvidenceStatus,
    GateFixTier,
    GateOutcome,
    Workspace,
)
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.evidence import (
    EVIDENCE_META_KEY,
    STATIC_GATES_EVIDENCE_KIND,
    evidence_meta,
    evidence_records,
    full_suite_green_at_head,
    resolve_head_sha,
)
from loregarden.services.evidence_reuse import evidence_reuse
from loregarden.services.gates.gate_evidence import excuse_failed_gates, gate_config_digest
from loregarden.services.gates.gate_observability import run_and_record_gates
from loregarden.services.gates.gate_recovery import GateDecision
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.orchestration_profile import OrchestrationProfile
from loregarden.services.stages.stage_verdict import _recorded_check_signals
from loregarden.services.worktree_snapshot import read_tree
from loregarden.testing.factories import make_agent_run, make_orchestration_run
from sqlmodel import select
from tests.gate_evidence_helpers import COMMANDS, gates, record_gate, ticket_on_checkout


@pytest.fixture()
def session_and_ticket(tmp_path, git_repo):
    return ticket_on_checkout(tmp_path, git_repo)


def _evidence(session, ticket):
    return evidence_records(session, ticket, evidence_kind=STATIC_GATES_EVIDENCE_KIND)


@pytest.mark.parametrize(
    ("outcome", "status"),
    [
        (GateOutcome.PASSED, EvidenceStatus.ESTABLISHED),
        (GateOutcome.FAILED, EvidenceStatus.FAILED),
        (GateOutcome.UNAVAILABLE, EvidenceStatus.UNAVAILABLE),
        (GateOutcome.TIMEOUT, EvidenceStatus.UNAVAILABLE),
    ],
)
def test_an_evaluation_is_recorded_at_head_with_its_status(session_and_ticket, outcome, status):
    """AC1: one record per evaluation, stamped with the commit and configuration it judged."""
    session, ticket = session_and_ticket
    record_gate(session, ticket, outcome, message="why", command=COMMANDS[0])
    [record] = _evidence(session, ticket)
    assert record.artifact.commit_sha == resolve_head_sha(session, ticket)
    assert record.meta.status is status
    assert record.meta.commands == COMMANDS
    assert record.meta.config_digest == gate_config_digest(gates())
    context = session.get(Artifact, record.meta.observed.ref)
    assert context is not None and context.kind == "context"


@pytest.mark.parametrize("outcome", [GateOutcome.SKIPPED, GateOutcome.DISABLED])
def test_an_evaluation_that_ran_nothing_records_nothing(session_and_ticket, outcome):
    session, ticket = session_and_ticket
    record_gate(session, ticket, outcome)
    assert _evidence(session, ticket) == []


def test_no_configured_command_records_nothing(session_and_ticket):
    """AC1: an evaluation that examined nothing is not evidence of anything."""
    session, ticket = session_and_ticket
    record_gate(session, ticket, GateOutcome.PASSED, commands=[])
    assert _evidence(session, ticket) == []


def test_a_dirty_tree_records_nothing(session_and_ticket, git_repo):
    """AC1: no commit describes an uncommitted tree, so no stamp claims one does."""
    session, ticket = session_and_ticket
    (git_repo / "drift.txt").write_text("x", encoding="utf-8")
    record_gate(session, ticket, GateOutcome.PASSED)
    assert _evidence(session, ticket) == []


def _run_gates(session, ticket, commands):
    profile = OrchestrationProfile(slug="gate-evidence")
    profile.gates.enabled = True
    profile.gates.commands = commands
    return run_and_record_gates(
        session,
        OrchestrationCallbackService(session),
        ticket,
        None,
        profile,
        session.get(Workspace, "ws"),
        None,
        from_stage="implement",
        to_stage="review",
        fix_tier=GateFixTier.NONE,
    )


@pytest.mark.parametrize(
    ("command", "status"), [("true", EvidenceStatus.ESTABLISHED), ("false", EvidenceStatus.FAILED)]
)
def test_the_gate_the_orchestrator_runs_is_what_gets_recorded(session_and_ticket, command, status):
    """AC1 end to end: the real runner, the real commands, one record of what they said."""
    session, ticket = session_and_ticket
    _run_gates(session, ticket, [command])
    [record] = _evidence(session, ticket)
    assert record.meta.status is status
    assert record.meta.commands == [command]


def test_a_gate_that_raises_records_nothing(session_and_ticket, git_repo):
    """AC8: output a dying gate left behind is not evidence; only a returned evaluation is."""
    session, ticket = session_and_ticket

    def dies(*_args, **_kwargs):
        (git_repo / ".git" / "gate-report.json").write_text('{"ok": true}', encoding="utf-8")
        raise RuntimeError("killed mid-run")

    with (
        mock.patch(
            "loregarden.services.gates.gate_observability.run_transition_gates", side_effect=dies
        ),
        pytest.raises(RuntimeError),
    ):
        _run_gates(session, ticket, ["true"])
    assert _evidence(session, ticket) == []


def test_the_record_and_its_status_are_one_write(session_and_ticket):
    """AC8: no reader sees an evidence row before the status saying what it is."""
    session, ticket = session_and_ticket
    callbacks = OrchestrationCallbackService(session)
    with mock.patch.object(
        OrchestrationCallbackService, "attach_artifact", wraps=callbacks.attach_artifact
    ) as attach:
        record_gate(session, ticket, GateOutcome.FAILED, message="E501", command=COMMANDS[0])
    evidence_calls = [c for c in attach.call_args_list if c.kwargs.get("kind") == "evidence"]
    assert len(evidence_calls) == 1
    assert evidence_calls[0].kwargs["content"][EVIDENCE_META_KEY]["status"] == "failed"


def test_an_unavailable_check_is_recorded_as_such(session_and_ticket, git_repo):
    """AC11: "could not be asked" names the command and the reason, and proves nothing."""
    session, ticket = session_and_ticket
    reason = "tsc is not installed in this checkout (exit 69)"
    record_gate(session, ticket, GateOutcome.UNAVAILABLE, message=reason, command=COMMANDS[1])
    [record] = _evidence(session, ticket)
    assert record.meta.status is EvidenceStatus.UNAVAILABLE
    assert record.meta.reason == reason
    assert COMMANDS[1] in record.artifact.title
    assert not full_suite_green_at_head(session, ticket, git_repo)
    decision = next(
        d
        for d in evidence_reuse(session, ticket, read_tree(git_repo), gates_now=gates())
        if d.kind == STATIC_GATES_EVIDENCE_KIND
    )
    assert not decision.reusable
    assert decision.reason.endswith(f"as unavailable: {reason}")


def test_unavailable_reads_differently_from_never_tried(session_and_ticket, git_repo):
    """AC11: a recorded attempt is distinguishable from no attempt."""
    session, ticket = session_and_ticket

    def reason():
        return next(
            d.reason
            for d in evidence_reuse(session, ticket, read_tree(git_repo), gates_now=gates())
            if d.kind == STATIC_GATES_EVIDENCE_KIND
        )

    never = reason()
    record_gate(session, ticket, GateOutcome.UNAVAILABLE, message="no toolchain")
    assert never.startswith("never recorded")
    assert "as unavailable" in reason()


@pytest.fixture()
def run_on(session_and_ticket):
    session, ticket = session_and_ticket
    orch = make_orchestration_run(
        session, workspace_id="ws", ticket_id=ticket.id, run_code="orch_ev1"
    )

    def make(skill: str, stage: str) -> str:
        run = make_agent_run(
            session,
            workspace_id="ws",
            ticket_id=ticket.id,
            run_code=f"run_{skill}",
            orchestration_run_id=orch.id,
            stage_key=stage,
            skill_name=skill,
            status="running",
            command="",
            stdout="",
            stderr="",
        )
        return run.run_code

    return make


def _attach(session, run_code, evidence_kind, content=None):
    arguments = {"run_id": run_code, "evidence_kind": evidence_kind, "title": evidence_kind}
    if content is not None:
        arguments["content_json"] = json.dumps(content)
    return execute_tool(session, "loregarden_attach_evidence", arguments)


def test_the_suite_runner_may_record_a_green_suite(session_and_ticket, run_on):
    """AC12: the run that ran the full suite records it."""
    session, ticket = session_and_ticket
    result = json.loads(_attach(session, run_on("run_tests", "verify-suite"), "full_suite_green"))
    assert session.get(Artifact, result["artifact_id"]).evidence_kind == "full_suite_green"


def test_another_stage_may_not_claim_a_green_suite(session_and_ticket, run_on, git_repo):
    """AC12: refused, nothing written, and the suite does not read as green."""
    session, ticket = session_and_ticket
    with pytest.raises(ValueError, match="run_tests"):
        _attach(session, run_on("apply_patch", "implement"), "full_suite_green")
    assert session.exec(select(Artifact).where(Artifact.kind == "evidence")).all() == []
    assert not full_suite_green_at_head(session, ticket, git_repo)


def test_no_run_may_attach_gate_evidence(session_and_ticket, run_on):
    session, _ = session_and_ticket
    with pytest.raises(ValueError, match="recorded by the orchestrator"):
        _attach(session, run_on("run_tests", "verify-suite"), STATIC_GATES_EVIDENCE_KIND)


def test_no_run_may_forge_what_was_observed(session_and_ticket, run_on):
    session, _ = session_and_ticket
    forged = {EVIDENCE_META_KEY: {"observed": {"kind": "gate_evaluation", "ref": "x"}}}
    with pytest.raises(ValueError, match=EVIDENCE_META_KEY):
        _attach(session, run_on("apply_patch", "implement"), "real_surface", forged)


def test_unreadable_metadata_reads_as_no_observation(session_and_ticket):
    session, ticket = session_and_ticket
    artifact = OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind="evidence",
        title="odd",
        content={EVIDENCE_META_KEY: {"status": "maybe"}},
        evidence_kind="real_surface",
        commit_sha="abc",
    )
    meta = evidence_meta(artifact)
    assert meta.observed is None
    assert meta.status is EvidenceStatus.ESTABLISHED


def test_a_failure_the_gate_let_through_holds_no_later_pass(session_and_ticket, git_repo):
    """The gate said this failure is other work's; the next stage's pass must agree."""
    session, ticket = session_and_ticket
    record_gate(session, ticket, GateOutcome.FAILED, message="other/thing.py:1: bad")
    assert [s.source for s in _recorded_check_signals(session, ticket, "verifier", "verify")] == [
        "recorded_check"
    ]

    excuse_failed_gates(session, ticket, why="other/thing.py is not this ticket's")

    assert _recorded_check_signals(session, ticket, "verifier", "verify") == []
    # Still not green: a reader must not take the gates as passing on this tree.
    (record,) = _evidence(session, ticket)
    assert record.meta.status is EvidenceStatus.FAILED


def test_a_later_failure_of_its_own_still_holds(session_and_ticket):
    session, ticket = session_and_ticket
    record_gate(session, ticket, GateOutcome.FAILED, message="other/thing.py:1: bad")
    excuse_failed_gates(session, ticket, why="not this ticket's")

    record_gate(session, ticket, GateOutcome.FAILED, message="mine.py:1: bad")

    assert len(_recorded_check_signals(session, ticket, "verifier", "verify")) == 1


def test_the_gate_excuses_the_failure_it_lets_through(session_and_ticket):
    session, ticket = session_and_ticket
    orch_run = make_orchestration_run(session, workspace_id="ws", ticket_id=ticket.id)
    make_agent_run(
        session,
        workspace_id="ws",
        ticket_id=ticket.id,
        stage_key="implement",
        changed_paths_json=json.dumps(["mine/widget.py"]),
    )
    detail = "other/thing.py:1: bad"
    record_gate(session, ticket, GateOutcome.FAILED, message=detail)

    decision = BuiltinOrchestrator(session).gates._decide_unfixed_gate_failure(
        ticket, None, [], orch_run, OrchestrationProfile(slug="ws"), "implement", detail
    )

    assert decision is GateDecision.PASS
    assert _recorded_check_signals(session, ticket, "verifier", "verify") == []
