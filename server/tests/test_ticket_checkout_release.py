"""A closed ticket's unlanded checkout, removable through one MCP tool.

lg-carry-product-3031. Three things are pinned here, and the module is new
because `test_worktree_lifecycle.py` is 2356 lines against
`MAX_TEST_FILE_LINES=2500`:

* **C1** — the operation removes the checkout of a ticket in
  `CLOSED_TICKET_STATES` whose branch never landed, and answers *removed*,
  *refused with a reason* and *nothing attempted* apart.
* **C2** — which premises it keeps (every one that can LOSE something) and
  which it drops (the receipt and `NOTHING_COMMITTED`); `discard_uncommitted`
  as the only way past the work-losing ones, denied to an orchestrated caller
  in both spellings; and `release_ticket_worktree`'s flattened bool replaced
  by a result with no truth value.
* **C3** — `worktrees.unresolved_reason` and `parked_at` reaching the branch
  triage snapshot, read back from a refusal an EARLIER, DIFFERENT call wrote.

The contract these tests define, for the implementer:

``worktree_lifecycle`` gains ``ReleaseAnswer`` (REMOVED | REFUSED | PARKED |
NOT_ATTEMPTED), ``NotAttempted`` (ticket_not_closed | workspace_gone |
no_active_checkout | live_run_holds_it) and the frozen ``TicketRelease``
carrying ``answer``, ``keep_reason``, ``detail``, ``parked_path`` and
``not_attempted``; ``_chat_keep_reason`` is promoted to the public
``discarded_work_keep_reason`` with its body unchanged, used by BOTH
``release_chat_worktree`` and the new operation.
``OperationId.TICKET_CHECKOUT_RELEASE`` is exposed as
``McpTool.RELEASE_TICKET_CHECKOUT`` and answers the payload
``_release_tool`` reads below.
"""

from __future__ import annotations

import logging
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.executors.tool_auto_approve import reject_orchestrated_argument_denial
from loregarden.mcp.tool_ids import (
    ORCHESTRATED_DENIAL_REASONS,
    ORCHESTRATED_DENIED_MCP_ARGUMENTS,
    McpTool,
)
from loregarden.models.domain import (
    ProcessState,
    RunStatus,
    TicketState,
    Workspace,
    Worktree,
    WorktreeState,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services import worktree_lifecycle
from loregarden.services.branch_triage_service import branch_triage_snapshot
from loregarden.services.operations import (
    Caller,
    OperationId,
    Transport,
    run_operation,
)
from loregarden.services.operations.spec import Operation
from loregarden.services.tickets.ticket_worktree import resolve_execution_root
from loregarden.services.worktree_lifecycle import (
    KeepReason,
    NotAttempted,
    ReleaseAnswer,
    TicketRelease,
    discarded_work_keep_reason,
    release_ticket_worktree,
)
from loregarden.services.worktree_premises import RemovalFailure
from sqlmodel import Session, select
from tests.repo_paths import REPO_ROOT
from tests.worktree_helpers import git, grant_receipt, make_repo, make_run
from tests.worktree_helpers import make_ticket_on_id_branch as _ticket

#: The one argument an orchestrated pipeline agent may not set on this tool.
DISCARD = "discard_uncommitted"

#: The tool as the CLI spells it, which the denial reason has to name.
TOOL = "loregarden_release_ticket_checkout"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="proj", name="proj", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _commit_in(path: Path, name: str = "work.txt") -> None:
    """One commit on the checkout's own branch: work a removal would not lose.

    The body names the checkout, so two trees committing the same filename
    still differ: a test that lands one branch onto `main` and then cuts the
    next tree from it would otherwise write bytes `main` already has, and `git
    commit` refuses an empty commit.
    """
    (path / name).write_text(f"real work in {path.name}\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "work")


def _tree(session, workspace, external_id="LG-1", *, finished=True):
    """A ticket with a checkout, its run settled — what a closed ticket leaves."""
    ticket = _ticket(session, workspace, external_id=external_id)
    run = make_run(session, workspace, ticket, f"run-{external_id}")
    path = resolve_execution_root(session, run, ticket, workspace)
    if finished:
        run.status = RunStatus.SUCCEEDED
        session.add(run)
        session.commit()
    return ticket, path, run


def _close(session, ticket, state=TicketState.DONE):
    """Closed with no landing recorded: the hand close this tool is for."""
    ticket.state = state
    ticket.resolved_at = utcnow()
    session.add(ticket)
    session.commit()


def _row(session, ticket) -> Worktree | None:
    return session.exec(select(Worktree).where(Worktree.ticket_id == ticket.id)).first()


def _release_tool(session, ticket, **arguments) -> dict:
    """The operation itself, with no MCP transport, as `test_operations.py` does."""
    return run_operation(
        session,
        OperationId.TICKET_CHECKOUT_RELEASE,
        {"ticket_id": ticket.external_id, "workspace_slug": "proj", **arguments},
        Caller(Transport.MCP),
    )


def _claim(state: ProcessState):
    """The claim gate's own answer, forced. The row's pid is this machine's."""
    return mock.patch.object(worktree_lifecycle, "_claim_state", return_value=state)


# ===========================================================================
# C1 — the removal itself
# ===========================================================================


@pytest.mark.parametrize("state", [TicketState.DONE, TicketState.WONT_DO])
def test_a_closed_tickets_unlanded_checkout_is_removed_through_the_tool(session, workspace, state):
    """C1. Committed, clean, never landed: the directory goes and the row is cleaned.

    Parametrized over BOTH members of `CLOSED_TICKET_STATES`: a gate written
    `ticket.state is TicketState.DONE` passes the DONE case and silently
    refuses every won't-do, which is the ticket's own subject.
    """
    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    _close(session, ticket, state)

    result = _release_tool(session, ticket)

    assert result["outcome"] == "deleted", result
    assert result["reason"] == "" and result["not_attempted"] == "", result
    assert result["path"] == str(path)
    # Not "the call returned deleted": the directory is the claim.
    assert not path.exists()
    row = _row(session, ticket)
    assert row is not None and row.state is WorktreeState.CLEANUP
    assert row.unresolved_reason == "" and row.parked_at == ""


def test_the_removal_runs_no_rm_rf_and_deletes_no_branch(session, workspace, repo):
    """C1's "without rm -rf, git worktree remove, git branch -D".

    The branch is the point: its commits outlive the checkout, so a tool that
    reached "deleted" by deleting the branch has destroyed what the receipt
    gate exists to protect.
    """
    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    tip = git(path, "rev-parse", "HEAD").stdout.strip()
    _close(session, ticket)

    result = _release_tool(session, ticket)

    assert result["outcome"] == "deleted", result
    assert not path.exists()
    assert git(repo, "branch", "--list", ticket.branch).stdout.strip() != ""
    assert git(repo, "rev-parse", ticket.branch).stdout.strip() == tip


def test_an_open_ticket_is_nothing_attempted_not_a_refusal(session, workspace):
    """C1. Out of the tool's reach by design, and said as its own answer.

    `not_attempted` rather than `refused`: a refusal says a premise looked at
    this tree and kept it, and nothing looked at this one.
    """
    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)

    result = _release_tool(session, ticket)

    assert result["not_attempted"] == NotAttempted.TICKET_NOT_CLOSED.value, result
    assert result["outcome"] == "" and result["reason"] == "", result
    assert path.is_dir()


def test_a_closed_ticket_with_no_checkout_row_is_not_reported_removed(session, workspace):
    """C1 + R2's named risk: "nothing was attempted" collapsing into "removed".

    A ticket with no worktree row is not a ticket whose checkout is gone. An
    implementation that returns the success payload when there is nothing to
    act on passes every "the directory is not there" assertion in this file.
    """
    ticket = _ticket(session, workspace, external_id="LG-NOTREE")
    _close(session, ticket)

    result = _release_tool(session, ticket)

    assert result["not_attempted"] == NotAttempted.NO_ACTIVE_CHECKOUT.value, result
    assert result["outcome"] != "deleted", result


def test_a_workspace_no_longer_on_record_is_nothing_attempted(session, workspace):
    """C1. The worktrees folder cannot even be named, so nothing is tried."""
    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    _close(session, ticket)

    with mock.patch.object(worktree_lifecycle, "_service_for", return_value=None):
        result = _release_tool(session, ticket)

    assert result["not_attempted"] == NotAttempted.WORKSPACE_GONE.value, result
    assert path.is_dir()


def test_a_live_run_still_holding_the_ticket_is_nothing_attempted(session, workspace):
    """C1's fourth answer, mirroring `canary_purge._live_runs`.

    The second of the two guards no premise set here drops. A run still
    working in the tree is reported as a count, not as a premise: the claim
    gate answers for the process holding the DIRECTORY, and this answers for
    the ticket still having a run at all.
    """
    ticket, path, _run = _tree(session, workspace, finished=False)
    _commit_in(path)
    _close(session, ticket)

    result = _release_tool(session, ticket)

    assert result["not_attempted"] == NotAttempted.LIVE_RUN.value, result
    assert result["live_runs"] == 1, result
    assert path.is_dir()


def test_a_refusal_carries_the_enum_backed_key_and_the_gates_sentence(session, workspace):
    """C1's second answer and C3's last clause: the key comes from `_reason_key`.

    The member NAME lowercased, not the member's operator-facing value — which
    is copy and changes when the copy is tightened.
    """
    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    (path / "unsaved.txt").write_text("not committed\n")
    _close(session, ticket)

    result = _release_tool(session, ticket)

    assert result["outcome"] == "refused", result
    assert result["reason"] == KeepReason.UNCOMMITTED.name.lower(), result
    assert result["reason"] != KeepReason.UNCOMMITTED.value
    assert KeepReason.UNCOMMITTED.value in result["detail"]
    assert result["not_attempted"] == ""
    assert (path / "unsaved.txt").read_text() == "not committed\n"


# ===========================================================================
# C2 — which premises it keeps, and which it drops
# ===========================================================================


def test_the_receipt_and_nothing_committed_are_the_two_premises_dropped(session, workspace):
    """C2's core: the gate is `discarded_work_keep_reason`, not `_keep_reason`.

    A clean checkout of a branch with NO commits beyond its base and no
    landing on record — the two premises an ordinary close refuses on. An
    implementation that reused `_keep_reason` refuses this with `no_receipt`
    and every other test in this file still passes.
    """
    ticket, path, _run = _tree(session, workspace)
    _close(session, ticket)
    assert worktree_lifecycle._keep_reason(session, _row(session, ticket)) in {
        KeepReason.NO_RECEIPT,
        KeepReason.NOTHING_COMMITTED,
    }

    result = _release_tool(session, ticket)

    assert result["outcome"] == "deleted", result
    assert not path.exists()


def test_uncommitted_work_is_kept_even_though_the_caller_called_the_ticket_closed(
    session, workspace
):
    """C2: UNCOMMITTED is kept. The highest-cost mistake this ticket can make.

    `canary_keep_reason`'s bar — a live claimant only — would delete this.
    """
    ticket, path, _run = _tree(session, workspace)
    (path / "unsaved.txt").write_text("not committed\n")
    _close(session, ticket)

    result = _release_tool(session, ticket)

    assert result["outcome"] == "refused", result
    assert result["reason"] == KeepReason.UNCOMMITTED.name.lower(), result
    assert (path / "unsaved.txt").exists()


def test_a_commit_no_branch_reaches_is_kept(session, workspace):
    """C2: STRANDED_HEAD is kept — the second premise `canary_keep_reason` drops."""
    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    git(path, "checkout", "-q", "--detach")
    _commit_in(path, "stranded.txt")
    stranded = git(path, "rev-parse", "HEAD").stdout.strip()
    _close(session, ticket)

    result = _release_tool(session, ticket)

    assert result["outcome"] == "refused", result
    assert result["reason"] == KeepReason.STRANDED_HEAD.name.lower(), result
    assert path.is_dir()
    assert git(path, "cat-file", "-t", stranded).stdout.strip() == "commit"


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        (ProcessState.ALIVE, KeepReason.CLAIMANT_LIVE),
        (ProcessState.UNKNOWN, KeepReason.CLAIM_UNPROVEN),
    ],
)
def test_the_claim_gate_still_answers_for_a_tree_somebody_is_in(session, workspace, state, reason):
    """C2: CLAIMANT_LIVE and CLAIM_UNPROVEN are kept, and reported apart.

    The description's third complaint: `_keep_reason` asks the CLAIM gate
    before the receipt, so an unprovable claim reports `claim_unproven` and
    not `no_receipt` — and a gate that collapsed the two answers into one
    would still refuse, so the pair is parametrized rather than asserted once.
    """
    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    _close(session, ticket)

    with _claim(state):
        result = _release_tool(session, ticket)

    assert result["outcome"] == "refused", result
    assert result["reason"] == reason.name.lower(), result
    assert path.is_dir()


def test_discard_uncommitted_is_the_only_way_past_the_work_losing_premises(session, workspace):
    """C2. The caller has now said the contents are disposable."""
    ticket, path, _run = _tree(session, workspace)
    (path / "unsaved.txt").write_text("not committed\n")
    _close(session, ticket)
    assert _release_tool(session, ticket)["outcome"] == "refused"

    result = _release_tool(session, ticket, discard_uncommitted=True)

    assert result["outcome"] == "deleted", result
    assert not path.exists()


def test_discard_uncommitted_does_not_pull_a_tree_from_under_a_live_process(session, workspace):
    """C2 + R1's third guard. `discard_uncommitted` drops the premises about
    the tree's CONTENTS, which the caller spoke for; it does not drop the
    premise about another process, which the caller did not."""
    ticket, path, _run = _tree(session, workspace)
    (path / "unsaved.txt").write_text("not committed\n")
    _close(session, ticket)

    with _claim(ProcessState.ALIVE):
        result = _release_tool(session, ticket, discard_uncommitted=True)

    assert result["outcome"] == "refused", result
    assert result["reason"] == KeepReason.CLAIMANT_LIVE.name.lower(), result
    assert path.is_dir()


def test_discard_uncommitted_does_not_reach_an_open_ticket(session, workspace):
    """C2 x C1: the two guards compose, and the state guard is the outer one.

    A `discard_uncommitted=True` that short-circuited the closed-state check
    would be a tool that deletes a RUNNING ticket's uncommitted work.
    """
    ticket, path, _run = _tree(session, workspace)
    (path / "unsaved.txt").write_text("not committed\n")

    result = _release_tool(session, ticket, discard_uncommitted=True)

    assert result["not_attempted"] == NotAttempted.TICKET_NOT_CLOSED.value, result
    assert (path / "unsaved.txt").exists()


def test_the_default_is_false_so_an_unqualified_call_keeps_the_work(session, workspace):
    """C2: the argument DEFAULTS to False. A default of True is one character."""
    ticket, path, _run = _tree(session, workspace)
    (path / "unsaved.txt").write_text("not committed\n")
    _close(session, ticket)

    assert _release_tool(session, ticket)["outcome"] == "refused"
    assert (path / "unsaved.txt").exists()


# ---- one gate, used by both callers ---------------------------------------


def test_the_discarded_work_gate_is_public_and_there_is_no_fourth_copy_of_it(session, workspace):
    """C2/R1: `_chat_keep_reason` is PROMOTED, not duplicated.

    A fourth gate with an identical body would be two conventions for one
    question, so the private name must be GONE rather than kept beside the
    public one.
    """
    assert "discarded_work_keep_reason" in worktree_lifecycle.__all__
    assert not hasattr(worktree_lifecycle, "_chat_keep_reason"), (
        "the private chat gate is still here, so the new tool is a fourth copy"
    )


def test_the_promoted_gates_body_is_unchanged(session, workspace):
    """C2: claim gate, then `checkout_loss`. Asked of the gate itself.

    Three readings over one row, which is the whole of the body: a clean
    checkout of an empty branch passes (the two dropped premises), uncommitted
    work refuses, and a live claimant refuses.
    """
    ticket, path, _run = _tree(session, workspace)
    _close(session, ticket)
    row = _row(session, ticket)
    assert row is not None

    assert discarded_work_keep_reason(session, row) is None

    (path / "unsaved.txt").write_text("not committed\n")
    assert discarded_work_keep_reason(session, row) is KeepReason.UNCOMMITTED

    with _claim(ProcessState.ALIVE):
        assert discarded_work_keep_reason(session, row) is KeepReason.CLAIMANT_LIVE


def test_a_chat_threads_checkout_still_goes_through_the_same_gate(session, workspace, repo):
    """C2: BOTH callers use it. `release_chat_worktree`'s behaviour is unchanged
    by the promotion — a clean thread checkout of an empty branch is released,
    which is the bug `_chat_keep_reason` was written for."""
    source = Path(worktree_lifecycle.__file__).read_text(encoding="utf-8")
    assert "_chat_keep_reason" not in source
    assert source.count("def discarded_work_keep_reason(") == 1
    assert "keep_reason=discarded_work_keep_reason" in source, (
        "release_chat_worktree and the new operation must both name the one gate"
    )


# ---- the orchestrated denial ----------------------------------------------


def test_the_denied_argument_is_registered_with_a_reason(session, workspace):
    """C2. `ORCHESTRATED_DENIAL_REASONS` takes one entry per tool, which is
    required there: without it the refused caller reads
    `_UNSTATED_DENIAL_REASON` and is told nothing it can act on."""
    tool = McpTool.RELEASE_TICKET_CHECKOUT
    assert ORCHESTRATED_DENIED_MCP_ARGUMENTS[tool] == frozenset({DISCARD})
    reason = ORCHESTRATED_DENIAL_REASONS[tool]
    assert reason.strip() != ""
    # Worded like BOOTSTRAP_WORKSPACE.create_github's: the blocked-with-a-
    # `decision` route and the exact command, so the refusal is a route.
    assert "decision" in reason
    assert f"loregarden-cli.sh mcp call {TOOL}" in reason
    assert f"{DISCARD}=true" in reason


def test_an_orchestrated_agent_may_not_discard_a_persons_uncommitted_work():
    """C2. The denial itself, at the gate every MCP call passes through."""
    with pytest.raises(ValueError, match=DISCARD):
        reject_orchestrated_argument_denial(TOOL, {DISCARD: True}, orchestrated=True)


def test_the_string_spelling_false_refuses_too_and_that_is_on_purpose():
    """C2. `tool_auto_approve` reads `arguments.get(argument)` by TRUTHINESS
    while the handler validates a Pydantic bool, so the string "false" — which
    is truthy — is DENIED even though the handler would read it as False.

    That is the two-parsers-for-one-argument hole, and here it is strictly
    coarser in the DENY direction: fail-closed. It is asserted so that
    "fixing" the parser to read the bool properly, which would make the denial
    bypassable by spelling, turns this test red rather than green.
    """
    for spelling in ("false", "False", "0", "no"):
        with pytest.raises(ValueError, match=DISCARD):
            reject_orchestrated_argument_denial(TOOL, {DISCARD: spelling}, orchestrated=True)


def test_an_orchestrated_agent_may_still_call_the_tool_without_the_argument():
    """C2. The denial is on the ARGUMENT, not the tool: an agent clearing its
    own closed ticket's clean checkout is the thing this ticket exists for."""
    reject_orchestrated_argument_denial(TOOL, {"ticket_id": "lg-1"}, orchestrated=True)
    reject_orchestrated_argument_denial(TOOL, {DISCARD: False}, orchestrated=True)


def test_a_person_on_the_http_path_keeps_the_override():
    """C2. `orchestrated` is False for a human's own terminal or the CLI."""
    reject_orchestrated_argument_denial(TOOL, {DISCARD: True}, orchestrated=False)


def test_the_whole_mcp_dispatch_refuses_it_not_just_the_helper(session, workspace):
    """C2, through `execute_tool` rather than the guard in isolation.

    A denial wired into a helper nothing calls is a denial that does not
    exist, and the bridge blanket-approves every non-denied tool on an
    `auto_approve` run — so this is the only layer that stops it.
    """
    from loregarden.mcp.tools import execute_tool

    ticket, path, _run = _tree(session, workspace)
    (path / "unsaved.txt").write_text("not committed\n")
    _close(session, ticket)

    with pytest.raises(ValueError, match=DISCARD):
        execute_tool(
            session,
            TOOL,
            {"ticket_id": ticket.external_id, "workspace_slug": "proj", DISCARD: True},
            orchestrated=True,
        )
    assert (path / "unsaved.txt").exists()


# ---- the typed result on `release_ticket_worktree` -------------------------


def test_the_release_result_has_no_truth_value_to_read(session, workspace):
    """C2. No `__bool__`, no `__len__`, and never None.

    `finished_ticket_trees.py` logs "Released N" off this answer, so a
    `Retirement | None` would make a REFUSAL truthy and count every refusal
    as a release. The type is checked rather than the one call site, because
    the next caller is written by somebody who did not read that one.
    """
    ticket, path, _run = _tree(session, workspace)
    (path / "unsaved.txt").write_text("not committed\n")
    _close(session, ticket)

    result = release_ticket_worktree(session, ticket)

    assert isinstance(result, TicketRelease)
    assert "__bool__" not in vars(TicketRelease)
    assert "__len__" not in vars(TicketRelease)
    assert not isinstance(result, bool)


@pytest.mark.parametrize("answer", list(ReleaseAnswer))
def test_every_answer_is_a_distinct_member(answer):
    """C2. Four distinguishable answers, so none can be spelled as another."""
    assert answer.value == answer.value.lower()
    assert len(set(ReleaseAnswer)) == 4


def test_a_refusal_carries_the_specific_keep_reason_member(session, workspace):
    """C2. The `KeepReason` itself, not a rendered sentence a caller re-parses."""
    ticket, path, _run = _tree(session, workspace)
    (path / "unsaved.txt").write_text("not committed\n")
    _close(session, ticket)

    result = release_ticket_worktree(session, ticket)

    assert result.answer is ReleaseAnswer.REFUSED
    assert result.keep_reason is KeepReason.UNCOMMITTED
    assert result.not_attempted is None
    assert result.detail == _row(session, ticket).unresolved_reason
    assert result.parked_path == ""


def test_the_ordinary_close_still_refuses_an_unlanded_tree_and_now_says_why(session, workspace):
    """R2's last constraint: `_keep_reason`'s receipt-first bar is NOT relaxed.

    The fix the criteria ask for on this path is that it REPORTS its reason,
    not that it removes. A committed, clean, unlanded tree is still kept — and
    the answer now names which premise did it.
    """
    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    _close(session, ticket)

    result = release_ticket_worktree(session, ticket)

    assert result.answer is ReleaseAnswer.REFUSED
    assert result.keep_reason is KeepReason.NO_RECEIPT
    assert path.is_dir()


def test_a_removal_that_landed_answers_removed(session, workspace):
    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    grant_receipt(session, ticket, Path(workspace.repo_path))
    _close(session, ticket)

    result = release_ticket_worktree(session, ticket)

    assert result.answer is ReleaseAnswer.REMOVED
    assert result.keep_reason is None and result.not_attempted is None
    assert result.detail == "" and result.parked_path == ""
    assert not path.exists()


def test_a_parked_removal_carries_where_the_bytes_went(session, workspace):
    """C2's (c). A parked tree's `parked_path` is the only record of where it is,
    so it cannot be collapsed into the refusal that lost nothing."""
    from loregarden.services.directory_release import DirectoryReleaseFailed, ReleaseDisposition
    from loregarden.services.worktree_service import CleanupRefusal, WorktreeService

    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    _close(session, ticket)
    parked = f"{path}.releasing"

    with (
        mock.patch.object(worktree_lifecycle, "_keep_reason", return_value=None),
        mock.patch.object(
            WorktreeService,
            "remove_checkout",
            side_effect=DirectoryReleaseFailed(
                "rmtree failed",
                disposition=ReleaseDisposition.STILL_PARKED,
                refusal=CleanupRefusal.REMOVE_RAISED,
                uncleaned_path=str(path),
                parked_path=parked,
            ),
        ),
    ):
        result = release_ticket_worktree(session, ticket)

    assert result.answer is ReleaseAnswer.PARKED
    assert result.parked_path == parked
    assert result.keep_reason is RemovalFailure.CLEANUP_FAILED
    assert result.not_attempted is None


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (TicketState.IN_PROGRESS, NotAttempted.TICKET_NOT_CLOSED),
        (TicketState.BACKLOG, NotAttempted.TICKET_NOT_CLOSED),
    ],
)
def test_an_open_ticket_answers_not_attempted_rather_than_refused(
    session, workspace, state, expected
):
    """C2's (d). An open ticket's tree was never judged, so it was not kept."""
    ticket, path, _run = _tree(session, workspace)
    ticket.state = state
    session.add(ticket)
    session.commit()

    result = release_ticket_worktree(session, ticket)

    assert result.answer is ReleaseAnswer.NOT_ATTEMPTED
    assert result.not_attempted is expected
    assert result.keep_reason is None
    assert path.is_dir()


def test_a_closed_ticket_with_no_row_answers_not_attempted(session, workspace):
    ticket = _ticket(session, workspace, external_id="LG-BARE")
    _close(session, ticket)

    result = release_ticket_worktree(session, ticket)

    assert result.answer is ReleaseAnswer.NOT_ATTEMPTED
    assert result.not_attempted is NotAttempted.NO_ACTIVE_CHECKOUT


def test_a_missing_workspace_answers_not_attempted(session, workspace):
    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    _close(session, ticket)

    with mock.patch.object(worktree_lifecycle, "_service_for", return_value=None):
        result = release_ticket_worktree(session, ticket)

    assert result.answer is ReleaseAnswer.NOT_ATTEMPTED
    assert result.not_attempted is NotAttempted.WORKSPACE_GONE
    assert path.is_dir()


def test_the_released_count_counts_releases_and_not_refusals(session, workspace, caplog):
    """C2's named consequence, at the caller that logs a number.

    `release_finished_trees` reported "Released N" off `if
    release_ticket_worktree(...)`. Two finished trees, one releasable and one
    holding uncommitted work: the count is 1, and a caller reading the
    result's truth value instead of a named member reports 2.
    """
    from loregarden.services.finished_ticket_trees import (
        finished_trees_the_sweep_would_remove,
        release_finished_trees,
    )

    good, good_path, _r1 = _tree(session, workspace, external_id="LG-GOOD")
    _commit_in(good_path)
    grant_receipt(session, good, Path(workspace.repo_path))
    _close(session, good)
    bad, bad_path, _r2 = _tree(session, workspace, external_id="LG-BAD")
    _commit_in(bad_path)
    grant_receipt(session, bad, Path(workspace.repo_path))
    (bad_path / "unsaved.txt").write_text("not committed\n")
    _close(session, bad)

    with caplog.at_level(logging.WARNING):
        released = release_finished_trees(session, finished_trees_the_sweep_would_remove(session))

    assert released == 1, "a refused release must not be counted as a release"
    assert not good_path.exists()
    assert (bad_path / "unsaved.txt").exists()
    assert bad.external_id not in caplog.text


def test_no_caller_reads_the_release_result_as_a_truth_value(session, workspace):
    """C2. The three production callers, read off the source.

    The behavioural test above covers `finished_ticket_trees`; the other two
    discard the answer today, and the failure mode is a LATER edit spelling
    `if release_ticket_worktree(...)` again in any of them. A dataclass with
    no `__bool__` is always truthy, so that spelling cannot be caught at
    runtime — which is why it is read here.
    """
    callers = [
        REPO_ROOT / "server/loregarden/services/finished_ticket_trees.py",
        REPO_ROOT / "server/loregarden/services/orchestration_callbacks.py",
        REPO_ROOT / "server/loregarden/services/tickets/ticket_manual_edit.py",
    ]
    for caller in callers:
        source = caller.read_text(encoding="utf-8")
        if "release_ticket_worktree(" not in source:
            continue
        assert "if release_ticket_worktree(" not in source, caller
        assert "not release_ticket_worktree(" not in source, caller
        assert "assert release_ticket_worktree(" not in source, caller
        assert "ReleaseAnswer." in source, f"{caller} must read a named member"


# ===========================================================================
# C3 — the reason is readable, by somebody other than the call that wrote it
# ===========================================================================


def _entry(snapshot: dict, branch: str) -> dict:
    [found] = [b for b in snapshot["branches"] if b["name"] == branch]
    return found


def test_an_earlier_calls_refusal_is_read_back_through_branch_triage(session, workspace):
    """C3, and the weak reading it rules out.

    The refusal is written by `release_ticket_worktree` and read by
    `branch_triage_snapshot` — a DIFFERENT call, later. Reading a reason back
    off the result of the call that produced it would pass a test and leave
    the complaint standing.
    """
    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    (path / "unsaved.txt").write_text("not committed\n")
    _close(session, ticket)
    assert release_ticket_worktree(session, ticket).answer is ReleaseAnswer.REFUSED
    stored = _row(session, ticket).unresolved_reason
    assert stored != ""

    snapshot = branch_triage_snapshot(session, workspace)

    [entry] = [w for w in _entry(snapshot, ticket.branch)["worktrees"] if w["path"] == str(path)]
    assert entry["unresolved_reason"] == stored
    assert entry["parked_at"] == ""


@pytest.mark.parametrize(
    "premise",
    [
        KeepReason.UNCOMMITTED,
        KeepReason.STRANDED_HEAD,
        KeepReason.NOTHING_COMMITTED,
        KeepReason.NO_RECEIPT,
        KeepReason.CLAIMANT_LIVE,
        KeepReason.CLAIM_UNPROVEN,
    ],
)
def test_the_stored_sentence_names_which_premise_fired(session, workspace, premise):
    """C3's "naming which premise fired", over the six members it lists.

    Asserted on the WRITER's own sentence, which names the premise in WORDS —
    its `_REASON_CLAUSE` entry, not the member value and not a key. No premise
    KEY is stored on the row (UI-5) and the client must not parse one out.
    Parametrized so a gate that reported one premise's words for another — the
    description's third complaint, `claim_unproven` reported as `no_receipt` —
    fails on the pair rather than passing on the majority. The clauses are
    pairwise distinct, which is what makes that distinguishable at all.
    """
    clause = worktree_lifecycle._REASON_CLAUSE[premise]
    assert sum(clause in other for other in worktree_lifecycle._REASON_CLAUSE.values()) == 1
    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    _close(session, ticket)
    row = _row(session, ticket)

    with mock.patch.object(worktree_lifecycle, "_keep_reason", return_value=premise):
        release_ticket_worktree(session, ticket)

    session.refresh(row)
    assert clause in row.unresolved_reason, row.unresolved_reason
    snapshot = branch_triage_snapshot(session, workspace)
    [entry] = [w for w in _entry(snapshot, ticket.branch)["worktrees"] if w["path"] == str(path)]
    assert entry["unresolved_reason"] == row.unresolved_reason


def test_a_path_git_knows_that_the_table_does_not_reads_as_empty_not_as_a_reason(
    session, workspace, repo
):
    """C3's last clause. The primary checkout has no `worktrees` row.

    Empty strings, never a fabricated sentence: an absence here is the
    `no_receipt` case `checkout_release` already names, and it must not read
    as "kept for no reason".
    """
    snapshot = branch_triage_snapshot(session, workspace)

    primary = [w for entry in snapshot["branches"] for w in entry["worktrees"] if w["is_primary"]]
    assert primary, snapshot
    for entry in primary:
        assert entry["unresolved_reason"] == ""
        assert entry["parked_at"] == ""


def test_a_parked_checkout_reports_where_it_is(session, workspace):
    """C3 + UI-4: `parked_at` reaches the payload beside the reason.

    0 of 958 live `worktrees` rows carry `parked_at`, so this row is built by
    hand and says so: the column is written by `_record_refusal` and nothing
    in the live table has exercised it.
    """
    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    _close(session, ticket)
    row = _row(session, ticket)
    row.parked_at = f"{path}.releasing"
    row.unresolved_reason = "Nothing was deleted: the checkout is parked."
    session.add(row)
    session.commit()

    snapshot = branch_triage_snapshot(session, workspace)

    [entry] = [w for w in _entry(snapshot, ticket.branch)["worktrees"] if w["path"] == str(path)]
    assert entry["parked_at"] == f"{path}.releasing"
    assert entry["unresolved_reason"] == "Nothing was deleted: the checkout is parked."


def test_the_table_is_asked_once_for_every_path_not_once_per_path(session, workspace):
    """C3's explicit constraint, and R3's named risk: no N+1.

    Three checkouts on three branches. The number of statements reading the
    `worktrees` table must be the same as for one — the dirty check at :543
    already does parallel subprocess work per path, and a join inside that
    loop multiplies the queries by the row count.
    """
    paths = []
    for n in (1, 2, 3):
        ticket, path, _run = _tree(session, workspace, external_id=f"LG-Q{n}")
        _commit_in(path)
        _close(session, ticket)
        paths.append(path)

    statements: list[str] = []
    real_exec = Session.exec

    def recording_exec(self, statement, *args, **kwargs):
        statements.append(str(statement))
        return real_exec(self, statement, *args, **kwargs)

    with mock.patch.object(Session, "exec", recording_exec):
        snapshot = branch_triage_snapshot(session, workspace)

    reads = [s for s in statements if "FROM worktrees" in s]
    assert len(reads) == 1, f"{len(reads)} reads of the worktrees table:\n" + "\n\n".join(reads)
    assert len(paths) == 3
    assert snapshot["branches"]


def test_unresolved_reason_now_has_a_reader_outside_the_model_and_the_writers(session):
    """C3's grep, as a test: `grep -rn unresolved_reason server client` finds a
    reader outside `models/`, `db/versions/` and the two writers.

    The field has had zero readers in `api/`, `mcp/` or `client/` since it was
    added, which is the whole of the description's second complaint.
    """
    hits = [
        path
        for root, pattern in (
            (REPO_ROOT / "server/loregarden/services", "branch_triage_service.py"),
            (REPO_ROOT / "client/src/lib", "branchTriageApi.ts"),
        )
        for path in root.rglob(pattern)
        if "unresolved_reason" in path.read_text(encoding="utf-8")
    ]
    assert len(hits) == 2, f"expected a server reader and a client type, found {hits}"
    client = (REPO_ROOT / "client/src/lib/branchTriageApi.ts").read_text(encoding="utf-8")
    assert "parked_at" in client


# ===========================================================================
# Registration, scope, and the invariant's own words
# ===========================================================================


def _operation() -> Operation:
    from loregarden.services.operations import OPERATIONS

    return OPERATIONS[OperationId.TICKET_CHECKOUT_RELEASE]


def test_the_operation_is_a_write_declared_unavailable_on_rest(session):
    """R1's last constraint, and `canary_purge`'s precedent: REST's absence is a
    line with a reason, naming branch triage's per-path endpoint."""
    operation = _operation()
    assert operation.effect.value == "write"
    reason = operation.unavailable_on[Transport.REST]
    assert "branch" in reason.lower() and "triage" in reason.lower()


def test_the_tool_is_advertised_and_mapped_to_the_operation(session):
    """The six registration points, as one behavioural check: the tool is
    advertised by `mcp/tools.py` and `operation_tools.py` maps it."""
    from loregarden.mcp.operation_tools import OPERATION_TOOLS
    from loregarden.mcp.tools import TOOL_DEFINITIONS

    assert McpTool.RELEASE_TICKET_CHECKOUT.value == TOOL
    assert OPERATION_TOOLS[TOOL] is OperationId.TICKET_CHECKOUT_RELEASE
    [definition] = [t for t in TOOL_DEFINITIONS if t["name"] == TOOL]
    assert definition["description"].strip() != ""


def test_the_operation_starts_no_canary_and_creates_no_canary_row(session, workspace):
    """Out of scope, pinned: it does not call `purge_canary`, does not create a
    `WorkspaceCanaryRun`, and does not start a canary."""
    from loregarden.models.domain import WorkspaceCanaryRun

    source = Path(
        REPO_ROOT / "server/loregarden/services/operations/ticket_checkout_release_operations.py"
    ).read_text(encoding="utf-8")
    assert "purge_canary" not in source
    assert "nightly_canary" not in source
    assert "canary_keep_reason" in source, "the discard arm is canary_keep_reason's own bar"

    ticket, path, _run = _tree(session, workspace)
    _commit_in(path)
    _close(session, ticket)
    _release_tool(session, ticket)

    assert session.exec(select(WorkspaceCanaryRun)).all() == []


def test_the_invariants_unrepaired_action_names_an_act_an_agent_can_perform(session):
    """The fix-coverage half: `finished_tickets_hold_no_unlanded_work` named an
    operator-only route. It now names the new tool, and stays EXPECTED —
    a ticket closed by hand while its branch holds unlanded work is a
    legitimate entry, not a skipped guard."""
    from loregarden.models.domain import InvariantReentry
    from loregarden.services.worktree_invariants import FINISHED_TICKETS_HOLD_NO_UNLANDED_WORK

    invariant = FINISHED_TICKETS_HOLD_NO_UNLANDED_WORK
    assert TOOL in invariant.unrepaired_action, invariant.unrepaired_action
    assert invariant.reentry is InvariantReentry.EXPECTED
    assert invariant.repair is None


def test_removal_outcome_is_not_widened(session):
    """R1: `RemovalOutcome` keeps its three members.

    Three client surfaces branch on them, so "nothing was attempted" went in a
    separate field instead. A fourth member added here is a value those
    surfaces have no branch for, and the one they would fall through to is
    whichever `else` they happen to end on.
    """
    from loregarden.models.domain import RemovalOutcome

    assert sorted(member.value for member in RemovalOutcome) == ["deleted", "parked", "refused"]


# ===========================================================================
# C4 — the ignored-file question, asked once for every removal surface
# ===========================================================================
#
# `checkout_guard.checkout_removal_refusal` is the one question the receipt
# gate cannot ask: git ignores an `.env`, a database, a key or a nested
# repository, so `git status` never lists them and `checkout_loss` never sees
# them. Two surfaces ask it (`checkout_release.py`, `disk_usage/safety.py`);
# this ticket shipped a third removal surface that asks nothing, so the three
# hold different bars for one directory — the exact thing `checkout_guard`'s
# own module docstring says cannot happen.
#
# Every test below grants the ordinary premises first: the tree is COMMITTED
# and CLEAN, so `discarded_work_keep_reason` passes it. What is left to keep
# it is the guard alone, which is this section's subject. A test that let the
# tree be dirty would pass against an operation that still asks nothing.


def _ignoring(path: Path, pattern: str) -> None:
    """Commit a `.gitignore` on the checkout's own branch, then nothing else.

    Committed, not written-and-left: an untracked `.gitignore` is itself
    uncommitted work, so the UNCOMMITTED premise would refuse the tree and
    every assertion below would pass against an operation that never asked the
    guard at all.
    """
    (path / ".gitignore").write_text(f"{pattern}\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "ignores")


def _precious_tree(session, workspace, ignore=".env", relative=".env", external_id="LG-ENV"):
    """A CLOSED ticket's clean, committed, never-landed checkout holding one
    ignored file nothing regenerates. Returns the ticket, the tree, the file."""
    ticket, path, _run = _tree(session, workspace, external_id)
    _ignoring(path, ignore)
    kept = path / relative
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text("irreplaceable\n")
    _close(session, ticket)
    return ticket, path, kept


@pytest.mark.parametrize(
    ("ignore", "relative", "needle"),
    [
        (".env", ".env", ".env"),
        ("*.db", "notes.db", "notes.db"),
        ("id_ed25519", "id_ed25519", "id_ed25519"),
        ("vendor/", "vendor/dep/.git/HEAD", ".git"),
    ],
    ids=["env", "database", "private-key", "nested-repo"],
)
def test_an_ignored_file_nothing_regenerates_keeps_a_closed_tickets_checkout(
    session, workspace, ignore, relative, needle
):
    """C4. The tree is clean and committed, so only the guard can refuse it.

    Parametrized over all four shapes C4 names, because the guard answers each
    through a different branch of `is_precious`/`find_precious` (an exact name,
    a suffix, a name in `PRECIOUS_NAMES`, a nested `.git` found by the walk);
    an operation that asks the guard only for files and not for directories
    passes the first three and destroys the fourth.
    """
    ticket, path, kept = _precious_tree(session, workspace, ignore, relative)

    result = _release_tool(session, ticket)

    assert result["outcome"] == "refused", result
    # No second vocabulary: the key the three surfaces already use for "this
    # tree holds content that exists nowhere else".
    assert result["reason"] == KeepReason.UNCOMMITTED.name.lower(), result
    assert result["detail"].startswith("Nothing was deleted: "), result
    assert needle in result["detail"], result
    # A refusal is an answer, not a nothing-attempted: something looked.
    assert result["not_attempted"] == "" and result["parked_path"] == "", result
    # The claim C4 actually makes. "refused" is a string; these are the bytes.
    assert path.is_dir()
    assert kept.read_text() == "irreplaceable\n"
    # Refused BEFORE the release, so the row was never settled either: an
    # implementation that releases and then relabels the payload "refused"
    # leaves a CLEANUP row behind a directory it says it kept.
    row = _row(session, ticket)
    assert row is not None and row.state is WorktreeState.ACTIVE
    assert row.unresolved_reason == ""


def test_discard_uncommitted_does_not_pass_the_ignored_file_refusal(session, workspace):
    """C4, DECIDED and named: an `.env` is not the tree's WORK.

    The argument's own denial reason speaks only of uncommitted work, and one
    flag must not come to mean two different kinds of loss. So the refusal is
    IDENTICAL on both arms — not merely "also refused", because an
    implementation that refused the discard arm for a different reason (the
    claimant premise, say) would satisfy a weaker assertion while leaving the
    guard unasked on the arm that destroys most.
    """
    ticket, path, kept = _precious_tree(session, workspace, external_id="LG-DISCARD")

    plain = _release_tool(session, ticket)
    discarding = _release_tool(session, ticket, discard_uncommitted=True)

    assert plain["outcome"] == "refused", plain
    assert discarding == plain, discarding
    assert path.is_dir() and kept.exists()


def test_a_regenerable_ignored_file_is_not_a_reason_to_keep_a_checkout(session, workspace):
    """C4's complement, and the mutation that would otherwise pass everything
    above: "refuse whenever git ignores anything".

    A package manager puts `node_modules` back, so it loses nothing — and an
    operation that refused on it would refuse nearly every real checkout,
    turning the tool this ticket exists to build into one that never removes.
    """
    ticket, path, _run = _tree(session, workspace, "LG-REGEN")
    _ignoring(path, "node_modules/")
    (path / "node_modules" / "pkg").mkdir(parents=True)
    (path / "node_modules" / "pkg" / "index.js").write_text("module.exports = {}\n")
    _close(session, ticket)

    result = _release_tool(session, ticket)

    assert result["outcome"] == "deleted", result
    assert not path.exists()


def test_branch_triages_removal_and_the_ticket_release_refuse_one_directory_alike(
    session, workspace
):
    """C4: a fourth caller added later cannot hold a fourth bar.

    The drift test. It asserts the REFUSAL from each surface before comparing
    them: two surfaces that both answered "deleted" would compare equal and
    prove nothing, which is how a vacuous conformance test passes for years.
    """
    from loregarden.services.checkout_release import release_checkout

    ticket, path, kept = _precious_tree(session, workspace, external_id="LG-DRIFT")

    triage = release_checkout(session, str(path))
    release = _release_tool(session, ticket)

    assert triage.outcome.value == "refused" and triage.detail.startswith("Nothing was deleted: ")
    assert release["outcome"] == "refused" and release["detail"].startswith("Nothing was deleted: ")
    assert (release["reason"], release["detail"]) == (triage.reason, triage.detail)
    assert path.is_dir() and kept.exists()


def test_the_sentence_has_one_producer_and_the_operation_does_not_respell_it(session, workspace):
    """C4/R5: ONE public function in `checkout_release`, called by both.

    `checkout_release._precious_refusal` — the spelling C4 names — does not
    exist; the sentence was built inline inside `checkout_refusal`. Lift that
    construction, do not copy it: two producers of one sentence is the drift
    C4 exists to prevent, and the second copy is always the one a wording
    change misses.
    """
    from loregarden.services import checkout_release

    source = Path(checkout_release.__file__).read_text(encoding="utf-8")
    assert source.count("def unregenerable_refusal(") == 1, (
        "checkout_release must expose ONE public builder for the sentence"
    )
    operation = Path(
        REPO_ROOT / "server/loregarden/services/operations/ticket_checkout_release_operations.py"
    ).read_text(encoding="utf-8")
    assert "Nothing was deleted" not in operation, "the detail is re-spelled in the operation"
    assert "unregenerable_refusal" in operation, "the operation must call the one builder"


def test_the_one_builder_answers_a_clean_tree_with_nothing_rather_than_a_refusal(
    session, workspace
):
    """C4: the builder is a refusal ONLY — an absence licenses nothing.

    Asked of the lifted function directly, because the `None` arm is what every
    removal in this file depends on: a builder that returned a truthy empty
    `WorktreeRemoval` for a clean tree would refuse every checkout, and a
    caller reading `if refusal:` would not notice.
    """
    from loregarden.services.checkout_release import unregenerable_refusal

    _ticket_, path, _run = _tree(session, workspace, "LG-BUILDER")
    _commit_in(path)

    assert unregenerable_refusal(str(path)) is None

    (path / ".gitignore").write_text(".env\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "ignores")
    (path / ".env").write_text("TOKEN=secret\n")
    refusal = unregenerable_refusal(str(path))
    assert refusal is not None
    assert refusal.reason == KeepReason.UNCOMMITTED.name.lower()
    assert refusal.detail.startswith("Nothing was deleted: ")
    assert refusal.path == str(path)


# ---- where the question is asked, and where it must not be ----------------


def test_an_open_ticket_holding_a_precious_file_is_still_nothing_attempted(session, workspace):
    """C4's placement: AFTER the CLOSED guard.

    A guard asked first would report a refusal for a ticket the tool has no
    business touching, and "refused" reads as "a premise judged your tree"
    rather than "this tool does not act on open tickets".
    """
    ticket, path, _run = _tree(session, workspace, "LG-OPEN-ENV")
    _ignoring(path, ".env")
    (path / ".env").write_text("TOKEN=secret\n")

    result = _release_tool(session, ticket)

    assert result["not_attempted"] == NotAttempted.TICKET_NOT_CLOSED.value, result
    assert result["outcome"] == "" and result["reason"] == "", result
    assert (path / ".env").exists()


def test_a_live_run_outranks_the_precious_file_answer(session, workspace):
    """C4's placement: AFTER the live-run guard too.

    Both answers are true of this tree, and only one of them is the one the
    caller must act on first — a tree something is still working in is not a
    tree with a stray `.env`.
    """
    ticket, path, run = _tree(session, workspace, "LG-LIVE-ENV", finished=False)
    _ignoring(path, ".env")
    (path / ".env").write_text("TOKEN=secret\n")
    _close(session, ticket)

    result = _release_tool(session, ticket)

    assert result["not_attempted"] == NotAttempted.LIVE_RUN.value, result
    assert result["live_runs"] == 1, result
    assert result["outcome"] == "", result
    assert run.status not in (RunStatus.SUCCEEDED,)


def test_a_closed_ticket_with_no_checkout_row_never_judges_the_servers_own_directory(
    session, workspace
):
    """C4's empty-path trap, pinned.

    `_checkout_path` returns `""` when no ACTIVE row names the ticket, and
    `Path("")` is `.` — which exists, and under the test runner IS this
    repository's main working tree, so an unguarded
    `checkout_removal_refusal(Path(path))` answers "It is the repository's main
    checkout" and the no-row case comes back as a refusal about the wrong tree.
    The guard is asked only for a non-empty path.
    """
    ticket = _ticket(session, workspace, external_id="LG-NOPATH-ENV")
    _close(session, ticket)

    result = _release_tool(session, ticket)

    assert result["not_attempted"] == NotAttempted.NO_ACTIVE_CHECKOUT.value, result
    assert result["outcome"] == "" and result["reason"] == "", result
    assert result["path"] == "" and result["detail"] == "", result


def test_the_guard_is_not_moved_into_the_shared_gate(session, workspace):
    """Out of scope, pinned: `discarded_work_keep_reason`'s body stays
    byte-identical, because `release_chat_worktree` shares it.

    A chat thread's clean checkout holding an ignored `.env` is NOT this
    ticket's subject, and moving the question into the gate would change that
    surface's behaviour silently. The gate answers on its own premises only.
    """
    ticket, path, _run = _tree(session, workspace, "LG-GATE-ENV")
    _ignoring(path, ".env")
    (path / ".env").write_text("TOKEN=secret\n")
    _close(session, ticket)
    row = _row(session, ticket)
    assert row is not None

    assert discarded_work_keep_reason(session, row) is None, (
        "the ignored-file question belongs in the operation, not in the shared gate"
    )


def test_the_tool_description_says_the_primary_checkout_is_out_of_reach(session, workspace):
    """C4's last clause: the main-working-tree half rides the same call, and the
    description says so rather than leaving the question unasked.

    `WorktreeService._refuse_if_outside_base` also bars it, so the behaviour is
    covered by construction; what is NOT covered by construction is a caller
    who does not know, and reads "no such checkout" as "it worked".
    """
    from loregarden.mcp.tools import TOOL_DEFINITIONS

    [definition] = [t for t in TOOL_DEFINITIONS if t["name"] == TOOL]
    description = definition["description"].lower()
    assert "ignore" in description, "the ignored-file refusal is not described"
    assert "main checkout" in description or "primary checkout" in description, description


def test_git_failing_to_say_what_it_ignores_keeps_the_checkout(session, workspace):
    """C4 fails CLOSED. The failing-dependency case from the edge matrix.

    `_ignored_entries` returns None when `git status --ignored` exits non-zero,
    and a guard that read "no ignored entries" from that would destroy exactly
    the tree it cannot see into. The git subprocess is the one true external
    boundary here, so it is the only thing mocked.
    """
    ticket, path, _run = _tree(session, workspace, "LG-GITFAIL")
    _commit_in(path)
    _close(session, ticket)
    failed = mock.Mock(returncode=128, stdout="", stderr="fatal: not a git repository")

    with mock.patch("loregarden.services.checkout_guard.run_git", return_value=failed):
        result = _release_tool(session, ticket)

    assert result["outcome"] == "refused", result
    assert result["detail"].startswith("Nothing was deleted: "), result
    assert path.is_dir()


def test_the_tool_cannot_delete_the_repositorys_main_checkout(session, workspace, repo):
    """The highest-cost loss on this ticket, pinned as a standing floor.

    This one PASSES today — `WorktreeService._refuse_if_outside_base` already
    bars a path outside the workspace's `.worktrees/` base — and it is here
    because C4 answers the same question a second way and the two must not both
    be removable in one refactor. A row pointing at the repository root is
    hand-built: nothing in production writes one.
    """
    ticket = _ticket(session, workspace, external_id="LG-MAINTREE")
    run = make_run(session, workspace, ticket, "run-maintree")
    session.add(
        Worktree(
            workspace_id=workspace.id,
            agent_run_id=run.id,
            ticket_id=ticket.id,
            branch=ticket.branch,
            worktree_path=str(repo),
            state=WorktreeState.ACTIVE,
        )
    )
    run.status = RunStatus.SUCCEEDED
    session.add(run)
    session.commit()
    _close(session, ticket)

    result = _release_tool(session, ticket)

    assert result["outcome"] == "refused", result
    assert (repo / "seed.txt").exists(), "the repository's main checkout was removed"
