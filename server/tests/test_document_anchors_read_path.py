"""R7: the predicate is called at every stage transition AND on every agent read path.

Specification artifact 7/8 (lg-code-knowledge-1189). Two call sites:

1. The transition gate — one call inside `gate_runner.run_transition_gates`,
   before the configured commands. Not a new gate module and not a second gate
   registry: the existing seam, because a second convention is worse than the
   one that exists.
2. The four AGENT read paths — `ancestor_documents_context._candidates` (inline
   ancestor documents), `document_tools.read_artifact_tool`,
   `ticket_documents.document_index` and `spec_snapshot`. The first two WITHHOLD
   a non-FRESH body and name the state; the last two ADD a freshness field and
   refuse nothing, because the listing must still show the row — a refusal has
   to be diagnosable rather than an absence.

X5, and the thing these tests exist to keep apart: `document_body` is NOT the
refusal site. `ReaderHost` reads the body through it too, and the operator is
the only party who can re-anchor; refusing them makes 1,930 documents
unreadable and therefore unfixable on the morning this lands.

TRAP: these paths run inside stage-prompt assembly for every stage of every
ticket, so the refusal is a VALUE on every path and never an exception.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loregarden.config import settings
from loregarden.mcp.document_tools import read_artifact_tool
from loregarden.models.domain import WorkflowStageDef, Workspace
from loregarden.models.domain.document_anchor_enums import DocumentFreshness
from loregarden.services.gates.gate_runner import run_transition_gates
from loregarden.services.orchestration_profile import GatesConfig, OrchestrationProfile
from loregarden.services.tickets.ticket_documents import document_body, document_index
from sqlmodel import Session
from tests.document_anchor_fixtures import (  # noqa: F401 - fixtures by name
    CITES_NOTHING_BODY,
    LOCAL_BODY,
    anchor_repo_fixture,
    anchor_ticket_fixture,
    fresh_document_fixture,
    local_document_fixture,
    make_document,
    reanchor_document,
    state_of,
)


@pytest.fixture(name="drifted_document")
def drifted_document_fixture(db_session: Session, fresh_document, anchor_repo: Path):
    """A document anchored and then left behind by its own source."""
    (anchor_repo / "server/pkg/config.py").write_text("PROVIDER = None\n", encoding="utf-8")
    assert state_of(db_session, fresh_document, anchor_repo).state is DocumentFreshness.DRIFTED
    return fresh_document


def _inline_rendering(session: Session, ticket) -> str:
    """The ancestor-documents block a stage prompt would be given, verbatim."""
    from loregarden.agents.ancestor_documents_context import build_ancestor_documents_context

    return build_ancestor_documents_context(session, ticket, [])


# ==========================================================================
# AC7 — the agent read paths
# ==========================================================================


def test_agent_read_path_refuses_a_non_fresh_body(
    db_session: Session, anchor_ticket, drifted_document, anchor_repo: Path, monkeypatch
):
    """AC7, the named test. `read_artifact_tool` and the inline ancestor
    rendering both withhold the body of a DRIFTED document and both name its
    state. This is a READ, not a publish."""
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(anchor_repo))

    payload = json.loads(read_artifact_tool(db_session, {"artifact_id": drifted_document.id}))
    rendered = _inline_rendering(db_session, anchor_ticket)

    assert "the binding breaks" not in json.dumps(payload), payload
    assert DocumentFreshness.DRIFTED.value in json.dumps(payload)

    assert "the binding breaks" not in rendered
    assert DocumentFreshness.DRIFTED.value in rendered or "Drifted" in rendered


def test_a_fresh_document_is_still_served_in_full(
    db_session: Session, anchor_ticket, fresh_document, anchor_repo: Path, monkeypatch
):
    """BREAK: the positive control. An implementation that withheld EVERY body
    passes `test_agent_read_path_refuses_a_non_fresh_body` and silently empties
    every stage prompt in the product."""
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(anchor_repo))

    payload = json.loads(read_artifact_tool(db_session, {"artifact_id": fresh_document.id}))

    assert "the binding breaks" in json.dumps(payload)


def test_the_refusal_names_the_state_rather_than_serving_an_empty_body(
    db_session: Session, drifted_document, anchor_repo: Path, monkeypatch
):
    """BREAK: returning `body: ""` satisfies "the body is withheld" and is
    indistinguishable from a document that has no body — the reference's defect
    in a new place: absence presented as a fact. The state must be ON the answer."""
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(anchor_repo))

    payload = json.loads(read_artifact_tool(db_session, {"artifact_id": drifted_document.id}))
    flattened = json.dumps(payload)

    assert DocumentFreshness.DRIFTED.value in flattened
    assert "anchor" in flattened.lower()


def test_listing_still_shows_the_row_and_its_state(
    db_session: Session, anchor_ticket, drifted_document, anchor_repo: Path, monkeypatch
):
    """AC7, the named test. `document_index` refuses nothing: a document missing
    from the listing is an absence nobody can diagnose, while a row carrying
    `drifted` is a state somebody can act on."""
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(anchor_repo))

    listed = document_index(db_session, anchor_ticket)

    rows = {item["artifact_id"]: item for item in listed}
    assert drifted_document.id in rows
    assert rows[drifted_document.id].get("freshness") == DocumentFreshness.DRIFTED.value


def test_the_spec_snapshot_carries_freshness(
    db_session: Session, anchor_ticket, drifted_document, anchor_repo: Path, monkeypatch
):
    """AC7. The fourth named read path. The snapshot is what a run was GIVEN, so
    a document that changed state between two runs must read as a different spec."""
    from loregarden.services.spec_snapshot import spec_snapshot

    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(anchor_repo))

    snapshot = spec_snapshot(db_session, anchor_ticket)

    assert DocumentFreshness.DRIFTED.value in snapshot.model_dump_json()


def test_document_body_still_serves_the_reader(db_session: Session, drifted_document):
    """AC7 constraint and X5, the trap this whole file exists around.

    `ticket_documents.document_body` is NOT the refusal site. `ReaderHost` reads
    through it, and wiring the refusal in here makes every document unreadable in
    the reader — the one thing X5 forbids, and the thing that makes 1,930
    documents unfixable because only the operator can re-anchor them.
    """
    assert "the binding breaks" in document_body(db_session, drifted_document.id)
    assert document_body(db_session, drifted_document.id) == LOCAL_BODY


def test_the_read_path_returns_a_value_when_the_detector_cannot_run(
    db_session: Session, anchor_ticket, drifted_document, monkeypatch, tmp_path
):
    """AC7, the named test. No exception escapes with the repo root missing.
    These paths run inside stage-prompt assembly for every stage of every ticket;
    an exception here is a total outage rather than a failed check."""
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(tmp_path / "no-such-checkout"))

    payload = json.loads(read_artifact_tool(db_session, {"artifact_id": drifted_document.id}))
    listed = document_index(db_session, anchor_ticket)
    rendered = _inline_rendering(db_session, anchor_ticket)

    assert payload
    assert any(item["artifact_id"] == drifted_document.id for item in listed)
    assert isinstance(rendered, str)


# ==========================================================================
# AC7 — the transition gate
# ==========================================================================


def _profile() -> OrchestrationProfile:
    return OrchestrationProfile(slug="anchors", gates=GatesConfig(enabled=True, commands=[]))


def test_the_gate_refuses_a_transition_with_a_non_fresh_document(
    db_session: Session, anchor_ticket, drifted_document, anchor_repo: Path, monkeypatch
):
    """AC7, the named test. One call inside `run_transition_gates`, returning
    ok=False and naming the document and its state."""
    monkeypatch.setattr(settings, "docker_capacity_enabled", False)
    workspace = Workspace(slug="anchors", name="Anchors", repo_path=str(anchor_repo))

    result = run_transition_gates(
        db_session,
        _profile(),
        workspace,
        anchor_ticket,
        from_stage="test-design",
        to_stage="implement",
        stage_def=WorkflowStageDef(key="test-design", name="Design Tests"),
    )

    assert not result.ok, result.message
    assert drifted_document.title in result.message
    assert DocumentFreshness.DRIFTED.value in result.message


def test_the_gate_passes_a_transition_whose_documents_are_all_fresh(
    db_session: Session, anchor_ticket, fresh_document, anchor_repo: Path, monkeypatch
):
    """BREAK: the positive control for the gate. A check wired to refuse
    unconditionally passes the test above and stops every ticket in the product."""
    monkeypatch.setattr(settings, "docker_capacity_enabled", False)
    workspace = Workspace(slug="anchors", name="Anchors", repo_path=str(anchor_repo))

    result = run_transition_gates(
        db_session,
        _profile(),
        workspace,
        anchor_ticket,
        from_stage="test-design",
        to_stage="implement",
        stage_def=WorkflowStageDef(key="test-design", name="Design Tests"),
    )

    assert result.ok, result.message


def test_the_freshness_check_is_a_call_inside_run_transition_gates_not_a_second_registry():
    """AC7 constraint, and the ticket's out-of-scope list: no second gate module
    and no second gate registry. Following the existing seam beats making two
    conventions, and a reviewer should be able to see that from the tree."""
    from loregarden.services.gates import gate_runner

    source = Path(gate_runner.__file__).resolve().read_text(encoding="utf-8")
    assert "document_anchors" in source, (
        "run_transition_gates does not reach the freshness predicate, so the gate "
        "lives somewhere else — which is the second convention the ticket forbids"
    )

    gates_package = Path(gate_runner.__file__).resolve().parent
    assert not [
        path.name
        for path in gates_package.glob("*.py")
        if "anchor" in path.name or "freshness" in path.name
    ], "a new gate module appeared beside gate_runner"


# ==========================================================================
# AC7 — UNANCHORED is withheld on the READ path, which is the wide half
# ==========================================================================
#
# Every test above reaches the refusal through DRIFTED. That left the breadth
# of AC7's read path unpinned: an implementation exempting UNANCHORED from it —
# serving the body of any document that was simply never anchored — passes every
# one of them, and a decision no test asserts is one the next change deletes for
# free.
#
# The GATE half of that breadth was SUPERSEDED. Spec artifact 7/8 REVISED
# (eb3d9e26) narrowed the gate to the three states that say something CHANGED,
# and a test asserting it refuses on UNANCHORED is now asserting the defect; it
# was deleted here. What refuses at the gate is pinned below, over the whole
# enum, under "AC7 as revised". The read path is NOT narrowed: all 1,930 latest
# documents are UNANCHORED on the morning this lands and no ancestor-document
# body reaches an agent until each is re-anchored by hand, while every one of
# their chains still transitions.


def test_an_unanchored_document_is_withheld_from_agents_too(
    db_session: Session, anchor_ticket, local_document, anchor_repo: Path, monkeypatch
):
    """AC7 at its widest, and the zero-anchor case the ticket is named for.

    `local_document` has no anchoring row, so it is UNANCHORED — absence of
    evidence, which this package refuses to report as positive evidence. Its
    body is withheld on both agent read paths exactly as a DRIFTED one is.
    """
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(anchor_repo))
    assert state_of(db_session, local_document, anchor_repo).state is DocumentFreshness.UNANCHORED

    payload = json.loads(read_artifact_tool(db_session, {"artifact_id": local_document.id}))
    rendered = _inline_rendering(db_session, anchor_ticket)

    assert "the binding breaks" not in json.dumps(payload), payload
    assert DocumentFreshness.UNANCHORED.value in json.dumps(payload)

    assert "the binding breaks" not in rendered
    assert DocumentFreshness.UNANCHORED.value in rendered or "Unanchored" in rendered


def test_a_document_citing_no_path_stays_withheld_with_no_remedy_in_the_product(
    db_session: Session, anchor_ticket, anchor_repo: Path, monkeypatch
):
    """The accepted limit of the decision, pinned so it is not mistaken for a bug.

    478 of the 1,930 latest documents cite no path at all. AC4 refuses a write
    with an empty anchor set, so such a document can never be anchored, and AC7
    withholds its body from agents permanently. Both halves were named in the
    question the operator answered. This test asserts the pair together: anyone
    who later decides that combination is untenable is changing a decision, and
    should have to edit the sentence that records it.
    """
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(anchor_repo))
    document = make_document(db_session, anchor_ticket, body=CITES_NOTHING_BODY)

    with pytest.raises(ValueError):
        reanchor_document(db_session, document.id, repo_root=anchor_repo)

    assert state_of(db_session, document, anchor_repo).state is DocumentFreshness.UNANCHORED
    payload = json.loads(read_artifact_tool(db_session, {"artifact_id": document.id}))
    assert DocumentFreshness.UNANCHORED.value in json.dumps(payload)
    assert "No path is named here" not in json.dumps(payload)


def test_a_never_anchored_document_is_told_apart_from_one_that_cites_nothing(
    db_session: Session, anchor_ticket, anchor_repo: Path
):
    """The day-one corpus must not read on the wire as "there is nothing to anchor".

    AC12's day-one state is UNANCHORED for 1,930 of 1,930 documents, and the
    per-document re-anchor is the only remedy the product ships for it. The
    client decides whether to offer that remedy from the wire payload alone
    (`DocumentReanchorModal.tsx:91` reads `anchor_count === 0 && drifts.length
    === 0` as "cites no source file", withholds the submit and the AC6
    attestation checkbox, and prints a sentence saying so).

    `freshness.state_for` returns before resolving any citation when there is
    no anchoring row, so BOTH of these documents produce the identical payload
    — even though one cites two tracked files and could be anchored this
    second, and the other genuinely cites none. Absence of evidence reported as
    positive evidence, in the wire shape, which is this ticket's own thesis.
    """
    from loregarden.services.document_anchors import freshness

    cites_sources = make_document(
        db_session, anchor_ticket, body=LOCAL_BODY, title="Cites two tracked files"
    )
    cites_nothing = make_document(
        db_session, anchor_ticket, body=CITES_NOTHING_BODY, title="Cites no path at all"
    )

    anchorable = freshness.as_wire(state_of(db_session, cites_sources, anchor_repo))
    unanchorable = freshness.as_wire(state_of(db_session, cites_nothing, anchor_repo))

    assert anchorable["state"] == DocumentFreshness.UNANCHORED.value
    assert unanchorable["state"] == DocumentFreshness.UNANCHORED.value
    assert anchorable != unanchorable, (
        "a never-anchored document that cites tracked sources is indistinguishable on the "
        "wire from one that cites none, so the only remedy in the product is withheld from "
        "the whole day-one corpus"
    )


# ==========================================================================
# AC7 as revised — which states the GATE refuses for
# ==========================================================================
#
# Specification artifact 7/8 REVISED (eb3d9e26, "R7's gate half was wrong, and
# this supersedes it") narrowed the gate's refusal set after the code below it
# was written. AC7 now reads: "The GATE refuses only for DRIFTED, SOURCE_GONE or
# DETECTOR_UNAVAILABLE, never for UNANCHORED, which no re-anchor can clear for
# the 478 latest documents citing no path."
#
# The read-path half is NOT narrowed: it still withholds a non-FRESH body for
# every state, UNANCHORED included. The two halves fail differently, which is
# the whole point — a withheld body costs the next stage a brief it can work
# without, a refused transition costs it the ability to run at all.


def _gate(session: Session, ticket, repo_root: Path):
    """`run_transition_gates` on one edge with no configured commands, so the
    only thing that can refuse is the freshness call inside it."""
    workspace = Workspace(slug="anchors", name="Anchors", repo_path=str(repo_root))
    return run_transition_gates(
        session,
        _profile(),
        workspace,
        ticket,
        from_stage="test-design",
        to_stage="implement",
        stage_def=WorkflowStageDef(key="test-design", name="Design Tests"),
    )


def test_the_gate_passes_a_chain_whose_documents_are_only_unanchored(
    db_session: Session, anchor_ticket, local_document, anchor_repo: Path, monkeypatch
):
    """AC7, the named test. `local_document` has no anchoring row, so the chain
    carries exactly one document and it is UNANCHORED — the state 1,930 of 1,930
    latest documents hold on the morning this lands. The transition must not be
    refused for it: the party a transition gate refuses is an orchestrator, which
    can re-anchor nothing, and 478 of those documents cite no path at all and so
    can never be anchored (pinned by
    `test_a_document_citing_no_path_stays_withheld_with_no_remedy_in_the_product`).
    Refusing here stops the control plane permanently rather than until a queue
    is worked.
    """
    monkeypatch.setattr(settings, "docker_capacity_enabled", False)
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(anchor_repo))
    assert state_of(db_session, local_document, anchor_repo).state is DocumentFreshness.UNANCHORED

    result = _gate(db_session, anchor_ticket, anchor_repo)

    assert result.ok, result.message


def test_an_unanchored_document_is_withheld_from_agents_while_its_chain_still_transitions(
    db_session: Session, anchor_ticket, local_document, anchor_repo: Path, monkeypatch
):
    """AC7's asymmetry, pinned in ONE test so it is read as a decision.

    Spec 7/8 REVISED asks for exactly this pairing rather than two tests nobody
    reads together: the same UNANCHORED document whose body an agent is refused
    must NOT stop that agent's stage from starting. Split across two files, the
    next change makes the halves agree with each other and silently restores
    whichever defect it picks.
    """
    monkeypatch.setattr(settings, "docker_capacity_enabled", False)
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(anchor_repo))
    assert state_of(db_session, local_document, anchor_repo).state is DocumentFreshness.UNANCHORED

    payload = json.loads(read_artifact_tool(db_session, {"artifact_id": local_document.id}))
    assert "the binding breaks" not in json.dumps(payload), payload
    assert DocumentFreshness.UNANCHORED.value in json.dumps(payload)

    assert _gate(db_session, anchor_ticket, anchor_repo).ok


@pytest.mark.parametrize(
    ("state", "gate_refuses"),
    [
        (DocumentFreshness.FRESH, False),
        (DocumentFreshness.UNANCHORED, False),
        (DocumentFreshness.DRIFTED, True),
        (DocumentFreshness.SOURCE_GONE, True),
        (DocumentFreshness.DETECTOR_UNAVAILABLE, True),
    ],
)
def test_the_gate_refusal_set_is_the_three_states_that_say_something_changed(
    db_session: Session,
    anchor_ticket,
    anchor_repo: Path,
    tmp_path: Path,
    monkeypatch,
    state: DocumentFreshness,
    gate_refuses: bool,
):
    """AC7's refusal set, over the whole closed enum rather than over UNANCHORED
    alone.

    The defect is that the gate filters on `!= FRESH`, so a fix that
    special-cases UNANCHORED and leaves the rest inverted would satisfy a
    single-state test. Every member of the enum is named here, and the three
    refusing members are the positive control that stops a blanket `return None`
    from passing. Parametrised rather than five tests so a sixth enum member
    cannot be added without a decision about which side it falls on.
    """
    monkeypatch.setattr(settings, "docker_capacity_enabled", False)
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(anchor_repo))
    document = make_document(db_session, anchor_ticket, body=LOCAL_BODY, title=f"Doc {state.value}")
    repo_root = anchor_repo

    if state is not DocumentFreshness.UNANCHORED:
        reanchor_document(db_session, document.id, repo_root=anchor_repo)
    if state is DocumentFreshness.DRIFTED:
        (anchor_repo / "server/pkg/config.py").write_text("PROVIDER = None\n", encoding="utf-8")
    elif state is DocumentFreshness.SOURCE_GONE:
        (anchor_repo / "pkg/widget.py").unlink()
    elif state is DocumentFreshness.DETECTOR_UNAVAILABLE:
        repo_root = tmp_path / "no-such-checkout"
        monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(repo_root))

    assert state_of(db_session, document, repo_root).state is state, "fixture built the wrong state"

    result = _gate(db_session, anchor_ticket, repo_root)

    assert result.ok is not gate_refuses, (
        f"the gate {'passed' if result.ok else 'refused'} a chain whose only document is "
        f"{state.value}; AC7 refuses only for drifted, source_gone and detector_unavailable: "
        f"{result.message}"
    )
