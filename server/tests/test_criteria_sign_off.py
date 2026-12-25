"""A ticket's gate signs itself off on its criteria check, and only then.

The check runs for real (`test_criterion_gate`'s throwaway checkout), so the
commit it records is a real HEAD, and moving HEAD is a real commit. Only the
child pytest each criterion's rerun spawns is replaced by its passing verdict:
every test here names the one passing test or a test no command runs, and
`test_criterion_gate` owns what a real rerun answers.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.db.started_brick_children_guard import scope_control_refinement
from loregarden.models.domain import (
    Approval,
    ApprovalStatus,
    ExitActionRequirementKind,
    GateOutcome,
    OperatorJudgmentRequirement,
    OrchestratorDecision,
    RunStatus,
    Ticket,
    WorkflowExitAction,
    WorkflowStageDef,
    WorkItemType,
)
from loregarden.services.auto_decisions import auto_decisions_under
from loregarden.services.autopilot_sign_off import (
    LEGACY_SIGN_OFF_KEY,
    TEMPLATE_SIGN_OFF_KEY,
    GateSignerKind,
    signer_for_gate,
)
from loregarden.services.criteria_sign_off import (
    RESOLVED_BY_CRITERIA,
    criteria_basis,
    latest_criteria_check,
)
from loregarden.services.criterion_gate import check_criteria_if_due
from loregarden.services.criterion_gate_stages import gate_of
from loregarden.services.gates.gate_approvals import (
    build_gate_impact,
    create_workflow_gate_approval,
)
from loregarden.services.land_verification import VerifyOutcome
from loregarden.services.named_tests import unrerun_lines, unrerun_note
from loregarden.services.orchestration_profile import GatesConfig, OrchestrationProfile
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.subtree_auto_run import resolve_gate_if_permitted
from loregarden.services.workflow_service import resolve_ticket_stages
from sqlmodel import Session
from tests.factories import make_agent_run, make_workspace_ticket
from tests.test_criterion_gate import (  # noqa: F401 — fixtures used by name
    CRITERIA,
    _decisions,
    _met,
    _orch_run,
    _profile,
    checkout_fixture,
    env_fixture,
    ticket_fixture,
)

PASSING = "server/tests/test_arms.py::test_reads_width"

LEGACY_SIGN_OFF = WorkflowExitAction(
    key=LEGACY_SIGN_OFF_KEY,
    label="Approve Gate completion",
    requirement=OperatorJudgmentRequirement(
        kind=ExitActionRequirementKind.OPERATOR_JUDGMENT, decision_prompt="Approve?"
    ),
)

#: The product-TDD template's Quality Gate action (`versions/product_tdd_template`).
TEMPLATE_SIGN_OFF = LEGACY_SIGN_OFF.model_copy(update={"key": TEMPLATE_SIGN_OFF_KEY})


@pytest.fixture(autouse=True)
def _reruns_pass():
    passed = VerifyOutcome(ok=True, outcome=GateOutcome.PASSED)
    with patch("loregarden.services.named_tests.run_verify_command", return_value=passed):
        yield


@pytest.fixture(name="head")
def head_fixture(env, checkout: Path):  # noqa: ARG001 — env points the check at the checkout
    """Point the ticket's HEAD (`evidence.resolve_head_sha`) at the same checkout."""
    with patch("loregarden.services.evidence.resolve_ticket_root", return_value=checkout):
        yield checkout


def _gate_stage(
    session: Session, ticket: Ticket, action: WorkflowExitAction = LEGACY_SIGN_OFF
) -> WorkflowStageDef:
    _, stages = resolve_ticket_stages(session, ticket)
    return gate_of(stages).model_copy(
        update={"exit_actions_enabled": True, "exit_actions": [action]}
    )


def _checked(session: Session, ticket: Ticket) -> None:
    """Every criterion settled by a passing test, and the check before the gate passed."""
    for criterion in CRITERIA:
        _met(session, ticket, criterion, PASSING)
    assert not check_criteria_if_due(session, _orch_run(session, ticket), ticket)
    assert any(
        OrchestratorDecision.CRITERIA_CHECKED.value in p for p in _decisions(session, ticket)
    )


def _gatekeeper_passed_and_asked(
    session: Session, ticket: Ticket, action: WorkflowExitAction = LEGACY_SIGN_OFF
) -> Approval:
    """The gatekeeper's run succeeded and its legacy sign-off raised the gate, as run completion does."""
    stage = _gate_stage(session, ticket, action)
    make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code=f"gk-{ticket.external_id}",
        agent_id="gatekeeper",
        stage_key=stage.key,
        status=RunStatus.SUCCEEDED,
    )
    approval = create_workflow_gate_approval(
        session, ticket, stage.key, stage.name, stage_def=stage
    )
    assert approval is not None
    return approval


def _commit(checkout: Path) -> None:
    (checkout / "server" / "later.py").write_text("x = 1\n")
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "PATH": "/usr/bin:/bin",
    }
    for args in (["add", "."], ["commit", "-q", "-m", "later"]):
        subprocess.run(["git", *args], cwd=checkout, check=True, env=env)


def test_the_gate_signs_itself_off_on_a_passed_criteria_check(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    _checked(db_session, ticket)
    approval = _gatekeeper_passed_and_asked(db_session, ticket)

    signer = signer_for_gate(db_session, ticket, None, approval)
    assert signer is not None and signer.kind is GateSignerKind.CRITERIA_CHECKED

    stage = _gate_stage(db_session, ticket)
    assert resolve_gate_if_permitted(
        db_session, ticket, _orch_run(db_session, ticket), stage, auto_approve=False
    )
    db_session.refresh(approval)
    assert approval.status == ApprovalStatus.APPROVED
    assert approval.resolved_by == RESOLVED_BY_CRITERIA
    signed = [
        p
        for p in _decisions(db_session, ticket)
        if OrchestratorDecision.SIGNED_OFF_ON_CRITERIA.value in p
    ]
    assert len(signed) == 1 and approval.id in signed[0]


def test_the_product_templates_sign_off_is_signed_on_the_same_check(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    """`operator-sign-off` asks what `legacy-stage-sign-off` asks, so it gets the same answer.

    Keyed on the legacy spelling alone, every loremaker Quality Gate waited for
    a person after its criteria check had answered for it.
    """
    _checked(db_session, ticket)
    approval = _gatekeeper_passed_and_asked(db_session, ticket, TEMPLATE_SIGN_OFF)

    signer = signer_for_gate(db_session, ticket, None, approval)
    assert signer is not None and signer.kind is GateSignerKind.CRITERIA_CHECKED


@pytest.mark.parametrize(
    "action",
    [TEMPLATE_SIGN_OFF, LEGACY_SIGN_OFF.model_copy(update={"key": "ship-it-question"})],
    ids=["template-sign-off-unchecked", "any-other-judgment"],
)
def test_without_a_check_or_under_another_key_the_gate_is_a_persons(
    db_session: Session, ticket: Ticket, head: Path, action: WorkflowExitAction
) -> None:
    """The template key earns the legacy key's answer, not a blanket one."""
    if action.key != TEMPLATE_SIGN_OFF_KEY:
        _checked(db_session, ticket)
    approval = _gatekeeper_passed_and_asked(db_session, ticket, action)

    assert signer_for_gate(db_session, ticket, None, approval) is None


def test_a_signed_gate_is_in_the_trees_digest(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    _checked(db_session, ticket)
    _gatekeeper_passed_and_asked(db_session, ticket)
    resolve_gate_if_permitted(
        db_session,
        ticket,
        _orch_run(db_session, ticket),
        _gate_stage(db_session, ticket),
        auto_approve=False,
    )
    milestone = db_session.get(Ticket, ticket.parent_ticket_id)
    digest = auto_decisions_under(db_session, milestone)
    assert [(v.external_id, v.decision) for v in digest] == [
        (ticket.external_id, OrchestratorDecision.SIGNED_OFF_ON_CRITERIA)
    ]


def test_the_gate_waits_for_a_person_without_a_criteria_check(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    approval = _gatekeeper_passed_and_asked(db_session, ticket)

    assert signer_for_gate(db_session, ticket, None, approval) is None
    assert not resolve_gate_if_permitted(
        db_session,
        ticket,
        _orch_run(db_session, ticket),
        _gate_stage(db_session, ticket),
        auto_approve=False,
    )
    db_session.refresh(approval)
    assert approval.status == ApprovalStatus.PENDING


def test_a_commit_after_the_check_hands_the_gate_back_to_a_person(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    _checked(db_session, ticket)
    _commit(head)
    approval = _gatekeeper_passed_and_asked(db_session, ticket)

    assert signer_for_gate(db_session, ticket, None, approval) is None


@pytest.mark.parametrize(
    "decision",
    [OrchestratorDecision.SPLIT_CRITERIA, OrchestratorDecision.DEFERRED_UNDECIDED_FINDINGS],
)
def test_a_decision_taken_in_a_persons_place_keeps_the_gate_and_is_named_on_it(
    db_session: Session, ticket: Ticket, head: Path, decision: OrchestratorDecision
) -> None:
    # The child models a criterion split's output, so it is built through the
    # same seam the split uses: `started_brick_children_guard` refuses an
    # ordinary writer adding a child to a ticket whose stages have run
    # (lg-work-model-2853 AC4), and scope control is the sanctioned exception.
    # The admission names the parent it is for, exactly as
    # `criterion_split_creator` does — it admits that brick's own children and
    # leaves every other parent write in the flush judged.
    child = make_workspace_ticket(db_session, "cg-child")
    child.work_item_type = WorkItemType.TASK
    child.parent_ticket_id = ticket.id
    db_session.add(child)
    with scope_control_refinement(ticket.id):
        db_session.commit()
    record_orchestrator_decision(
        db_session, child, decision=decision, stage_key="verify", reason="moved AC9 to a sibling"
    )
    db_session.commit()
    _checked(db_session, ticket)
    approval = _gatekeeper_passed_and_asked(db_session, ticket)

    assert signer_for_gate(db_session, ticket, None, approval) is None
    assert f"{child.external_id}: moved AC9 to a sibling" in approval.impact


def test_a_workspace_can_keep_its_gates_a_persons(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    _checked(db_session, ticket)
    approval = _gatekeeper_passed_and_asked(db_session, ticket)
    off = OrchestrationProfile(
        slug="t", name="t", gates=GatesConfig(sign_off_when_criteria_checked=False)
    )
    with patch(
        "loregarden.services.criteria_sign_off.resolve_orchestration_profile", return_value=off
    ):
        assert signer_for_gate(db_session, ticket, None, approval) is None


def test_only_the_gate_the_criteria_were_checked_before_signs_itself(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    _checked(db_session, ticket)
    _, stages = resolve_ticket_stages(db_session, ticket)
    review = next(s for s in stages if s.key == "review").model_copy(
        update={"exit_actions_enabled": True, "exit_actions": [LEGACY_SIGN_OFF]}
    )
    approval = create_workflow_gate_approval(
        db_session, ticket, review.key, review.name, stage_def=review
    )

    signer = signer_for_gate(db_session, ticket, None, approval)
    # The review lanes' own sign-off is the gate policy's, not the criteria check's.
    assert signer is not None and signer.kind is GateSignerKind.GATE_POLICY


# --- The unrerun gap on the surfaces a person reads (AC6, AC8, AC10, AC11) ---

#: Both criteria are settled on tests in one file, and nothing reruns them.
UNRERUN_IDS = [PASSING, PASSING]
UNRERUN_NOTE = unrerun_note(UNRERUN_IDS)
UNRERUN_LINES = unrerun_lines(UNRERUN_IDS)

#: `client/src/utils/approvalCriteria.ts` CRITERIA_HEADING, as the server sees it.
CRITERIA_HEADING = re.compile(r"^\s*#{0,6}\s*\**acceptance criteria\**\s*:?\s*$", re.I | re.M)


def _impact_without_criteria(impact: str) -> str:
    """`impactWithoutCriteria`, which is what the Approvals tab renders.

    Mirrored here rather than asserted through the client because the fix is
    server-side: a block the server appends after the criteria heading is
    invisible on exactly the surface this report is for (ApprovalRow.tsx:43).
    """
    match = CRITERIA_HEADING.search(impact)
    return impact if match is None else impact[: match.start()].rstrip()


def _checked_with_nothing_rerun(session: Session, ticket: Ticket, env) -> None:
    """Every criterion met by a test that exists and that no configured command runs."""
    env.return_value = _profile([])
    _checked(session, ticket)
    basis = latest_criteria_check(
        session, ticket, gate_of(resolve_ticket_stages(session, ticket)[1]).key
    )
    assert basis is not None and basis.not_rerun_ids == UNRERUN_IDS


def test_the_cut_point_helper_matches_the_client(db_session: Session) -> None:
    """The mirror above is only worth asserting against if it cuts where the client cuts."""
    assert _impact_without_criteria("a\n\nAcceptance criteria:\n- one") == "a"
    assert _impact_without_criteria("a\n\nb") == "a\n\nb"


def test_the_gate_card_names_the_unrerun_files_before_the_criteria_heading(
    db_session: Session, ticket: Ticket, head: Path, env
) -> None:
    """AC4/AC6/AC8: the block is on the card, in a bulleted list, above the cut point."""
    _checked_with_nothing_rerun(db_session, ticket, env)
    stage = _gate_stage(db_session, ticket)

    impact = build_gate_impact(db_session, ticket, stage.name, stage_key=stage.key)

    assert f"\n\n{UNRERUN_NOTE}\n\n" + "\n".join(UNRERUN_LINES) in impact
    assert "Acceptance criteria:" in impact
    assert impact.index(UNRERUN_NOTE) < impact.index("Acceptance criteria:")
    # The Approvals tab is the surface the operator signs from, and it cuts here.
    assert UNRERUN_NOTE in _impact_without_criteria(impact)
    assert UNRERUN_LINES[0] in _impact_without_criteria(impact)
    # The description line stays above the block.
    assert impact.index(ticket.title) < impact.index(UNRERUN_NOTE)


def test_the_gate_card_reads_the_check_directly_and_not_through_criteria_basis(
    db_session: Session, ticket: Ticket, head: Path, env
) -> None:
    """AC6: the card must show the gap in exactly the cases a person signs.

    `criteria_basis` returns None when something was decided in a person's
    place — which is when the gate IS a person's — so reading the gap through
    it would hide the list on every card that needs it.
    """
    child = make_workspace_ticket(db_session, "cg-held")
    child.work_item_type = WorkItemType.TASK
    child.parent_ticket_id = ticket.id
    db_session.add(child)
    with scope_control_refinement(ticket.id):
        db_session.commit()
    record_orchestrator_decision(
        db_session,
        child,
        decision=OrchestratorDecision.SPLIT_CRITERIA,
        stage_key="verify",
        reason="moved AC9 to a sibling",
    )
    db_session.commit()
    _checked_with_nothing_rerun(db_session, ticket, env)

    approval = _gatekeeper_passed_and_asked(db_session, ticket)

    assert signer_for_gate(db_session, ticket, None, approval) is None
    assert criteria_basis(db_session, ticket, approval) is None
    assert UNRERUN_NOTE in approval.impact
    assert UNRERUN_LINES[0] in approval.impact
    # AC8's other half: the held-gate note is the same defect in the other block.
    held = f"{child.external_id}: moved AC9 to a sibling"
    tab = _impact_without_criteria(approval.impact)
    assert held in tab
    assert UNRERUN_NOTE in tab
    assert approval.impact.index(held) < approval.impact.index("Acceptance criteria:")


def test_the_gate_card_says_nothing_when_nothing_was_left_unrerun(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    """AC11: no heading, no empty list, no "0 files" — the card is byte-identical.

    Both impacts are built at the same settlement state, so the only difference
    between them is the criteria check having run with an empty `not_rerun`.
    """
    for criterion in CRITERIA:
        _met(db_session, ticket, criterion, PASSING)
    stage = _gate_stage(db_session, ticket)
    before = build_gate_impact(db_session, ticket, stage.name, stage_key=stage.key)

    assert not check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)
    after = build_gate_impact(db_session, ticket, stage.name, stage_key=stage.key)

    assert after == before
    assert "only checked to exist" not in after
    assert "0 files" not in after and "0 tests" not in after


def test_a_gate_stage_with_no_criteria_check_shows_no_block(
    db_session: Session, ticket: Ticket, head: Path, env
) -> None:
    """AC11: a plan sign-off has no CRITERIA_CHECKED decision of its own; it gets no block."""
    _checked_with_nothing_rerun(db_session, ticket, env)
    _, stages = resolve_ticket_stages(db_session, ticket)
    review = next(s for s in stages if s.key == "review")

    impact = build_gate_impact(db_session, ticket, review.name, stage_key=review.key)

    assert "only checked to exist" not in impact
    assert UNRERUN_LINES[0] not in impact


def test_the_sign_off_reason_names_the_file_count_too(
    db_session: Session, ticket: Ticket, head: Path, env
) -> None:
    """AC10: the inbox's history of a self-signed gate never shows a bare test count."""
    _checked_with_nothing_rerun(db_session, ticket, env)
    _gatekeeper_passed_and_asked(db_session, ticket)

    assert resolve_gate_if_permitted(
        db_session,
        ticket,
        _orch_run(db_session, ticket),
        _gate_stage(db_session, ticket),
        auto_approve=False,
    )

    signed = next(
        p
        for p in _decisions(db_session, ticket)
        if OrchestratorDecision.SIGNED_OFF_ON_CRITERIA.value in p
    )
    reason = json.loads(signed)["reason"]
    assert "(0 tests rerun, 2 across 1 file only checked to exist)" in reason
    assert "2 only checked to exist" not in reason


def test_the_sign_off_reason_adds_no_suffix_when_everything_was_rerun(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    """AC11: the suffix is "", as today."""
    _checked(db_session, ticket)
    _gatekeeper_passed_and_asked(db_session, ticket)
    resolve_gate_if_permitted(
        db_session,
        ticket,
        _orch_run(db_session, ticket),
        _gate_stage(db_session, ticket),
        auto_approve=False,
    )

    signed = next(
        p
        for p in _decisions(db_session, ticket)
        if OrchestratorDecision.SIGNED_OFF_ON_CRITERIA.value in p
    )
    reason = json.loads(signed)["reason"]
    assert "(1 tests rerun), and nothing" in reason
    assert "only checked to exist" not in reason


def test_the_basis_carries_the_ids_not_a_count(
    db_session: Session, ticket: Ticket, head: Path, env
) -> None:
    """AC10: `CriteriaBasis.not_rerun_ids` is the list; a count cannot name a file."""
    _checked_with_nothing_rerun(db_session, ticket, env)
    stage = _gate_stage(db_session, ticket)

    basis = latest_criteria_check(db_session, ticket, stage.key)

    assert basis is not None
    assert basis.not_rerun_ids == UNRERUN_IDS
    assert not hasattr(basis, "not_rerun")
    assert basis.rerun == 0


def test_a_commit_after_the_check_still_shows_the_unrerun_files_on_the_card(
    db_session: Session, ticket: Ticket, head: Path, env
) -> None:
    """AC6: commit drift is one of the cases `criteria_basis` returns None for, and it is a person's.

    Reading the gap through `criteria_basis` would hide the list on exactly the
    cards a person signs.
    """
    _checked_with_nothing_rerun(db_session, ticket, env)
    _commit(head)
    stage = _gate_stage(db_session, ticket)
    approval = _gatekeeper_passed_and_asked(db_session, ticket)

    assert criteria_basis(db_session, ticket, approval) is None
    impact = build_gate_impact(db_session, ticket, stage.name, stage_key=stage.key)
    assert UNRERUN_NOTE in impact
    assert UNRERUN_NOTE in _impact_without_criteria(impact)


def test_a_workspace_that_keeps_its_gates_a_persons_still_shows_the_unrerun_files(
    db_session: Session, ticket: Ticket, head: Path, env
) -> None:
    """AC6: the third None case. The card is the only place the gap reaches that person."""
    _checked_with_nothing_rerun(db_session, ticket, env)
    stage = _gate_stage(db_session, ticket)
    off = OrchestrationProfile(
        slug="t", name="t", gates=GatesConfig(sign_off_when_criteria_checked=False)
    )

    with patch(
        "loregarden.services.criteria_sign_off.resolve_orchestration_profile", return_value=off
    ):
        impact = build_gate_impact(db_session, ticket, stage.name, stage_key=stage.key)

    assert UNRERUN_NOTE in impact


def test_the_sign_off_reason_pluralizes_the_file_count(
    db_session: Session, ticket: Ticket, head: Path, env, checkout: Path
) -> None:
    """AC10: the suffix builds its own `file`/`files` word, so both branches need a test."""
    env.return_value = _profile([])
    (checkout / "server" / "tests" / "test_legs.py").write_text("def test_strides():\n    pass\n")
    _met(db_session, ticket, CRITERIA[0], PASSING)
    _met(db_session, ticket, CRITERIA[1], "server/tests/test_legs.py::test_strides")
    assert not check_criteria_if_due(db_session, _orch_run(db_session, ticket), ticket)
    _gatekeeper_passed_and_asked(db_session, ticket)

    assert resolve_gate_if_permitted(
        db_session,
        ticket,
        _orch_run(db_session, ticket),
        _gate_stage(db_session, ticket),
        auto_approve=False,
    )

    signed = next(
        p
        for p in _decisions(db_session, ticket)
        if OrchestratorDecision.SIGNED_OFF_ON_CRITERIA.value in p
    )
    assert "(0 tests rerun, 2 across 2 files only checked to exist)" in json.loads(signed)["reason"]
