"""Worktrees are retired when the ticket ends, and after a crash.

The failure this closes is "server restart kills mid-run orchestration": the
row said active, the process that owned it was gone, and nothing ever looked
again. The counterpart rule is that a crash must not cost work — a tree with
uncommitted changes is kept, and a tree whose ticket is still unfinished is
left for the resume path.
"""

import logging
import subprocess
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import (
    AgentRun,
    ProcessState,
    RunStatus,
    Ticket,
    TicketState,
    Workspace,
    Worktree,
    WorktreeState,
)
from loregarden.services import worktree_lifecycle
from loregarden.services.directory_release import DirectoryReleaseFailed
from loregarden.services.git_subprocess import run_git
from loregarden.services.process_identity import BootIdentityUnavailable
from loregarden.services.ticket_worktree import resolve_execution_root
from loregarden.services.worktree_lifecycle import (
    KeepReason,
    RemovalFailure,
    RetirementOutcome,
    reconcile_worktrees,
    release_ticket_worktree,
    retire_worktree,
)
from loregarden.services.worktree_receipt import Unresolved
from sqlmodel import Session, select
from tests.worktree_helpers import git, grant_receipt, make_repo


def _commit_in(path: Path, name: str = "work.txt") -> None:
    """Put a commit on the worktree's branch — the thing that outlives removal."""
    (path / name).write_text("real work\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "work")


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


def _ticket(session, workspace, external_id="LG-1"):
    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id,
        title="Add the thing",
        branch=f"loregarden/{external_id.lower()}",
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _tree_for(session, workspace, ticket):
    run = AgentRun(
        run_code=f"run-{ticket.external_id}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return resolve_execution_root(session, run, ticket, workspace)


def _row(session, ticket):
    return session.exec(
        Worktree.__table__.select().where(Worktree.__table__.c.ticket_id == ticket.id)
    ).first()


def test_finishing_a_ticket_removes_its_worktree(session, workspace):
    """The intended path: the work is committed to the branch, so only the
    checkout is thrown away and the commits stay in the object store."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    # lg-external-harness-1026: removing a checkout now has one more premise —
    # a recorded receipt that the work landed — so this fixture has to earn one.
    grant_receipt(session, ticket, Path(workspace.repo_path))
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is True
    assert not path.exists()
    assert _row(session, ticket).state == WorktreeState.CLEANUP.value


def test_an_unfinished_ticket_keeps_its_worktree(session, workspace):
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)

    assert release_ticket_worktree(session, ticket) is False
    assert path.is_dir()


def test_uncommitted_work_is_never_deleted(session, workspace):
    """Marking a ticket done by hand while an agent's edits sit unstaged must
    not throw those edits away."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    (path / "unsaved.txt").write_text("not committed\n")
    ticket.state = TicketState.WONT_DO
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is False
    assert (path / "unsaved.txt").exists()


def test_startup_settles_a_row_whose_directory_is_gone(session, workspace):
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(path)],
        cwd=session.get(Workspace, workspace.id).repo_path,
        check=True,
        capture_output=True,
    )

    assert reconcile_worktrees(session) == 1
    assert _row(session, ticket).state == WorktreeState.CLEANUP.value


def test_startup_removes_the_tree_of_a_ticket_that_finished(session, workspace):
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    # lg-external-harness-1026: removing a checkout now has one more premise —
    # a recorded receipt that the work landed — so this fixture has to earn one.
    grant_receipt(session, ticket, Path(workspace.repo_path))
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert reconcile_worktrees(session) == 1
    assert not path.exists()


def test_a_tracked_modification_is_never_deleted(session, workspace):
    """The untracked case has a sibling: an agent editing a file that already
    existed leaves nothing new on disk to notice, only a changed one."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    (path / "seed.txt").write_text("edited, never committed\n")
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is False
    assert (path / "seed.txt").read_text() == "edited, never committed\n"


def test_untracked_work_survives_a_repo_that_hides_untracked_files(session, workspace):
    """`status.showUntrackedFiles=no` turns a bare `--porcelain` into a rubber
    stamp: git reports a clean tree while the agent's new files sit in it."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    git(path, "config", "status.showUntrackedFiles", "no")
    (path / "brand-new.py").write_text("never committed\n")
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is False
    assert (path / "brand-new.py").exists()


def test_a_branch_with_nothing_committed_is_never_retired(session, workspace):
    """The external-harness shape: the tree is clean because nothing was ever
    written back, and the branch carries no commits, so the object store would
    hold nothing after the checkout went. Refuse rather than assume."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is False
    assert path.is_dir()
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value


def test_startup_keeps_a_finished_tickets_tree_when_nothing_was_committed(session, workspace):
    """Reconciliation retires on the same signal and needs the same proof."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert reconcile_worktrees(session) == 0
    assert path.is_dir()
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value


def test_startup_reports_every_kept_tree_in_one_grouped_record(session, workspace, caplog):
    """A restart keeping many trees says so once, grouped by why, not once per tree."""
    dirty_ticket = _ticket(session, workspace, external_id="LG-1")
    dirty = _tree_for(session, workspace, dirty_ticket)
    # Receipt-first (AC1): without one every tree below would be kept for
    # NO_RECEIPT, and the ordering *among the shape premises* — which is what
    # this test is about — would never be reached.
    grant_receipt(session, dirty_ticket, Path(workspace.repo_path))
    (dirty / "unsaved.txt").write_text("not committed\n")
    empty_ticket = _ticket(session, workspace, external_id="LG-2")
    empty = _tree_for(session, workspace, empty_ticket)
    grant_receipt(session, empty_ticket, Path(workspace.repo_path))
    for ticket in (dirty_ticket, empty_ticket):
        ticket.state = TicketState.DONE
        session.add(ticket)
    session.commit()

    with caplog.at_level(logging.WARNING, logger="loregarden.services.worktree_lifecycle"):
        assert reconcile_worktrees(session) == 0

    assert len(caplog.records) == 1
    summary = caplog.records[0].getMessage().splitlines()
    uncommitted = summary.index(f"  {KeepReason.UNCOMMITTED.value} (1):")
    nothing = summary.index(f"  {KeepReason.NOTHING_COMMITTED.value} (1):")
    assert str(dirty) in summary[uncommitted + 1]
    assert str(empty) in summary[nothing + 1]


def test_startup_leaves_a_live_ticket_alone_so_the_resume_finds_its_work(session, workspace):
    """The crash-and-restart case: the run died, the tree survived, and the
    resume path needs it exactly as it was."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    (path / "half-done.txt").write_text("survived the crash\n")

    assert reconcile_worktrees(session) == 0
    assert (Path(path) / "half-done.txt").exists()
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value


def test_a_commit_on_a_detached_head_counts_for_nothing(session, workspace):
    """The commit count is asked of the branch, not of the tree's HEAD: a commit
    made while HEAD is detached has no branch ref keeping it reachable, so
    removing the checkout would strand it exactly as deleting uncommitted work
    would."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    git(path, "checkout", "-q", "--detach")
    _commit_in(path, "detached.txt")
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is False
    assert (path / "detached.txt").exists()
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value


def test_a_branch_whose_base_cannot_be_resolved_is_never_retired(session, workspace):
    """An unprovable premise is not a satisfied one. The branch this worktree was
    cut from is gone, so nothing can prove the branch's commits would outlive the
    checkout — and a tree that cannot be proved safe to delete is kept."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    row = session.exec(select(Worktree).where(Worktree.ticket_id == ticket.id)).one()
    row.parent_branch = "release/deleted-after-the-merge"
    session.add(row)
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is False
    assert path.is_dir()
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value


def test_a_checkout_git_cannot_read_is_never_retired(session, workspace):
    """The dirty check fails closed: a `git status` that exits non-zero means we
    cannot tell what the tree holds, which is not a licence to delete it. A
    corrupt index is the shape a crash mid-write leaves, and it is the case where
    everything else about the tree still looks retirable."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    admin = Path(git(path, "rev-parse", "--absolute-git-dir").stdout.strip())
    (admin / "index").write_bytes(b"not an index")
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is False
    assert (path / "work.txt").exists()
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value


def test_a_tree_that_is_both_dirty_and_empty_names_the_condition_an_operator_can_act_on(
    session, workspace, caplog
):
    """Both premises fail at once — the external-harness shape with edits still
    in it. The operator needs the reason that tells them what to do, and
    "uncommitted changes" is that one: it says the tree holds work to commit,
    where "no commits beyond its base" would send them to look at a branch whose
    emptiness is a consequence rather than the cause."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    # Receipt-first (AC1): without one every tree below would be kept for
    # NO_RECEIPT, and the ordering *among the shape premises* — which is what
    # this test is about — would never be reached.
    grant_receipt(session, ticket, Path(workspace.repo_path))
    (path / "unsaved.txt").write_text("not committed\n")

    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    with caplog.at_level(logging.WARNING, logger="loregarden.services.worktree_lifecycle"):
        assert release_ticket_worktree(session, ticket) is False

    assert (path / "unsaved.txt").exists()
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value
    assert KeepReason.UNCOMMITTED.value in caplog.text
    assert KeepReason.NOTHING_COMMITTED.value not in caplog.text


def test_startup_judges_every_tree_independently_in_one_pass(session, workspace):
    """A kept tree must not stop the pass, and a retired one must not sweep its
    neighbours along. Four trees in the four states reconciliation can meet, in
    an order that puts a refusal first: a single `break` where the loop means
    `continue`, or a reason read from the previous row, shows up here and nowhere
    in the single-tree tests."""
    dirty_ticket = _ticket(session, workspace, external_id="LG-DIRTY")
    dirty = _tree_for(session, workspace, dirty_ticket)
    (dirty / "unsaved.txt").write_text("not committed\n")

    committed_ticket = _ticket(session, workspace, external_id="LG-COMMITTED")
    committed = _tree_for(session, workspace, committed_ticket)
    _commit_in(committed)
    grant_receipt(session, committed_ticket, Path(workspace.repo_path))

    empty_ticket = _ticket(session, workspace, external_id="LG-EMPTY")
    empty = _tree_for(session, workspace, empty_ticket)

    gone_ticket = _ticket(session, workspace, external_id="LG-GONE")
    gone = _tree_for(session, workspace, gone_ticket)
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(gone)],
        cwd=session.get(Workspace, workspace.id).repo_path,
        check=True,
        capture_output=True,
    )

    for ticket in (dirty_ticket, committed_ticket, empty_ticket, gone_ticket):
        ticket.state = TicketState.DONE
        session.add(ticket)
    session.commit()

    # The committed tree and the vanished row, and only those two.
    assert reconcile_worktrees(session) == 2

    assert (dirty / "unsaved.txt").exists()
    assert _row(session, dirty_ticket).state == WorktreeState.ACTIVE.value
    assert empty.is_dir()
    assert _row(session, empty_ticket).state == WorktreeState.ACTIVE.value
    assert not committed.exists()
    assert _row(session, committed_ticket).state == WorktreeState.CLEANUP.value
    assert _row(session, gone_ticket).state == WorktreeState.CLEANUP.value


def test_a_refusal_repeated_leaves_the_row_exactly_as_it_found_it(session, workspace):
    """`_settle_manual_state_change` calls this on every state write, so a
    finished ticket somebody touches twice reaches it twice. A refusal that
    moved the row out of ACTIVE on the way out would hand the second call a tree
    reconciliation no longer looks at, and the work would stop being reported as
    kept while still sitting on disk."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    (path / "unsaved.txt").write_text("not committed\n")
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    for _ in range(3):
        assert release_ticket_worktree(session, ticket) is False
        assert (path / "unsaved.txt").read_text() == "not committed\n"
        assert _row(session, ticket).state == WorktreeState.ACTIVE.value

    # And reconciliation still sees it, which is what keeps it reported.
    assert reconcile_worktrees(session) == 0
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value


def test_a_row_whose_directory_already_went_is_still_settled(session, workspace):
    """The guard is about work on disk, so where there is no disk there is
    nothing to guard. A precondition that refused this case instead would pin
    the row at ACTIVE forever — the leaked-row failure this module was written
    to close — and reconciliation would report it as kept work every boot."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(path)],
        cwd=session.get(Workspace, workspace.id).repo_path,
        check=True,
        capture_output=True,
    )
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is True
    assert _row(session, ticket).state == WorktreeState.CLEANUP.value


# --------------------------------------------------------------------------
# HEAD against every ref — "does anything die when we remove this checkout?"
#
# The premises above ask whether anything *survives* removing a checkout, and
# that question is correctly asked of the branch. These ask the other one, of
# HEAD: an interrupted rebase, a bisect, or a bare `checkout --detach` followed
# by a commit leaves a commit that no branch, tag or remote ref can reach, and
# both of the branch-shaped premises hold while it sits there.
# --------------------------------------------------------------------------


def _detach_and_commit(path: Path, name: str) -> str:
    """Move HEAD off the branch and commit there. Returns the stranded commit."""
    git(path, "checkout", "-q", "--detach")
    (path / name).write_text("committed off the branch\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", f"{name}, nowhere to land")
    return git(path, "rev-parse", "HEAD").stdout.strip()


def test_a_commit_only_the_checkout_can_reach_is_never_deleted(session, workspace):
    """The shape an interrupted `git rebase` or a `git bisect` leaves behind.

    Both branch-shaped premises are genuinely satisfied — the tree is clean and
    the branch holds a commit its base does not — so the checkout looks finished
    from outside. What neither premise sees is that HEAD has moved off the branch
    and taken a commit with it, which removing the checkout would strand exactly
    as deleting uncommitted work would.

    Moved here from `test_open_defect_repros.py`, where it was the open repro for
    this ticket; the fix makes it a permanent regression test for this surface.
    """
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    stranded = _detach_and_commit(path, "more.txt")
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is False
    assert path.is_dir()
    assert (path / "more.txt").exists()
    assert git(path, "rev-parse", "HEAD").stdout.strip() == stranded
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value


def test_a_stranded_head_is_reported_ahead_of_an_empty_branch(session, workspace, caplog):
    """The one shape both the new premise and the empty-branch premise claim, so
    it is the only place the cascade's order is observable: HEAD carries a commit
    *and* the branch carries none beyond its base.

    The reason an operator is given has to be the one they can act on. "a commit
    no branch or tag reaches" tells them to put a branch on it; "no commits
    beyond its base" is true, and sends them to inspect a branch whose emptiness
    is a consequence rather than the cause — the same call this module already
    made for a tree that is both dirty and empty.
    """
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    # Receipt-first (AC1): without one every tree below would be kept for
    # NO_RECEIPT, and the ordering *among the shape premises* — which is what
    # this test is about — would never be reached.
    grant_receipt(session, ticket, Path(workspace.repo_path))
    _detach_and_commit(path, "stranded.txt")
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    with caplog.at_level(logging.WARNING, logger="loregarden.services.worktree_lifecycle"):
        assert reconcile_worktrees(session) == 0

    assert path.is_dir()
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value
    summary = caplog.records[0].getMessage().splitlines()
    stranded = summary.index(f"  {KeepReason.STRANDED_HEAD.value} (1):")
    assert str(path) in summary[stranded + 1]
    assert f"  {KeepReason.NOTHING_COMMITTED.value} (1):" not in summary


def test_a_checkout_detached_at_a_branch_tip_is_still_retired(session, workspace):
    """The `git bisect` / `git checkout --detach` shape, with no commit of its own.

    This is what separates asking HEAD *against every ref* from asking the much
    easier question "is HEAD detached". Nothing here is unreachable: HEAD is the
    branch tip. Refusing this shape would keep every bisected checkout forever,
    which is the leak this module exists to stop.
    """
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    git(path, "checkout", "-q", "--detach")
    # lg-external-harness-1026: removing a checkout now has one more premise —
    # a recorded receipt that the work landed — so this fixture has to earn one.
    grant_receipt(session, ticket, Path(workspace.repo_path))
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is True
    assert not path.exists()
    assert _row(session, ticket).state == WorktreeState.CLEANUP.value


def test_a_detached_commit_a_tag_can_reach_is_retired(session, workspace):
    """A tag is a ref, and a ref is what keeps a commit reachable once the
    checkout is gone. The question is reachability, not attachment, so a tagged
    detached commit is retired and the commit survives in the object store —
    which is the whole argument for removing any checkout."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    stranded = _detach_and_commit(path, "more.txt")
    git(path, "tag", "keep-the-rebase")
    # lg-external-harness-1026: removing a checkout now has one more premise —
    # a recorded receipt that the work landed — so this fixture has to earn one.
    grant_receipt(session, ticket, Path(workspace.repo_path))
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is True
    assert not path.exists()
    repo_path = session.get(Workspace, workspace.id).repo_path
    assert git(repo_path, "cat-file", "-t", stranded).stdout.strip() == "commit"


def test_a_checkout_whose_refs_git_cannot_list_is_never_retired(session, workspace):
    """The new premise fails closed, like the two beside it.

    A ref pointing at an object the repository does not have is the shape a
    crash mid-write leaves, and it is the case where everything else still looks
    retirable: `git status` reports a clean tree and the branch's own commit
    count is readable, while enumerating refs exits non-zero. An unprovable
    premise is not a satisfied one, so the checkout stays.
    """
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    admin = Path(common.stdout.strip())
    (admin / "refs" / "heads" / "broken").write_text("deadbeef" * 5 + "\n")
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is False
    assert (path / "work.txt").exists()
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value


# --------------------------------------------------------------------------
# Adversarial cover for the third premise: the question it asks git, the
# answers it refuses to trust, where it sits in the cascade, and the shapes it
# must *not* claim.
# --------------------------------------------------------------------------


def _argv(call: mock._Call) -> list[str]:
    """The git arguments of a recorded `run_git` call, however it was passed."""
    args = call.args[0] if call.args else call.kwargs["args"]
    return list(args)


#: The one question AC2 pins. Any other spelling answers 0 for the shape this
#: module is guarding against (`--not --all` includes HEAD itself) or over-
#: refuses a shape some ref still reaches (dropping `--tags`/`--remotes`).
REF_REACH_ARGV = [
    "rev-list",
    "--count",
    "HEAD",
    "--not",
    "--branches",
    "--tags",
    "--remotes",
]


def _is_ref_reach(argv: list[str]) -> bool:
    """Loose match on "HEAD against other refs", whatever form it took.

    Deliberately not `== REF_REACH_ARGV`: a stub keyed on the exact spelling
    would quietly stop firing for a wrong one, and a test whose mutation stops
    being applied passes for the wrong reason. `_has_preserved_commits`' own
    `rev-list base..branch` is excluded — it has no `--not` and no bare `HEAD`.
    """
    return argv[:1] == ["rev-list"] and "--not" in argv and "HEAD" in argv


def test_the_premise_asks_git_which_commits_only_this_checkout_reaches(session, workspace):
    """The exact question, asked of the checkout, in the one form that answers it.

    `--remotes` is otherwise inert under test (the fixture repos have no remote)
    and `--tags`'s only behavioural cover is one shape, so the form itself is
    pinned here: every near-miss spelling is wrong in a way no fixture shows.
    `HEAD --not --all` answers 0 for this very tree because `--all` includes
    HEAD; dropping `--branches` claims every ordinary checkout.
    """
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    _detach_and_commit(path, "more.txt")
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    with mock.patch.object(worktree_lifecycle, "run_git", wraps=run_git) as spy:
        assert release_ticket_worktree(session, ticket) is False

    asked = [call for call in spy.call_args_list if _argv(call) == REF_REACH_ARGV]
    assert len(asked) == 1, [_argv(call) for call in spy.call_args_list]
    assert asked[0].kwargs["cwd"] == str(path)
    assert asked[0].kwargs["check"] is False


def test_a_ref_count_git_answers_with_something_other_than_a_number_keeps_the_tree(
    session, workspace, caplog
):
    """Fail closed on a zero exit whose stdout is not a count.

    The sibling premises both refuse what they cannot prove, and `--count`
    printing something unparseable is the half of that rule no repository state
    can reach: a broken ref makes `rev-list` exit non-zero, never exit 0 with
    prose. So the answer is substituted directly, on an otherwise perfectly
    retirable tree — clean, attached HEAD, a commit on the branch — leaving the
    unreadable count as the only thing standing between it and deletion. A
    truthy-stdout read, or `int(...)` wrapped in a swallowed except, keeps
    nothing and deletes this tree.
    """
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    def unreadable_count(args, **kwargs):
        if _is_ref_reach(list(args)):
            return subprocess.CompletedProcess(
                list(args), 0, "warning: refs/heads/wip does not point to a valid object\n", ""
            )
        return run_git(args, **kwargs)

    with (
        mock.patch.object(worktree_lifecycle, "run_git", side_effect=unreadable_count) as spy,
        caplog.at_level(logging.WARNING, logger="loregarden.services.worktree_lifecycle"),
    ):
        assert release_ticket_worktree(session, ticket) is False

    # The substitution really was applied — otherwise this test would pass on a
    # tree nothing was ever done to.
    assert [call for call in spy.call_args_list if _is_ref_reach(_argv(call))]
    assert (path / "work.txt").exists()
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value
    assert KeepReason.STRANDED_HEAD.value in caplog.text


def test_a_tree_that_is_both_dirty_and_stranded_names_the_work_that_has_no_commit(
    session, workspace, caplog
):
    """Order, at the top of the cascade this time.

    An interrupted rebase that also left edits behind satisfies two refusals at
    once. The one worth saying is the uncommitted work: that is what removing
    the checkout would destroy outright, where the stranded commit survives in
    the object store and only loses its last reference. Running the new premise
    first would report a recoverable loss and stay silent about the total one.
    """
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    # Receipt-first (AC1): without one every tree below would be kept for
    # NO_RECEIPT, and the ordering *among the shape premises* — which is what
    # this test is about — would never be reached.
    grant_receipt(session, ticket, Path(workspace.repo_path))
    _detach_and_commit(path, "more.txt")
    (path / "still_unsaved.txt").write_text("not committed anywhere\n")
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    with caplog.at_level(logging.WARNING, logger="loregarden.services.worktree_lifecycle"):
        assert release_ticket_worktree(session, ticket) is False

    assert (path / "still_unsaved.txt").exists()
    assert (path / "more.txt").exists()
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value
    assert KeepReason.UNCOMMITTED.value in caplog.text
    assert KeepReason.STRANDED_HEAD.value not in caplog.text


def test_a_checkout_detached_at_an_ancestor_is_still_retired(session, workspace):
    """What `git bisect` actually leaves: HEAD mid-history, not at the tip.

    A bisect run checks out a commit *between* the endpoints, so the
    detached-at-the-tip case is not the shape that leaks — this one is, and it
    is the one an implementation that compares HEAD against the branch tip, or
    merely asks "is HEAD detached", refuses forever. Nothing here is
    unreachable: every commit HEAD reaches, the branch reaches too.
    """
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path, "first.txt")
    _commit_in(path, "second.txt")
    git(path, "checkout", "-q", "--detach", "HEAD~1")
    # lg-external-harness-1026: removing a checkout now has one more premise —
    # a recorded receipt that the work landed — so this fixture has to earn one.
    grant_receipt(session, ticket, Path(workspace.repo_path))
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert release_ticket_worktree(session, ticket) is True
    assert not path.exists()
    assert _row(session, ticket).state == WorktreeState.CLEANUP.value


@pytest.mark.parametrize("reason", list(KeepReason), ids=lambda r: r.name)
def test_every_keep_reason_refuses_the_removal_and_says_so(session, workspace, reason, caplog):
    """The vocabulary, not a list of branches — including members not yet written.

    `retire_worktree`'s fallthrough is `cleanup_worktree`, so a `KeepReason`
    `_keep_reason` can return and `retire_worktree` has no branch for deletes
    the checkout it was meant to protect. Per-member `if`s pass every behavioural
    test in this module and still hold that hazard open for the next member;
    this parametrization grows with the enum, so the member added after this one
    cannot fall through silently. The reason is returned rather than a bare
    False, because the chat sweep has to report which premise fired, and the
    refusal is logged at `warning` — below that is reported nowhere.
    """
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    row = session.exec(select(Worktree).where(Worktree.ticket_id == ticket.id)).one()
    service = mock.MagicMock(spec=worktree_lifecycle.WorktreeService)

    with (
        mock.patch.object(worktree_lifecycle, "_keep_reason", return_value=reason),
        caplog.at_level(logging.WARNING, logger="loregarden.services.worktree_lifecycle"),
    ):
        outcome = retire_worktree(session, service, row)

    assert outcome.refusal is reason
    assert outcome.deleted_nothing is True
    assert outcome.parked_path == ""
    service.cleanup_worktree.assert_not_called()
    assert path.is_dir()
    refusals = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(refusals) == 1
    assert str(path) in refusals[0].getMessage()


def test_a_removal_that_failed_is_not_reported_as_a_release(session, workspace, caplog):
    """`release_ticket_worktree` answers False when the removal did not happen.

    Every premise holds, so the destructive step runs — and `cleanup_worktree`
    returns False, which it does for real when the path falls outside the
    worktree base or `worktree remove`/`rmtree` raises. The directory is still
    there and the row still owns it, so "removed" is the one answer this cannot
    give: a caller told True stops looking at a checkout nothing will ever reap.
    """
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    # lg-external-harness-1026: removing a checkout now has one more premise —
    # a recorded receipt that the work landed — so this fixture has to earn one.
    grant_receipt(session, ticket, Path(workspace.repo_path))
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    with (
        mock.patch.object(
            worktree_lifecycle.WorktreeService,
            "cleanup_worktree",
            side_effect=DirectoryReleaseFailed(
                "rmtree failed", uncleaned_path=str(path), parked_path=f"{path}.parked"
            ),
        ),
        caplog.at_level(logging.WARNING, logger="loregarden.services.worktree_lifecycle"),
    ):
        assert release_ticket_worktree(session, ticket) is False

    assert path.is_dir()
    assert _row(session, ticket).state == WorktreeState.ACTIVE.value
    assert str(path) in caplog.text


@pytest.mark.parametrize(
    ("failure", "expected"),
    [(None, None), ("raises", RemovalFailure.CLEANUP_FAILED)],
    ids=["cleanup_succeeded", "cleanup_failed"],
)
def test_a_checkout_no_premise_claims_is_handed_to_cleanup(session, workspace, failure, expected):
    """The other half of the inversion: refusing on `reason is not None` must not
    turn into refusing everything. With every premise satisfied the removal is
    attempted — and then the service's own answer decides. `None` means the
    checkout is gone; a removal that failed says so with a value of its own,
    because a caller told `None` would drop the row that still owns a directory
    on disk. `cleanup_worktree` returns False for real: for a path outside the
    worktree base, and for any exception out of `worktree remove`/`rmtree`."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    row = session.exec(select(Worktree).where(Worktree.ticket_id == ticket.id)).one()
    service = mock.MagicMock(spec=worktree_lifecycle.WorktreeService)
    if failure:
        service.cleanup_worktree.side_effect = DirectoryReleaseFailed(
            "rmtree failed", uncleaned_path=str(path), parked_path=str(path) + ".parked"
        )

    with mock.patch.object(worktree_lifecycle, "_keep_reason", return_value=None):
        outcome = retire_worktree(session, service, row)

    assert outcome.refusal is expected
    assert outcome.deleted_nothing is (expected is not None)
    service.cleanup_worktree.assert_called_once_with(row)
    # The stub did not actually remove it; the call is the assertion.
    assert path.is_dir()


# ===========================================================================
# lg-external-harness-1026 — the receipt gate, the carried answer, and
# uncertainty that keeps ownership.
# ===========================================================================


def _active_row(session, ticket) -> Worktree:
    return session.exec(select(Worktree).where(Worktree.ticket_id == ticket.id)).one()


def _service(session, workspace):
    return worktree_lifecycle._service_for(session, workspace.id)


def _finished(session, ticket):
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()
    return ticket


# ---------------------------------------------------------------------------
# AC1 — the receipt is consulted FIRST, before any premise about shape
# ---------------------------------------------------------------------------


def test_a_tree_with_no_receipt_is_refused_even_when_every_shape_premise_holds(session, workspace):
    """The ticket's subject, in one test.

    Committed, clean, a branch ahead of its base, HEAD on the branch — every
    observation of *shape* says this checkout is safe to delete, and that is
    exactly the inference the surveyed harness never makes. Nothing on record
    says the work finished, so the checkout stays.
    """
    ticket = _finished(session, _ticket(session, workspace))
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)

    outcome = retire_worktree(session, _service(session, workspace), _active_row(session, ticket))

    assert outcome.refusal is KeepReason.NO_RECEIPT
    assert outcome.deleted_nothing is True
    assert path.is_dir()
    assert (path / "work.txt").exists()


def test_the_receipt_is_asked_before_the_shape_premises_are(session, workspace):
    """Order, asserted where it is observable.

    A tree that is dirty *and* unlanded fails two premises. The receipt is the
    one consulted first, so it is the one reported — and the shape premises are
    never even run, because an unlanded tree's dirt is not what is keeping it.
    """
    ticket = _finished(session, _ticket(session, workspace))
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    (path / "unsaved.txt").write_text("not committed\n")

    with mock.patch.object(worktree_lifecycle, "_is_dirty") as dirty_probe:
        outcome = retire_worktree(
            session, _service(session, workspace), _active_row(session, ticket)
        )

    assert outcome.refusal is KeepReason.NO_RECEIPT
    dirty_probe.assert_not_called()


def test_a_landed_tree_that_every_premise_clears_is_removed(session, workspace):
    """The other direction, so the gate is not simply "refuse everything"."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    grant_receipt(session, ticket, Path(workspace.repo_path))
    _finished(session, ticket)

    outcome = retire_worktree(session, _service(session, workspace), _active_row(session, ticket))

    assert outcome.refusal is None
    assert outcome.deleted_nothing is False
    assert outcome.parked_path == ""
    assert not path.exists()


def test_a_row_whose_directory_is_already_gone_is_settled_without_a_receipt(session, workspace):
    """The degenerate case, and the one place "receipt first" must not mean
    "receipt before everything".

    There is no directory, so there is no destructive act to gate: settling the
    row destroys nothing. Refusing here would pin every leaked row at ACTIVE
    forever — the exact leak this module was written to close, re-opened by its
    own safety bar. The absence is established by `directory_state`, not by a
    premise about what the tree contains.
    """
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(path)],
        cwd=session.get(Workspace, workspace.id).repo_path,
        check=True,
        capture_output=True,
    )
    _finished(session, ticket)
    assert not path.exists()
    assert not ticket.landed_sha

    outcome = retire_worktree(session, _service(session, workspace), _active_row(session, ticket))

    assert outcome.refusal is None
    assert _row(session, ticket).state == WorktreeState.CLEANUP.value


# ---------------------------------------------------------------------------
# AC7 — the fail-open on an absent claim is bounded by the receipt
# ---------------------------------------------------------------------------


def test_an_empty_claim_with_no_receipt_is_still_refused(session, workspace):
    """The bound AC7 requires, written as the test it names.

    Reading an empty claim as "no claimant" is the one deliberate fail-open in
    this change, and on its own it would hand every pre-migration checkout to
    the reaper. It does not, because the claim is not the only premise: no
    receipt, no removal, whoever does or does not own the tree.
    """
    ticket = _finished(session, _ticket(session, workspace))
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    row = _active_row(session, ticket)
    row.claim_pid = ""
    row.claim_birth = ""
    row.claim_boot_id = ""
    session.add(row)
    session.commit()

    outcome = retire_worktree(session, _service(session, workspace), row)

    assert outcome.refusal is KeepReason.NO_RECEIPT
    assert path.is_dir()


def test_a_tree_a_live_claimant_still_holds_is_kept_even_with_a_receipt(session, workspace):
    """A receipt says the work finished. A live claimant says somebody is still
    in there. Both are premises and both must hold."""
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    grant_receipt(session, ticket, Path(workspace.repo_path))
    _finished(session, ticket)

    with mock.patch.object(worktree_lifecycle, "claim_is_live", return_value=ProcessState.ALIVE):
        outcome = retire_worktree(
            session, _service(session, workspace), _active_row(session, ticket)
        )

    assert outcome.refusal is KeepReason.CLAIMANT_LIVE
    assert path.is_dir()


# ---------------------------------------------------------------------------
# AC11 — uncertainty keeps ownership, and records itself
# ---------------------------------------------------------------------------


def test_the_new_premises_are_all_keep_reasons_and_removal_failure_stays_alone(session):
    """The vocabulary split, asserted rather than reviewed.

    `KeepReason` is premises. `RemovalFailure` means one thing and must keep
    meaning only that: every premise held and the removal did not work. A new
    premise filed under `RemovalFailure` would be grouped, reported and acted
    on as a broken disk.
    """
    members = {member.name for member in KeepReason}
    assert {
        "NO_RECEIPT",
        "RECEIPT_DOES_NOT_COVER",
        "CLAIM_UNPROVEN",
        "UNREADABLE",
        "CLAIMANT_LIVE",
    } <= members
    assert [member.name for member in RemovalFailure] == ["CLEANUP_FAILED"]


def test_a_stat_the_kernel_refuses_is_a_refusal_and_not_an_absence(session, workspace):
    """The crash-in-a-sweep failure, and the one it must not become.

    `directory_state` raises on EACCES rather than answering. At the decision
    site that becomes UNREADABLE: the tree is still owned, nothing is deleted,
    and the row records *why* nobody could tell. The two wrong answers are
    "absent" (which deletes) and an uncaught raise (which ends the sweep).
    """
    ticket = _finished(session, _ticket(session, workspace))
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    grant_receipt(session, ticket, Path(workspace.repo_path))

    with mock.patch.object(
        worktree_lifecycle,
        "directory_state",
        side_effect=PermissionError(13, "Permission denied"),
    ):
        outcome = retire_worktree(
            session, _service(session, workspace), _active_row(session, ticket)
        )

    assert outcome.refusal is KeepReason.UNREADABLE
    assert outcome.deleted_nothing is True
    assert path.is_dir()
    assert _active_row(session, ticket).unresolved_reason


def test_a_boot_stamp_that_cannot_be_read_is_a_refusal_not_a_free_pass(session, workspace):
    """`BootIdentityUnavailable` is caught here and nowhere else.

    Catching it inside `process_identity` would mean returning a value, and
    every value available is one an unset column compares equal to.
    """
    ticket = _finished(session, _ticket(session, workspace))
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    grant_receipt(session, ticket, Path(workspace.repo_path))

    with mock.patch.object(
        worktree_lifecycle, "claim_is_live", side_effect=BootIdentityUnavailable("no sysctl")
    ):
        outcome = retire_worktree(
            session, _service(session, workspace), _active_row(session, ticket)
        )

    assert outcome.refusal is KeepReason.CLAIM_UNPROVEN
    assert path.is_dir()
    assert _active_row(session, ticket).unresolved_reason


@pytest.mark.parametrize(
    "broken",
    [
        PermissionError(13, "Permission denied"),
        OSError(5, "Input/output error"),
        BootIdentityUnavailable("no sysctl"),
    ],
    ids=["eacces", "eio", "no-boot-stamp"],
)
def test_no_uncertainty_is_ever_answered_with_false_or_none(session, workspace, broken):
    """The rule, over every way of not knowing.

    "I could not find out" must never arrive as `False` or `None`, because both
    of those already mean something else here — and `None` in particular means
    *the checkout is gone*.
    """
    ticket = _finished(session, _ticket(session, workspace))
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    grant_receipt(session, ticket, Path(workspace.repo_path))

    target = "claim_is_live" if isinstance(broken, BootIdentityUnavailable) else "directory_state"
    with mock.patch.object(worktree_lifecycle, target, side_effect=broken):
        outcome = retire_worktree(
            session, _service(session, workspace), _active_row(session, ticket)
        )

    assert outcome.refusal is not None
    assert outcome.refusal is not False
    assert outcome.deleted_nothing is True
    assert path.is_dir()


def test_one_unreadable_tree_does_not_end_the_sweep(session, workspace):
    """An EACCES raised mid-loop must not cost the rest of the pass.

    This is the failure the stat helper actually buys (the spec measured that
    `pathlib` never swallowed EACCES in the first place): a raise out of
    `directory_state` inside `reconcile_worktrees` would abort the loop, and
    every worktree after the unreadable one would go unvisited — silently,
    because an aborted sweep and a clean sweep both end with no error.
    """
    unreadable_ticket = _ticket(session, workspace, external_id="LG-LOCKED")
    unreadable = _tree_for(session, workspace, unreadable_ticket)
    _commit_in(unreadable)
    grant_receipt(session, unreadable_ticket, Path(workspace.repo_path))

    retirable_ticket = _ticket(session, workspace, external_id="LG-OK")
    retirable = _tree_for(session, workspace, retirable_ticket)
    _commit_in(retirable)
    grant_receipt(session, retirable_ticket, Path(workspace.repo_path))

    for ticket in (unreadable_ticket, retirable_ticket):
        _finished(session, ticket)

    real_state = worktree_lifecycle.directory_state

    def refuse_the_locked_one(path, *args, **kwargs):
        if str(path) == str(unreadable):
            raise PermissionError(13, "Permission denied")
        return real_state(path, *args, **kwargs)

    with mock.patch.object(
        worktree_lifecycle, "directory_state", side_effect=refuse_the_locked_one
    ):
        settled = reconcile_worktrees(session)

    assert settled == 1, "the sweep kept going past the tree it could not read"
    assert unreadable.is_dir()
    assert not retirable.exists()
    assert _active_row(session, unreadable_ticket).unresolved_reason


def test_a_receipt_probe_whose_git_call_failed_refuses_and_records_it(session, workspace):
    ticket = _finished(session, _ticket(session, workspace))
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    grant_receipt(session, ticket, Path(workspace.repo_path))

    with mock.patch.object(
        worktree_lifecycle,
        "resolve_receipt",
        return_value=Unresolved(reason=KeepReason.NO_RECEIPT, detail="git could not be run"),
    ):
        outcome = retire_worktree(
            session, _service(session, workspace), _active_row(session, ticket)
        )

    assert outcome.refusal is KeepReason.NO_RECEIPT
    assert path.is_dir()
    assert "git could not be run" in _active_row(session, ticket).unresolved_reason


# ---------------------------------------------------------------------------
# AC12 — the answer carries the parked path, and is never a coerced bool
# ---------------------------------------------------------------------------


def test_the_outcome_is_frozen_and_refusal_is_none_means_only_that_it_is_gone(session, workspace):
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    grant_receipt(session, ticket, Path(workspace.repo_path))
    _finished(session, ticket)

    outcome = retire_worktree(session, _service(session, workspace), _active_row(session, ticket))

    assert isinstance(outcome, RetirementOutcome)
    with pytest.raises(Exception):
        outcome.refusal = KeepReason.UNCOMMITTED
    assert outcome.refusal is None
    assert not path.exists(), "refusal is None must mean the checkout is gone, and only that"


def test_a_failed_removal_answers_cleanup_failed_with_the_parked_path(session, workspace):
    """Never `refusal=None`, and never without saying where the bytes went.

    The parked path is the whole recovery procedure for an operator: the
    directory is not where its row says it is, and only this string knows where
    it is instead.
    """
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    grant_receipt(session, ticket, Path(workspace.repo_path))
    _finished(session, ticket)
    parked = f"{path}.parked-deadbeef"

    with mock.patch.object(
        worktree_lifecycle.WorktreeService,
        "cleanup_worktree",
        side_effect=DirectoryReleaseFailed(
            "rmtree failed", uncleaned_path=str(path), parked_path=parked
        ),
    ):
        outcome = retire_worktree(
            session, _service(session, workspace), _active_row(session, ticket)
        )

    assert outcome.refusal is RemovalFailure.CLEANUP_FAILED
    assert outcome.refusal is not None
    assert outcome.deleted_nothing is True
    assert outcome.parked_path == parked
    assert _active_row(session, ticket).parked_at == parked
    assert _active_row(session, ticket).unresolved_reason


def test_the_outcome_is_built_by_branching_and_never_by_coercing_a_truthy_value(session, workspace):
    """A `Mock()` is truthy, and so is every object a service could return.

    `deleted_nothing=bool(not removed)` passes every behavioural test above and
    silently becomes wrong the day the removal path returns something other
    than a bool. The outcome is constructed from which branch ran, so a truthy
    stand-in cannot make a refusal look like a success.
    """
    ticket = _finished(session, _ticket(session, workspace))
    path = _tree_for(session, workspace, ticket)
    row = _active_row(session, ticket)
    service = mock.MagicMock(spec=worktree_lifecycle.WorktreeService)
    service.cleanup_worktree.return_value = mock.Mock()  # truthy, and meaningless

    with mock.patch.object(worktree_lifecycle, "_keep_reason", return_value=KeepReason.NO_RECEIPT):
        refused = retire_worktree(session, service, row)
    assert refused.refusal is KeepReason.NO_RECEIPT
    assert refused.deleted_nothing is True

    with mock.patch.object(worktree_lifecycle, "_keep_reason", return_value=None):
        removed = retire_worktree(session, service, row)
    assert removed.refusal is None
    assert removed.deleted_nothing is False
    assert path.is_dir()  # the stub removed nothing; the branch is the assertion


def test_there_is_no_force_or_override_or_receipts_off_switch_anywhere(session):
    """The forbidden dual code path, and a `--force` on a safety bar in one.

    A gate with a way around it is a gate nobody has to argue with. The first
    time a sweep is inconvenient, the switch is what gets used, and the defect
    this ticket closes comes back wearing a flag.
    """
    import inspect

    from loregarden.services import directory_release, worktree_receipt

    for module in (worktree_lifecycle, worktree_receipt, directory_release):
        source = inspect.getsource(module)
        for banned in (
            "force=",
            "skip_receipt",
            "ignore_receipt",
            "receipts_off",
            "no_receipt_check",
        ):
            assert banned not in source, f"{module.__name__} offers a way past the gate: {banned}"

    for name in ("retire_worktree", "release_ticket_worktree", "release_chat_worktree"):
        parameters = inspect.signature(getattr(worktree_lifecycle, name)).parameters
        assert not any("force" in p or "override" in p or "receipt" in p for p in parameters), (
            f"{name} takes an argument that could turn the gate off: {list(parameters)}"
        )


# ---------------------------------------------------------------------------
# AC13 — every refusal says what it did not delete, and names what it parked
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("reason", list(KeepReason), ids=lambda r: r.name)
def test_every_keep_reason_s_returned_detail_says_nothing_was_deleted(session, workspace, reason):
    """Asserted on the RETURNED message, never on a log record and never on a
    docstring. The operator reads the answer, not the source."""
    ticket = _finished(session, _ticket(session, workspace))
    path = _tree_for(session, workspace, ticket)
    row = _active_row(session, ticket)
    service = mock.MagicMock(spec=worktree_lifecycle.WorktreeService)

    with mock.patch.object(worktree_lifecycle, "_keep_reason", return_value=reason):
        outcome = retire_worktree(session, service, row)

    assert outcome.detail
    lowered = outcome.detail.lower()
    assert "nothing" in lowered and "delet" in lowered, (
        f"{reason.name} does not say nothing was deleted: {outcome.detail!r}"
    )
    assert str(path) in outcome.detail, f"{reason.name} does not name the tree it kept"


def test_the_no_receipt_detail_names_both_verbs_that_write_a_receipt(session, workspace):
    """The operator's only exit from a tree the gate will otherwise keep forever.

    A tree whose ticket reached a terminal state without landing or publishing
    never earns a receipt on its own. That refusal *is* this family's fix
    (lg-external-harness-489) — and it is only humane if the message says which
    two verbs end it.
    """
    ticket = _finished(session, _ticket(session, workspace))
    _tree_for(session, workspace, ticket)
    row = _active_row(session, ticket)
    service = mock.MagicMock(spec=worktree_lifecycle.WorktreeService)

    with mock.patch.object(worktree_lifecycle, "_keep_reason", return_value=KeepReason.NO_RECEIPT):
        detail = retire_worktree(session, service, row).detail

    lowered = detail.lower()
    assert "land" in lowered, "the refusal does not name landing the branch"
    assert "publish" in lowered, "the refusal does not name publishing the tree"


def test_each_member_s_detail_is_its_own_and_repeats_no_neighbour_s_sentence(session, workspace):
    """One shared sentence for five reasons is five reasons nobody can tell
    apart, which is the state this gate replaces."""
    ticket = _finished(session, _ticket(session, workspace))
    _tree_for(session, workspace, ticket)
    row = _active_row(session, ticket)
    service = mock.MagicMock(spec=worktree_lifecycle.WorktreeService)

    details = {}
    for reason in list(KeepReason) + list(RemovalFailure):
        with mock.patch.object(worktree_lifecycle, "_keep_reason", return_value=reason):
            details[reason.name] = retire_worktree(session, service, row).detail

    assert len(set(details.values())) == len(details), f"duplicated wording: {details}"


def test_an_outcome_with_a_parked_path_names_it_and_says_the_checkout_is_still_owned(
    session, workspace
):
    ticket = _ticket(session, workspace)
    path = _tree_for(session, workspace, ticket)
    _commit_in(path)
    grant_receipt(session, ticket, Path(workspace.repo_path))
    _finished(session, ticket)
    parked = f"{path}.parked-cafebabe"

    with mock.patch.object(
        worktree_lifecycle.WorktreeService,
        "cleanup_worktree",
        side_effect=DirectoryReleaseFailed(
            "rmtree failed", uncleaned_path=str(path), parked_path=parked
        ),
    ):
        outcome = retire_worktree(
            session, _service(session, workspace), _active_row(session, ticket)
        )

    assert parked in outcome.detail
    assert "own" in outcome.detail.lower()
