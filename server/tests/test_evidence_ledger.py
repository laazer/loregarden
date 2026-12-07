"""The commit-scoped evidence ledger surfaced to downstream consumer agents.

Lists proof already established for the exact current tree (recorded at HEAD,
clean working tree) so a consumer reuses it instead of redoing it, with the
verifier deliberately excluded to keep its check independent. Only a record
backed by a run the control plane observed tells an agent to stop re-running
something; one resting on its producer's word is listed as a claim.
"""

import pytest
from loregarden.agents.evidence_context import build_evidence_ledger
from loregarden.models.domain import Artifact, GateOutcome
from loregarden.services.evidence import EVIDENCE_META_KEY, resolve_head_sha
from loregarden.services.evidence_reuse import evidence_reuse
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.worktree_snapshot import read_tree
from sqlmodel import select
from tests.gate_evidence_helpers import COMMANDS, commit, gates, record_gate, ticket_on_checkout


@pytest.fixture()
def session_and_ticket(tmp_path, git_repo):
    return ticket_on_checkout(tmp_path, git_repo)


def _record(session, ticket, evidence_kind, commit_sha, content=None):
    return OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind="evidence",
        title=evidence_kind,
        content=content or {},
        evidence_kind=evidence_kind,
        commit_sha=commit_sha,
    )


def _ledger(session, ticket, repo, *, is_verify=False, gates_now=None):
    return build_evidence_ledger(
        session, ticket, read_tree(repo), is_verify=is_verify, gates_now=gates_now
    )


def _reason(session, ticket, repo, kind, gates_now=None):
    decisions = evidence_reuse(session, ticket, read_tree(repo), gates_now=gates_now)
    return next(d for d in decisions if d.kind == kind)


def ticket_artifacts(session):
    return session.exec(select(Artifact).order_by(Artifact.created_at)).all()


def test_ledger_is_empty_when_nothing_is_proven(session_and_ticket, git_repo):
    session, ticket = session_and_ticket
    assert _ledger(session, ticket, git_repo, gates_now=gates()) == ""


def test_a_passed_gate_is_proof_naming_its_commands(session_and_ticket, git_repo):
    """AC2: the reviewer is told which checks passed and not to re-run them."""
    session, ticket = session_and_ticket
    record_gate(session, ticket, GateOutcome.PASSED)
    ledger = _ledger(session, ticket, git_repo, gates_now=gates())
    for command in COMMANDS:
        assert f"`{command}`" in ledger
    assert "Do not re-run them" in ledger


def test_a_passed_gate_says_nothing_once_head_moves(session_and_ticket, git_repo):
    """AC2: proof of one commit is not proof of the next."""
    session, ticket = session_and_ticket
    record_gate(session, ticket, GateOutcome.PASSED)
    commit(git_repo)
    assert _ledger(session, ticket, git_repo, gates_now=gates()) == ""


def test_ledger_is_withheld_from_the_verifier(session_and_ticket, git_repo):
    """AC3: a verifier primed with what was already concluded is no longer independent."""
    session, ticket = session_and_ticket
    record_gate(session, ticket, GateOutcome.PASSED)
    assert _ledger(session, ticket, git_repo, is_verify=True, gates_now=gates()) == ""


@pytest.mark.parametrize(
    "commands_now",
    [
        [*COMMANDS, "oxlint client"],  # added
        COMMANDS[:1],  # removed
        [COMMANDS[0], f"{COMMANDS[1]} --strict"],  # re-flagged
    ],
    ids=["added", "removed", "reflagged"],
)
def test_a_changed_gate_configuration_withdraws_the_proof(
    session_and_ticket, git_repo, commands_now
):
    """AC6: same commit, different gate set: the stamp proves the old set only."""
    session, ticket = session_and_ticket
    record_gate(session, ticket, GateOutcome.PASSED)
    assert _ledger(session, ticket, git_repo, gates_now=gates(commands_now)) == ""
    assert (
        "produced by a different configuration"
        in _reason(session, ticket, git_repo, "static_gates_green", gates(commands_now)).reason
    )


def test_reordering_the_commands_keeps_the_proof(session_and_ticket, git_repo):
    """Order changes which failure is reported first, never whether all passed."""
    session, ticket = session_and_ticket
    record_gate(session, ticket, GateOutcome.PASSED)
    assert "Do not re-run them" in _ledger(
        session, ticket, git_repo, gates_now=gates(list(reversed(COMMANDS)))
    )


def test_an_unreadable_profile_honours_no_gate_proof(session_and_ticket, git_repo):
    session, ticket = session_and_ticket
    record_gate(session, ticket, GateOutcome.PASSED)
    assert _ledger(session, ticket, git_repo, gates_now=None) == ""
    assert "could not be read" in _reason(session, ticket, git_repo, "static_gates_green").reason


def test_every_refusal_reads_differently(session_and_ticket, git_repo, tmp_path):
    """AC7: never recorded, superseded and reconfigured are three different sentences."""
    session, ticket = session_and_ticket
    never = _reason(session, ticket, git_repo, "static_gates_green", gates()).reason
    record_gate(session, ticket, GateOutcome.PASSED)
    reconfigured = _reason(
        session, ticket, git_repo, "static_gates_green", gates(COMMANDS[:1])
    ).reason
    commit(git_repo)
    superseded = _reason(session, ticket, git_repo, "static_gates_green", gates()).reason

    assert never.startswith("never recorded")
    assert "superseded: HEAD is now" in superseded
    assert "different configuration" in reconfigured
    assert len({never, superseded, reconfigured}) == 3


def test_an_agent_recorded_full_suite_is_a_claim_not_proof(session_and_ticket, git_repo):
    """AC9: a producer's word alone never tells the reviewer to skip the suite."""
    session, ticket = session_and_ticket
    head = resolve_head_sha(session, ticket)
    _record(session, ticket, "full_suite_green", head)
    _record(session, ticket, "real_surface", head)

    ledger = _ledger(session, ticket, git_repo, gates_now=gates())
    assert "Do not re-run it" not in ledger
    assert "Claimed, not observed: the full regression suite passing" in ledger
    assert "Claimed, not observed: a capture from the real surface" in ledger


def test_a_full_suite_naming_an_observed_pass_is_proof(session_and_ticket, git_repo):
    """AC9: the same record backed by an evaluation the control plane watched is proof."""
    session, ticket = session_and_ticket
    record_gate(session, ticket, GateOutcome.PASSED)
    context = next(a for a in ticket_artifacts(session) if a.kind == "context")
    _record(
        session,
        ticket,
        "full_suite_green",
        resolve_head_sha(session, ticket),
        {EVIDENCE_META_KEY: {"observed": {"kind": "gate_evaluation", "ref": context.id}}},
    )
    assert "Do not re-run it" in _ledger(session, ticket, git_repo, gates_now=gates())


def test_an_observed_reference_to_a_failed_evaluation_is_not_proof(session_and_ticket, git_repo):
    session, ticket = session_and_ticket
    record_gate(session, ticket, GateOutcome.FAILED, message="E501", command=COMMANDS[0])
    context = next(a for a in ticket_artifacts(session) if a.kind == "context")
    _record(
        session,
        ticket,
        "full_suite_green",
        resolve_head_sha(session, ticket),
        {EVIDENCE_META_KEY: {"observed": {"kind": "gate_evaluation", "ref": context.id}}},
    )
    decision = _reason(session, ticket, git_repo, "full_suite_green", gates())
    assert not decision.proof
    assert "not passed" in decision.reason


def test_ledger_excludes_evidence_from_an_earlier_commit(session_and_ticket, git_repo):
    session, ticket = session_and_ticket
    _record(session, ticket, "full_suite_green", "an-earlier-commit")
    assert _ledger(session, ticket, git_repo, gates_now=gates()) == ""


def test_ledger_is_empty_when_the_tree_is_dirty(session_and_ticket, git_repo):
    """An uncommitted edit moves the tree off what was proven, so nothing is
    surfaced as reusable."""
    session, ticket = session_and_ticket
    record_gate(session, ticket, GateOutcome.PASSED)
    (git_repo / "drift.txt").write_text("x", encoding="utf-8")
    assert _ledger(session, ticket, git_repo, gates_now=gates()) == ""
    assert (
        "1 uncommitted path(s)"
        in _reason(session, ticket, git_repo, "static_gates_green", gates()).reason
    )


def test_a_later_failure_at_the_same_commit_withdraws_the_pass(session_and_ticket, git_repo):
    session, ticket = session_and_ticket
    record_gate(session, ticket, GateOutcome.PASSED)
    record_gate(session, ticket, GateOutcome.FAILED, message="E501", command=COMMANDS[0])
    assert _ledger(session, ticket, git_repo, gates_now=gates()) == ""
