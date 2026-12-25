"""A land verification whose scratch holder is deleted mid-run ends as a verdict, not a traceback.

`lg-carry-product-3512`. The verifier cuts its checkout under
`$TMPDIR/loregarden-land-verify-<rand>/`, then waits in the capacity line —
28 minutes on 2026-12-25. Something removes that holder during the wait, and
`_announce`'s `FileNotFoundError` used to escape `publish_tree` through
`tree_publish_scheduler._publish_once`: the tree stayed unpublished, no publish
card named a cause, and the next landing repeated it. Nine cuts of
`lg-carry-product-817` ended that way.

Which writer deletes the holder is a separate job of that ticket; these tests
pin the half that holds however it is answered — a scratch that went is a
verification that could not run (`UNAVAILABLE`), naming the path, reported
through the publish's own card.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from loregarden.models.domain import WorkItemType, Workspace
from loregarden.services import land_verification
from loregarden.services.land_ticket import land_ticket
from loregarden.services.land_verification import ScratchGone, _announce
from loregarden.services.publish_tree import publish_tree
from loregarden.services.target_branch import resolve_target_branch
from sqlmodel import Session
from tests.tree_publish_helpers import repo_with_remote
from tests.worktree_helpers import commit_on, git, make_tree_ticket

PASSING_SUITE = "python3 -c 'print(\"42 passed\")'"
#: Push and commit, no PR: the publish under test is the cut and its verification.
VERIFYING = {
    "commit": True,
    "push": True,
    "open_pr": False,
    "land_verify_commands": [PASSING_SUITE, PASSING_SUITE],
}


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="scratch-gone", name="scratch-gone", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _landed_tree(session, workspace, repo):
    """A milestone with one child whose work has landed on the integration branch."""
    ms = make_tree_ticket(
        session,
        workspace,
        "ms",
        kind=WorkItemType.MILESTONE,
        git_automation_json=json.dumps(VERIFYING),
    )
    child = make_tree_ticket(session, workspace, "c1", parent=ms)
    target = resolve_target_branch(session, child, workspace, repo_root=repo)
    git(repo, "branch", child.branch, target)
    commit_on(repo, child.branch, "c1.txt", "child work\n")
    assert land_ticket(session, child, workspace).ok
    return ms, target


def _deleting_the_holder(monkeypatch, *, what: str) -> list[Path]:
    """Make `prepare_tree` remove the verification's scratch, as the unknown writer does.

    `what` is "holder" for the whole directory the progress file lives in, and
    "tree" for the checkout alone — the two orders the deletion can be seen in,
    and two different lines of the verifier read them.
    """
    gone: list[Path] = []
    real = land_verification.prepare_tree

    def prepare(repo_root, tree, workspace):
        environment = real(repo_root, tree, workspace)
        target = Path(tree) if what == "tree" else Path(tree).parent
        shutil.rmtree(target, ignore_errors=True)
        gone.append(target)
        return environment

    monkeypatch.setattr(land_verification, "prepare_tree", prepare)
    return gone


def test_a_publish_whose_scratch_holder_is_deleted_mid_run_is_refused_rather_than_crashing(
    session, workspace, repo, monkeypatch
):
    """The crash this ticket is named for: `publish_tree` must return, not raise."""
    ms, target = _landed_tree(session, workspace, repo)
    gone = _deleting_the_holder(monkeypatch, what="holder")

    outcome = publish_tree(session, ms, workspace)

    assert gone, "the test deleted nothing, so it proves nothing"
    assert not outcome.ok, f"a cut nothing verified must not be published: {outcome}"
    assert str(gone[0]) in outcome.detail, (
        f"the refusal must name the scratch that went: {outcome.detail!r}"
    )
    assert "removed while the verification was running" in outcome.detail, outcome.detail


def test_a_verification_whose_checkout_goes_between_commands_reports_unavailable(
    session, workspace, repo, monkeypatch
):
    """The checkout alone, with its holder still there: the command would otherwise
    start in a directory that is gone and report a shell error that reads like a
    failing suite — a claim about the code, from a fact about the machine."""
    ms, _target = _landed_tree(session, workspace, repo)
    gone = _deleting_the_holder(monkeypatch, what="tree")

    outcome = publish_tree(session, ms, workspace)

    assert gone and not outcome.ok, outcome
    assert str(gone[0].parent) in outcome.detail, (
        f"the refusal must name the scratch that went: {outcome.detail!r}"
    )
    assert "removed while the verification was running" in outcome.detail, (
        "without the guard the command starts in a directory that is gone and its shell "
        f"error is reported as the suite's word on the merge: {outcome.detail!r}"
    )


def test_a_vanished_holder_raises_scratch_gone_and_a_writable_one_never_does(tmp_path):
    """`_announce`'s own contract. Progress is bookkeeping on the lease: a holder
    that is there takes the write, and nothing else about that write may end a
    verification — only the holder being gone does, and that is not bookkeeping."""
    holder = tmp_path / "loregarden-land-verify-unit"
    holder.mkdir()
    progress = holder / "progress.json"

    _announce(progress, "installing the tree's environments")
    assert json.loads(progress.read_text())["step"] == "installing the tree's environments"

    shutil.rmtree(holder)
    with pytest.raises(ScratchGone) as raised:
        _announce(progress, "the suite (1/1)")
    assert str(holder) in str(raised.value)


def test_a_progress_write_that_fails_for_its_own_reason_does_not_end_the_verification(
    tmp_path, caplog
):
    """A full volume or a read-only holder costs the lease its latest step and
    nothing more: the verification is the work, the progress file is a report on it."""
    holder = tmp_path / "loregarden-land-verify-unwritable"
    holder.mkdir()
    # A directory where the staging file must be: the write fails, the holder stays.
    (holder / "progress.tmp").mkdir()

    _announce(holder / "progress.json", "the suite (1/1)")

    assert "could not record progress" in caplog.text
