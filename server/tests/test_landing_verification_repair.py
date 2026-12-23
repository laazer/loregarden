"""A land refused by its own suite arms a repair turn, as a conflict does (lg-milestone-that-2831).

Before this, a FAILED land verification blocked the ticket for a person while a
conflict at the same moment got a turn: blob-sprite-studio-201 and -185 sat at
done on four `ruff` import-order errors one `ruff --fix` away from landing. A
refusal that is a fact about the machine (a missing tool, exit 126/127) still
goes to a person: no agent can install a toolchain.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from loregarden.agents.registry import REPAIR_AGENT_ID
from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    DockerFootprint,
    GateOutcome,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.services.land_verification import VerifyOutcome, run_verify_command
from loregarden.services.landing import land_before_done
from loregarden.services.landing_refused import latest_receipt_verdict
from loregarden.services.landing_repair_invariant import (
    FIXABLE_LAND_FAILURES_GET_A_REPAIR_TURN,
    unrouted_land_failures,
)
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.target_branch import resolve_target_branch
from loregarden.services.workflow_state import parse_stage_map
from sqlmodel import Session, col, select
from tests.factories import make_agent_run, make_orchestration_run
from tests.history_helpers import decision_kinds
from tests.worktree_helpers import at_terminal_stage, blocking_text, commit_on, git, make_repo

#: Fails the way a linter does: exit 1, its findings last.
LINT_FAILURE = (
    'python3 -c \'import sys; print("I001 [*] Import block is un-sorted"); '
    'print("Found 4 errors."); sys.exit(1)\''
)
#: The shell's "command not found", passed out by a script whose tool is missing.
TOOL_MISSING = "sh -c 'exit 127'"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="landrepair", name="landrepair", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="milestone")
def milestone_fixture(session, workspace):
    ms = Ticket(
        external_id="lg-ms-2831",
        workspace_id=workspace.id,
        title="Milestone",
        work_item_type=WorkItemType.MILESTONE,
    )
    session.add(ms)
    session.commit()
    session.refresh(ms)
    return ms


def _ticket(session, workspace, repo, milestone, *, command: str, **automation) -> Ticket:
    """A ticket at its terminal stage with work to land and `command` as its land suite.

    Built in fixtures' callers before any assertion, so a broken setup fails on
    its own line rather than reading as a routing verdict.
    """
    ticket = Ticket(
        external_id=f"lg-lr-{uuid4().hex[:6]}",
        workspace_id=workspace.id,
        title="Lands on a refused suite",
        branch=f"loregarden/lr-{uuid4().hex[:6]}",
        parent_ticket_id=milestone.id,
        state=TicketState.IN_PROGRESS,
        git_automation_json=json.dumps({"land_verify_commands": [command], **automation}),
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    target = resolve_target_branch(session, ticket, workspace, repo_root=Path(repo))
    git(repo, "branch", ticket.branch, target)
    commit_on(Path(repo), ticket.branch, "work.py", "import sys\nimport os\n")
    at_terminal_stage(session, ticket)
    return ticket


def _land(session, ticket):
    """Land from inside a RUNNING orchestration, as the loop does, then end it."""
    live = make_orchestration_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code=f"ORCH-{uuid4().hex[:8]}",
    )
    live.status = OrchestrationRunStatus.RUNNING
    session.add(live)
    session.commit()
    instance, stages = OrchestrationService(session)._resolve_stages(ticket)
    derived = land_before_done(
        session, ticket, instance, stages, stage_key=ticket.workflow_stage_key
    )
    live.status = OrchestrationRunStatus.SUCCEEDED
    session.add(live)
    session.commit()
    session.refresh(ticket)
    return derived, parse_stage_map(instance, stages)[ticket.workflow_stage_key]


def _receipt_count(session, ticket) -> int:
    return len(
        session.exec(
            select(Artifact.id).where(
                Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.LAND_VERIFICATION
            )
        ).all()
    )


def test_a_failed_verification_arms_a_repair_turn_instead_of_blocking(
    session, workspace, repo, milestone
):
    ticket = _ticket(session, workspace, repo, milestone, command=LINT_FAILURE)

    derived, status = _land(session, ticket)

    assert derived is False, "the ticket must not reach done with its work unlanded"
    assert ticket.state is not TicketState.BLOCKED, ticket.blocking_issues
    assert (ticket.next_agent, status) == (REPAIR_AGENT_ID, StageStatus.PENDING)
    assert LINT_FAILURE in ticket.blocking_issues, "the brief names the command that failed"
    assert "Found 4 errors." in ticket.blocking_issues, "the brief carries the output's tail"
    assert "resolve the conflicts" not in ticket.blocking_issues, "not the merge brief"
    assert "dispatched_landing_resolver" in decision_kinds(session, ticket.id)


def test_spent_attempts_block_for_a_person(session, workspace, repo, milestone):
    ticket = _ticket(
        session, workspace, repo, milestone, command=LINT_FAILURE, max_conflict_resolve_attempts=0
    )

    derived, status = _land(session, ticket)

    assert (derived, ticket.state, status) == (False, TicketState.BLOCKED, StageStatus.BLOCKED)
    assert ticket.next_agent != REPAIR_AGENT_ID
    assert "the tests failed" in blocking_text(session, ticket)


def test_auto_resolve_off_blocks_for_a_person(session, workspace, repo, milestone):
    ticket = _ticket(
        session, workspace, repo, milestone, command=LINT_FAILURE, auto_resolve_conflicts=False
    )

    _land(session, ticket)

    assert (ticket.state, ticket.next_agent) == (TicketState.BLOCKED, "")


def test_a_missing_tool_is_unavailable_and_arms_no_repair(session, workspace, repo, milestone):
    ticket = _ticket(session, workspace, repo, milestone, command=TOOL_MISSING)

    _land(session, ticket)

    assert ticket.state is TicketState.BLOCKED
    assert ticket.next_agent != REPAIR_AGENT_ID, "no agent can install a toolchain"
    assert "the tests never ran" in blocking_text(session, ticket)


@pytest.mark.parametrize("code", [126, 127])
def test_shell_could_not_run_statuses_are_unavailable(tmp_path, code):
    outcome = run_verify_command(f"sh -c 'exit {code}'", tmp_path, footprint=DockerFootprint.NONE)

    assert (outcome.outcome, outcome.exit_code) == (GateOutcome.UNAVAILABLE, code)
    assert not outcome.agent_fixable


def test_an_ordinary_failure_stays_failed_and_fixable(tmp_path):
    outcome = run_verify_command("sh -c 'exit 1'", tmp_path, footprint=DockerFootprint.NONE)

    assert outcome.outcome is GateOutcome.FAILED and outcome.agent_fixable


def test_a_legacy_failed_receipt_for_a_missing_tool_is_not_fixable():
    """Receipts written before 126/127 were classified say FAILED; a retry at
    unchanged tips replays one, so the exit code decides too."""
    legacy = VerifyOutcome(ok=False, outcome=GateOutcome.FAILED, exit_code=127)

    assert not legacy.agent_fixable


def test_a_retry_at_refused_tips_arms_the_turn_without_rerunning_the_suite(
    session, workspace, repo, milestone
):
    ticket = _ticket(
        session, workspace, repo, milestone, command=LINT_FAILURE, auto_resolve_conflicts=False
    )
    _land(session, ticket)
    assert ticket.state is TicketState.BLOCKED
    ran = _receipt_count(session, ticket)

    # A person turns auto-resolve on and requeues; nothing moved either tip.
    ticket.git_automation_json = json.dumps({"land_verify_commands": [LINT_FAILURE]})
    ticket.state = TicketState.IN_PROGRESS
    session.add(ticket)
    session.commit()
    at_terminal_stage(session, ticket)
    _land(session, ticket)

    assert _receipt_count(session, ticket) == ran, "the standing refusal answers; no rerun"
    assert ticket.next_agent == REPAIR_AGENT_ID, ticket.blocking_issues
    assert "Found 4 errors." in ticket.blocking_issues, "briefed from the standing receipt"


def test_the_invariant_finds_a_fixable_failure_left_blocked(session, workspace, repo, milestone):
    ticket = _ticket(
        session, workspace, repo, milestone, command=LINT_FAILURE, auto_resolve_conflicts=False
    )
    _land(session, ticket)
    assert unrouted_land_failures(session) == [], "auto-resolve off: a person's, legitimately"

    # The state the guard makes unreachable: blocked, fixable, attempts left.
    ticket.git_automation_json = json.dumps({"land_verify_commands": [LINT_FAILURE]})
    session.add(ticket)
    session.commit()

    assert [t.id for t in unrouted_land_failures(session)] == [ticket.id]
    assert FIXABLE_LAND_FAILURES_GET_A_REPAIR_TURN.detect(session)[0].ticket_id == ticket.id


@pytest.fixture(name="blocked_after_its_turn")
def blocked_after_its_turn_fixture(session, workspace, repo, milestone):
    """A fixable refusal left blocked, with attempts left: the detector's state.

    Built here, not in the test body, so broken setup fails as setup.
    """
    ticket = _ticket(
        session, workspace, repo, milestone, command=LINT_FAILURE, auto_resolve_conflicts=False
    )
    _land(session, ticket)
    ticket.git_automation_json = json.dumps({"land_verify_commands": [LINT_FAILURE]})
    session.add(ticket)
    session.commit()
    assert [t.id for t in unrouted_land_failures(session)] == [ticket.id], "setup"
    return ticket


def test_a_repair_turn_that_took_the_refusal_and_reported_blocked_is_not_unrouted(
    session, blocked_after_its_turn
):
    """lg-carry-product-3360 and 11 more in December: the turn was armed, ran on
    the newest receipt, and its agent reported blocked (ENOSPC, a flake, a
    failure already on the target). One turn spent of two is not "none armed"."""
    ticket = blocked_after_its_turn
    make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code=f"run-repair-{uuid4().hex[:6]}",
        stage_key=ticket.workflow_stage_key,
        agent_id=REPAIR_AGENT_ID,
        status=RunStatus.SUCCEEDED,
    )

    assert unrouted_land_failures(session) == []

    # A landing that fails again writes a newer receipt: that refusal has had no turn.
    receipt = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.LAND_VERIFICATION)
        .order_by(col(Artifact.created_at).desc())
    ).first()
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.LAND_VERIFICATION,
            title=receipt.title,
            content_json=receipt.content_json,
            created_at=receipt.created_at + timedelta(hours=1),
        )
    )
    session.commit()

    assert [t.id for t in unrouted_land_failures(session)] == [ticket.id]


def test_the_invariant_ignores_a_missing_tool(session, workspace, repo, milestone):
    _land(session, _ticket(session, workspace, repo, milestone, command=TOOL_MISSING))

    assert unrouted_land_failures(session) == []


# --- the uncommitted refusal is not a land verification (lg-milestone-that-3250) ---------


def _own_tree(session, workspace, ticket) -> Path:
    """The ticket's own worktree, which is what makes `uncommitted_at_landing` judge it.

    A ticket with no tree of its own runs in the shared checkout, where whose
    dirt it is cannot be told, so the refusal under test never fires there.
    """
    from loregarden.models.domain import AgentRun, RunStatus
    from loregarden.services.tickets.ticket_worktree import resolve_execution_root

    run = AgentRun(
        run_code=f"r-{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        status=RunStatus.SUCCEEDED,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return resolve_execution_root(session, run, ticket, workspace)


def _requeue(session, ticket) -> None:
    """What clearing a person's block is: a requeue back to the terminal stage."""
    ticket.state = TicketState.IN_PROGRESS
    session.add(ticket)
    session.commit()
    at_terminal_stage(session, ticket)


def test_an_uncommitted_block_is_not_read_as_an_unrouted_land_failure(
    session, workspace, repo, milestone
):
    """lg-code-knowledge-1335: `invariant_reentered`, eight times, with no repair armed.

    `unrouted_land_failures` infers the CAUSE of a block from the ticket's
    NEWEST `land_verification` receipt. The uncommitted refusal is not a
    landing, so it writes none (`landing_state.land`), and
    the newest receipt was a previous attempt's FAILED agent-fixable one — so
    the detector fired on every tick for a block no repair turn could take.

    Driven through the real land, the real recorder and a real block: a
    hand-written receipt row or a hand-built block bypasses the writer's own
    read and passes under the defect. The first half asserts the detector was
    firing before the tree went dirty, so this cannot be met by disarming it.
    """
    # Imported here, not at module scope: until criterion 8 lands, the marker
    # does not exist, and a missing name at the top of the file stops this
    # module's eleven other tests from being collected at all.
    from loregarden.services.landing_uncommitted import UNCOMMITTED_REFUSAL_MARKER

    ticket = _ticket(
        session, workspace, repo, milestone, command=LINT_FAILURE, auto_resolve_conflicts=False
    )
    tree = _own_tree(session, workspace, ticket)
    _land(session, ticket)
    assert ticket.state is TicketState.BLOCKED, ticket.blocking_issues
    receipts = _receipt_count(session, ticket)
    assert receipts, "fixture: the failed verification recorded no receipt"

    # A person turns auto-resolve on: the state the invariant is meant to find.
    ticket.git_automation_json = json.dumps({"land_verify_commands": [LINT_FAILURE]})
    session.add(ticket)
    session.commit()
    assert [t.id for t in unrouted_land_failures(session)] == [ticket.id], (
        "the detector no longer fires on the state it exists for"
    )

    # Requeued, and this time the landing is refused for uncommitted work.
    _requeue(session, ticket)
    (tree / "service.py").write_text("VALUE = 2  # never committed\n")
    git(tree, "add", "service.py")
    _land(session, ticket)

    assert ticket.state is TicketState.BLOCKED, ticket.blocking_issues
    assert UNCOMMITTED_REFUSAL_MARKER in blocking_text(session, ticket), (
        "fixture: the block is not the uncommitted refusal, so this asserts nothing"
    )
    assert _receipt_count(session, ticket) == receipts, (
        "the uncommitted refusal is not a landing and must write no receipt"
    )
    verdict = latest_receipt_verdict(session, ticket)
    assert verdict is not None and verdict.agent_fixable, (
        "fixture: the newest receipt must still be the stale agent-fixable one"
    )

    assert unrouted_land_failures(session) == []
    assert FIXABLE_LAND_FAILURES_GET_A_REPAIR_TURN.detect(session) == []


def test_the_marker_is_the_sentence_the_refusal_itself_writes():
    """One spelling, used by both halves, so the two cannot drift.

    The detector recognises the refusal through a constant `landing_uncommitted`
    exports and `describe_uncommitted` itself builds its sentence from. A second
    copy of the words in the detector is a second rule, and it goes stale the
    first time the sentence is reworded — which nothing would catch.
    """
    from loregarden.services.landing_uncommitted import (
        UNCOMMITTED_REFUSAL_MARKER,
        describe_uncommitted,
    )

    sentence = describe_uncommitted(("service.py", "other.py"), "/trees/lg-1")

    assert UNCOMMITTED_REFUSAL_MARKER in sentence
    assert UNCOMMITTED_REFUSAL_MARKER.strip(), "an empty marker matches every block there is"
    assert UNCOMMITTED_REFUSAL_MARKER in describe_uncommitted(("one.py",), "/trees/lg-2"), (
        "the marker must not depend on the paths or the count"
    )


def test_a_rewritten_fix_coverage_record_clears_the_standing_refusal(
    session, workspace, repo, milestone
):
    """A refusal keyed on tips alone outlived the record that caused it.

    "PR fix coverage" is built from the ticket's fix-coverage record, not from
    the candidate tree, so correcting a prevention test name is the whole fix
    and moves no tip. Before the guard the refusal stood anyway, and the only
    advice `land_ticket` could give was to commit to a branch already right.

    A bug, because only a bug's landing reads the record (`ticket_fix_section`):
    a refusal is cleared by an input its verification read, not by any write
    near it.
    """
    ticket = _ticket(
        session, workspace, repo, milestone, command=LINT_FAILURE, auto_resolve_conflicts=False
    )
    ticket.work_item_type = WorkItemType.BUG
    session.add(ticket)
    session.commit()
    _land(session, ticket)
    assert ticket.state is TicketState.BLOCKED
    ran = _receipt_count(session, ticket)

    receipt_at = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.LAND_VERIFICATION)
        .order_by(col(Artifact.created_at).desc())
        .limit(1)
    ).first()
    assert receipt_at is not None, "the refusal filed a receipt to stand on"

    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.FIX_COVERAGE,
            title="Fix coverage",
            content_json=json.dumps({"prevention": "server/tests/test_x.py::test_real"}),
            created_at=receipt_at.created_at + timedelta(seconds=1),
        )
    )
    ticket.state = TicketState.IN_PROGRESS
    session.add(ticket)
    session.commit()
    at_terminal_stage(session, ticket)
    _land(session, ticket)

    assert _receipt_count(session, ticket) == ran + 1, (
        "the rewritten record earns another attempt, as a new commit would"
    )
