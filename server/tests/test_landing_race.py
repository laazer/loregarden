"""A landing that loses the compare-and-swap re-merges onto the tip that won.

lg-carry-product-3313. lg-carry-product-3280 blocked at `done` with land-verify
passed, because a sibling moved `integration/lg-carry-product-817` between this
landing's read of the tip and its own swap. Every test here drives a REAL
refusal: the target's ref is advanced by a real commit inside the landing's own
`update-ref` call, so git refuses the swap with its own words.
"""

from __future__ import annotations

import subprocess

import pytest
from loregarden.models.domain import Ticket, TicketState, WorkItemType, Workspace
from loregarden.services import integration_branch_moves
from loregarden.services.git.git_merge_noco import MergeOutcome
from loregarden.services.land_ticket import land_ticket
from loregarden.services.landing_race import LANDING_SWAP_ATTEMPTS, lost_to_a_sibling
from loregarden.services.target_branch import resolve_target_branch
from sqlmodel import Session
from tests.worktree_helpers import commit_on, git, make_repo


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="race", name="race", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="milestone")
def milestone_fixture(session, workspace):
    ms = Ticket(
        external_id="lg-race-ms",
        workspace_id=workspace.id,
        title="Milestone",
        work_item_type=WorkItemType.MILESTONE,
    )
    session.add(ms)
    session.commit()
    session.refresh(ms)
    return ms


def _sha(repo, ref="HEAD"):
    return git(repo, "rev-parse", ref).stdout.strip()


def _ticket_with_work(session, workspace, repo, milestone, external_id):
    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id,
        title=f"Ticket {external_id}",
        branch=f"race/{external_id}",
        parent_ticket_id=milestone.id,
        state=TicketState.DONE,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    target = resolve_target_branch(session, ticket, workspace, repo_root=repo)
    git(repo, "branch", ticket.branch, target)
    commit_on(repo, ticket.branch, f"{external_id}.txt", "work\n")
    return ticket, target


def _a_sibling_wins_the_ref(monkeypatch, repo, target, *, times: int, writes=None):
    """Advance ``target`` with a real commit inside the landing's own swap.

    The landing's `update-ref` then fails against a ref that genuinely moved to
    a third commit — git's `cannot lock ref … is at X but expected Y` — which is
    the refusal lg-carry-product-3280 blocked on.
    """
    real = integration_branch_moves.run_git
    seen = {"swaps": 0}

    def ahead(args, **kwargs):
        swap = list(args[:1]) == ["update-ref"] and f"refs/heads/{target}" in args
        if swap and seen["swaps"] < times:
            seen["swaps"] += 1
            commit_on(repo, target, writes or f"sibling-{seen['swaps']}.txt", "sibling\n")
        return real(args, **kwargs)

    monkeypatch.setattr(integration_branch_moves, "run_git", ahead)
    return seen


def test_a_landing_that_loses_the_swap_re_merges_onto_the_tip_that_won_and_lands(
    session, workspace, repo, milestone, monkeypatch
):
    """AC1, AC4, AC9: the ordinary path, re-entered, with no person in it."""
    ticket, target = _ticket_with_work(session, workspace, repo, milestone, "lg-race-1")
    sibling_file = "sibling-1.txt"
    seen = _a_sibling_wins_the_ref(monkeypatch, repo, target, times=1)

    result = land_ticket(session, ticket, workspace)

    assert seen["swaps"] == 1, "the race was never run"
    assert result.ok, result.detail
    landed = _sha(repo, target)
    assert result.landed_sha == landed
    parents = git(repo, "rev-list", "--parents", "-n", "1", landed).stdout.split()[1:]
    assert len(parents) == 2 and _sha(repo, ticket.branch) in parents
    # The merge was recomputed against the tip that won: the sibling's file is
    # in the landed tree, which it could not be had the lost merge been reused.
    listed = git(repo, "ls-tree", "--name-only", landed).stdout.split()
    assert sibling_file in listed
    session.refresh(ticket)
    assert ticket.landed_sha == landed


def test_the_tree_that_lands_is_the_tree_the_retrys_verification_ran_against(
    session, workspace, repo, milestone, monkeypatch
):
    """AC3: every attempt verifies its own candidate, and the winner is swapped."""
    from loregarden.services import land_ticket as module

    ticket, target = _ticket_with_work(session, workspace, repo, milestone, "lg-race-2")
    _a_sibling_wins_the_ref(monkeypatch, repo, target, times=1)
    made: list = []
    real_verifier = module.land_verifier

    def keeping(session_, ticket_, workspace_):
        verifier = real_verifier(session_, ticket_, workspace_)
        made.append(verifier)
        return verifier

    monkeypatch.setattr(module, "land_verifier", keeping)

    result = land_ticket(session, ticket, workspace)

    assert result.ok, result.detail
    (verifier,) = made
    candidates = [candidate for candidate, _ in verifier.verdicts]
    assert len(candidates) == 2, "the lost attempt and the winning one each verified a candidate"
    assert candidates[0] != candidates[1], "the retry verified the re-merge, not the lost merge"
    assert candidates[-1] == _sha(repo, target) == result.landed_sha


def test_a_landing_that_keeps_losing_blocks_naming_the_race(
    session, workspace, repo, milestone, monkeypatch
):
    """AC2: the message names which of the two happened, and the loop is bounded."""
    ticket, target = _ticket_with_work(session, workspace, repo, milestone, "lg-race-3")
    seen = _a_sibling_wins_the_ref(monkeypatch, repo, target, times=LANDING_SWAP_ATTEMPTS + 2)

    result = land_ticket(session, ticket, workspace)

    assert not result.ok
    assert seen["swaps"] == LANDING_SWAP_ATTEMPTS, "the loop is bounded"
    assert "lost the compare-and-swap" in result.detail
    assert f"{LANDING_SWAP_ATTEMPTS} times running" in result.detail
    assert not result.conflicted_files


def test_a_re_merge_that_conflicts_blocks_naming_the_conflict_not_the_race(
    session, workspace, repo, milestone, monkeypatch
):
    """AC2: a conflict on the winning tip is a conflict, said as one."""
    ticket, target = _ticket_with_work(session, workspace, repo, milestone, "lg-race-4")
    commit_on(repo, ticket.branch, "shared.txt", "the ticket's line\n")
    before = _sha(repo, target)
    seen = _a_sibling_wins_the_ref(monkeypatch, repo, target, times=1, writes="shared.txt")

    result = land_ticket(session, ticket, workspace)

    assert seen["swaps"] == 1
    assert not result.ok
    assert result.conflicted_files == ("shared.txt",)
    assert "conflicts" in result.detail
    assert _sha(repo, target) != before, "the sibling's commit is what the ref now holds"


def test_the_loop_stops_when_the_work_has_already_landed(
    session, workspace, repo, milestone, monkeypatch
):
    """AC6: the terminal condition is the work's state, not a reaper."""
    ticket, target = _ticket_with_work(session, workspace, repo, milestone, "lg-race-5")
    real = integration_branch_moves.run_git
    seen = {"swaps": 0}

    def the_sibling_lands_this_very_work(args, **kwargs):
        swap = list(args[:1]) == ["update-ref"] and f"refs/heads/{target}" in args
        if swap and seen["swaps"] == 0:
            seen["swaps"] += 1
            git(repo, "update-ref", f"refs/heads/{target}", ticket.branch)
        return real(args, **kwargs)

    monkeypatch.setattr(integration_branch_moves, "run_git", the_sibling_lands_this_very_work)

    result = land_ticket(session, ticket, workspace)

    assert seen["swaps"] == 1
    assert result.ok, result.detail
    assert _sha(repo, target) == _sha(repo, ticket.branch)


def test_a_swap_refused_with_the_ref_unmoved_is_not_retried(repo):
    """AC5's last half: a refusal that is not a race must not hide behind four attempts."""
    tip = _sha(repo, "main")
    refusal = MergeOutcome(ok=False, detail="a worktree has it checked out")

    assert not lost_to_a_sibling(
        repo, "main", compared_against=tip, outcome=refusal, verification_refused=False
    )


def test_a_conflict_and_a_refused_verification_are_never_retried(repo):
    """AC5: the other two halves, each naming the loss it prevents."""
    moved = commit_on(repo, "main", "moved.txt", "moved\n")
    stale = git(repo, "rev-parse", f"{moved}~1").stdout.strip()
    conflict = MergeOutcome(ok=False, detail="conflict", conflicted_files=("shared.txt",))
    refused = MergeOutcome(ok=False, detail="verification refused")

    assert not lost_to_a_sibling(
        repo, "main", compared_against=stale, outcome=conflict, verification_refused=False
    )
    assert not lost_to_a_sibling(
        repo, "main", compared_against=stale, outcome=refused, verification_refused=True
    )
    # The same refusal, with neither half tripping, IS a race.
    assert lost_to_a_sibling(
        repo,
        "main",
        compared_against=stale,
        outcome=MergeOutcome(ok=False, detail="cannot lock ref"),
        verification_refused=False,
    )


def test_the_lease_carries_the_sha_the_landing_compared_against(
    session, workspace, repo, milestone, monkeypatch
):
    """AC8: an explicit compare-and-swap, not a bare force-with-lease."""
    ticket, target = _ticket_with_work(session, workspace, repo, milestone, "lg-race-6")
    tip_read = _sha(repo, target)
    leases: list[tuple[str, ...]] = []
    real = integration_branch_moves.run_git

    def recording(args, **kwargs):
        if list(args[:1]) == ["update-ref"] and f"refs/heads/{target}" in args:
            leases.append(tuple(args))
        return real(args, **kwargs)

    monkeypatch.setattr(integration_branch_moves, "run_git", recording)

    result = land_ticket(session, ticket, workspace)

    assert result.ok, result.detail
    assert leases, "the swap was never made"
    assert leases[-1][-1] == tip_read, "the old value is the sha this landing read"
    assert leases[-1][-2] == result.landed_sha


def test_a_ref_advanced_between_the_read_and_the_swap_is_refused_by_git(repo):
    """AC8's second half: the lease is git's to enforce, not ours to assume."""
    tip = _sha(repo, "main")
    commit_on(repo, "main", "advanced.txt", "advanced\n")

    refused = subprocess.run(
        ["git", "update-ref", "refs/heads/main", tip, tip],
        cwd=repo,
        capture_output=True,
        text=True,
    )

    assert refused.returncode != 0
    assert "cannot lock ref" in (refused.stderr + refused.stdout)
