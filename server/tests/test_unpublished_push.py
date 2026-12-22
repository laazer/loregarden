"""A branch on origin for a live ticket that nothing is grading (lg-carry-product-3387).

Several turns ended with a green push and no pull request, and the only thing
that found the branch was an agent reading a `/tmp` log. The detector reads the
remote ref, because a hand push leaves no other state.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

import pytest
from loregarden.models.domain import MergeQueueEntry, MergeQueueState, TicketState
from loregarden.models.domain.enums import utcnow
from loregarden.services import unpublished_push_invariant
from loregarden.services.unpublished_push_invariant import (
    EVERY_PUSHED_BRANCH_REACHES_A_PULL_REQUEST,
    pushed_branches_without_a_pull_request,
    unpublished_push_count,
)
from sqlmodel import Session
from tests.tree_publish_helpers import make_workspace, repo_with_remote
from tests.worktree_helpers import git, make_tree_ticket

TICKET = "lg-example-77"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "unpublished-push")


def _push_branch(
    repo, branch: str, *, trailer: str | None = TICKET, filename="w.txt", back_to="main"
) -> str:
    """A commit on `branch`, pushed to origin, with a `Ticket:` trailer by default."""
    git(repo, "checkout", "-q", "-b", branch)
    (repo / filename).write_text(f"work on {branch}\n")
    git(repo, "add", "-A")
    message = f"fix({branch}): work"
    if trailer is not None:
        message += f"\n\nTicket: {trailer}"
    git(repo, "commit", "-q", "-m", message)
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "push", "-q", "origin", f"{branch}:refs/heads/{branch}")
    git(repo, "fetch", "-q", "origin")
    git(repo, "checkout", "-q", back_to)
    return head


def _ticket(session, workspace, state=TicketState.IN_PROGRESS):
    ticket = make_tree_ticket(session, workspace, TICKET)
    ticket.state = state
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _entry(session, workspace, ticket, head: str, state=MergeQueueState.TESTING):
    entry = MergeQueueEntry(
        workspace_id=workspace.id,
        ticket_id=ticket.id,
        pr_number=7,
        head_sha=head,
        state=state,
        position=1,
    )
    session.add(entry)
    session.commit()
    return entry


def test_a_pushed_branch_with_no_entry_is_a_violation(session, workspace, repo):
    """The state the invariant exists for: on origin, ahead of main, ungraded."""
    ticket = _ticket(session, workspace)
    head = _push_branch(repo, "fix/ungraded")

    violations = pushed_branches_without_a_pull_request(session)

    assert [v.subject_id for v in violations] == ["origin/fix/ungraded"]
    assert violations[0].ticket_id == ticket.id
    assert head[:12] in violations[0].detail
    assert violations[0].entered_at is not None
    assert unpublished_push_count(session) == 1


def test_a_live_entry_on_the_head_grades_it(session, workspace, repo):
    ticket = _ticket(session, workspace)
    head = _push_branch(repo, "fix/graded")
    _entry(session, workspace, ticket, head)

    assert pushed_branches_without_a_pull_request(session) == []


def test_an_entry_on_a_commit_cut_from_the_head_grades_it(session, workspace, repo):
    """An integration branch is graded through the publish commit cut from it."""
    ticket = _ticket(session, workspace)
    head = _push_branch(repo, "integration/lg-example-77")
    git(repo, "checkout", "-q", "-b", "publish/x", head)
    (repo / "pub.txt").write_text("published\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "publish")
    descendant = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "checkout", "-q", "main")
    _entry(session, workspace, ticket, descendant)

    assert pushed_branches_without_a_pull_request(session) == []


def test_a_terminal_entry_is_not_grading_anything(session, workspace, repo):
    """A withdrawn entry left the branch exactly where it was: ungraded."""
    ticket = _ticket(session, workspace)
    head = _push_branch(repo, "fix/withdrawn")
    _entry(session, workspace, ticket, head, state=MergeQueueState.WITHDRAWN)

    assert [v.subject_id for v in pushed_branches_without_a_pull_request(session)] == [
        "origin/fix/withdrawn"
    ]


def test_a_done_tickets_branch_is_the_squash_leftover(session, workspace, repo):
    """Every landing leaves its branch behind; 400 of them are not findings."""
    _ticket(session, workspace, state=TicketState.DONE)
    _push_branch(repo, "fix/already-landed")

    assert pushed_branches_without_a_pull_request(session) == []


def test_a_branch_naming_no_ticket_is_not_read(session, workspace, repo):
    """The trailer is what separates a ticket's work from an abandoned branch."""
    _ticket(session, workspace)
    _push_branch(repo, "claude/abandoned", trailer=None)

    assert pushed_branches_without_a_pull_request(session) == []


def test_a_branch_naming_a_ticket_this_workspace_lacks_is_not_read(session, workspace, repo):
    _ticket(session, workspace)
    _push_branch(repo, "fix/other-workspace", trailer="lg-other-999")

    assert pushed_branches_without_a_pull_request(session) == []


def test_a_branch_merged_into_main_is_not_read(session, workspace, repo):
    """`--no-merged` is git's own answer; a fast-forwarded branch is on main."""
    _ticket(session, workspace)
    head = _push_branch(repo, "fix/merged")
    git(repo, "merge", "-q", "--ff-only", head)
    git(repo, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q", "origin")

    assert pushed_branches_without_a_pull_request(session) == []


def test_a_workspace_with_no_checkout_is_skipped(session, repo, tmp_path):
    """Nothing was pushed from a workspace that has no repository yet."""
    workspace = make_workspace(session, tmp_path / "not-a-repo", "no-checkout")
    _ticket(session, workspace)

    assert pushed_branches_without_a_pull_request(session) == []


@pytest.fixture(name="master_repo")
def master_repo_fixture(repo):
    """`repo` with `master` as its only default branch, here and on origin."""
    git(repo, "branch", "-m", "main", "master")
    git(repo, "push", "-q", "origin", "master:refs/heads/master")
    # The remote's own `main` goes too, or the next fetch brings `origin/main` back.
    remote = git(repo, "remote", "get-url", "origin").stdout.strip()
    git(Path(remote), "symbolic-ref", "HEAD", "refs/heads/master")
    git(repo, "push", "-q", "origin", "--delete", "main")
    git(repo, "remote", "set-head", "origin", "master")
    git(repo, "fetch", "-q", "--prune", "origin")
    assert "origin/main" not in git(repo, "branch", "-r").stdout
    return repo


def test_a_repository_whose_default_branch_is_master_is_read_against_it(
    session, workspace, master_repo, caplog
):
    """Read against `origin/main`, git failed and the branch was never reported."""
    ticket = _ticket(session, workspace)
    head = _push_branch(master_repo, "fix/on-master", back_to="master")

    with caplog.at_level(logging.WARNING, logger="loregarden.services.unpublished_push_invariant"):
        (violation,) = pushed_branches_without_a_pull_request(session)

    assert violation.subject_id == "origin/fix/on-master"
    assert violation.ticket_id == ticket.id
    assert f"ahead of origin/master at {head[:12]}" in violation.detail
    assert caplog.records == []


def test_an_entry_grades_a_branch_cut_from_master(session, workspace, master_repo):
    """The coverage read uses the same base: it grades one branch and leaves the other.

    The ungraded branch is what tells "graded" from git failing, which also
    reports nothing.
    """
    ticket = _ticket(session, workspace)
    _push_branch(master_repo, "fix/graded-on-master", back_to="master")
    git(master_repo, "checkout", "-q", "-b", "publish/on-master", "fix/graded-on-master")
    git(master_repo, "commit", "-q", "--allow-empty", "-m", "publish")
    publish_head = git(master_repo, "rev-parse", "HEAD").stdout.strip()
    _entry(session, workspace, ticket, publish_head)

    git(master_repo, "checkout", "-q", "master")
    _push_branch(master_repo, "fix/ungraded-on-master", back_to="master")

    violations = pushed_branches_without_a_pull_request(session)

    assert [v.subject_id for v in violations] == ["origin/fix/ungraded-on-master"]


def test_an_archived_workspace_is_not_read(session, workspace, repo, monkeypatch):
    """Archiving says a workspace is finished with; its branches are graded by nobody."""
    _ticket(session, workspace)
    _push_branch(repo, "fix/archived")
    workspace.archived_at = utcnow()
    session.add(workspace)
    session.commit()

    def unread(root, base):
        raise AssertionError(f"read the archived workspace's refs in {root}")

    monkeypatch.setattr("loregarden.services.unpublished_push_invariant._unmerged_refs", unread)

    assert pushed_branches_without_a_pull_request(session) == []


def test_a_repository_with_no_origin_is_skipped_without_a_warning(session, workspace, repo, caplog):
    """A local-only repository pushed nothing, and saying so every pass is noise."""
    _ticket(session, workspace)
    git(repo, "remote", "remove", "origin")

    with caplog.at_level(logging.WARNING, logger="loregarden.services.unpublished_push_invariant"):
        assert pushed_branches_without_a_pull_request(session) == []

    assert caplog.records == []


def test_git_failing_to_read_the_remote_is_undecided_and_says_so(
    session, workspace, repo, monkeypatch, caplog
):
    """Only an unset key means no origin; any other failure warns and decides nothing."""
    _ticket(session, workspace)
    _push_branch(repo, "fix/config-unreadable")
    real = unpublished_push_invariant.run_git

    def failing_config(args, **kwargs):
        if args[:1] == ["config"]:
            return subprocess.CompletedProcess(args, 128, "", "fatal: bad config line 1")
        return real(args, **kwargs)

    monkeypatch.setattr(unpublished_push_invariant, "run_git", failing_config)

    with caplog.at_level(logging.WARNING, logger="loregarden.services.unpublished_push_invariant"):
        assert pushed_branches_without_a_pull_request(session) == []

    assert any("bad config line 1" in r.getMessage() for r in caplog.records)


def test_git_failing_is_undecided_rather_than_empty(session, workspace, repo, monkeypatch, caplog):
    """A repository git cannot read says nothing about what is pushed from it."""
    _ticket(session, workspace)
    _push_branch(repo, "fix/unreadable")
    monkeypatch.setattr(
        "loregarden.services.unpublished_push_invariant._unmerged_refs", lambda root, base: None
    )

    assert pushed_branches_without_a_pull_request(session) == []


def test_the_invariant_is_report_only_and_says_what_a_person_does():
    """Opening a PR needs a body only the author can write, so nothing repairs it."""
    assert EVERY_PUSHED_BRANCH_REACHES_A_PULL_REQUEST.report_only
    assert "pull request" in EVERY_PUSHED_BRANCH_REACHES_A_PULL_REQUEST.unrepaired_action


def test_a_dotted_trailer_on_the_tip_names_the_ticket_it_meant(session, workspace, repo):
    """C9 at the call site, not just in the grep: the shared reader is the one that answers.

    *The weakness the grep test cannot see:* `TICKET_TRAILER` can be imported
    here and the old local ``^Ticket:\\s*(\\S+)\\s*$`` still be the thing
    `_candidates` calls. That spelling reads ``Ticket: lg-example-77.`` as
    `lg-example-77.`, which matches no ticket, so the branch is silently
    dropped and the invariant reports nothing — a green that looks like "no
    unpublished pushes" (lg-carry-product-3303).
    """
    ticket = _ticket(session, workspace)
    _push_branch(repo, "fix/dotted", trailer=f"{TICKET}.")

    violations = pushed_branches_without_a_pull_request(session)

    assert [v.subject_id for v in violations] == ["origin/fix/dotted"]
    assert violations[0].ticket_id == ticket.id


def test_a_tip_declaring_no_ticket_is_not_read_as_a_ticket_named_none(session, workspace, repo):
    """``Ticket: none`` is a real shape on main and declares no ticket.

    This one passes against origin/main too, and says so deliberately: the
    loose reader returns the literal ``none``, which resolves to no ticket and
    is dropped, so the end state is the same either way. It is a regression pin
    on that end state, not evidence of the defect — what kills the loose reader
    is the one-reader count in `test_ticket_trailer_reader.py`.
    """
    _ticket(session, workspace)
    _push_branch(repo, "claude/side-session", trailer="none")

    assert pushed_branches_without_a_pull_request(session) == []
