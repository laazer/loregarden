"""A publish the base already holds records where the work is (lg-carry-product-3394).

`_publish` has two arms that conclude "the base has this work": `already_there`,
when ancestry can see it, and the equal-tree guard below it, when only tree ids
can. Both owe the same two things — the holdings written and a sentence saying
so — but `already_there` used to return a bare ``skipped=True`` with no detail
and no record. lg-carry-product-3358's tree published through that arm, said
nothing, recorded nothing, and sat on the done ledger as "landed, not on main".
"""

from __future__ import annotations

from unittest import mock

import pytest
from loregarden.services.git import git_automation
from loregarden.services.git.git_merge_noco import rev
from loregarden.services.publish_tree import publish_tree
from sqlmodel import Session
from tests.tree_publish_helpers import (
    clear_process_state,
    fake_gh,
    landed_tree,
    make_workspace,
    repo_with_remote,
    squash_onto_remote_main,
)
from tests.worktree_helpers import git


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "publish-held")


@pytest.fixture(autouse=True)
def _clear():
    clear_process_state()
    yield
    clear_process_state()


@pytest.fixture(name="published")
def published_fixture(session, workspace, repo):
    """The already_there arm, reached honestly: the base really holds the tip.

    Built in a fixture rather than the test body on purpose — a failure here is
    broken setup, not the behaviour under test.
    """
    milestone, child, _target = landed_tree(session, workspace, repo)
    squash_onto_remote_main(repo)
    git(repo, "fetch", "-q", "origin", "main")
    with (
        mock.patch.object(git_automation, "_gh", side_effect=fake_gh()) as gh,
        mock.patch("loregarden.services.publish_tree.work_is_on", return_value=True),
    ):
        outcome = publish_tree(session, milestone, workspace)
    return outcome, child, gh


def test_the_already_there_arm_records_the_holding(session, published, repo):
    """AC 1 and AC 6: the tree's work is recorded on the base tip it is already on."""
    _outcome, child, _gh = published

    session.refresh(child)
    assert child.on_base_sha == rev(repo, "refs/remotes/origin/main")


def test_the_already_there_arm_says_so_in_its_outcome(published):
    """AC 2: a skip whose conclusion is 'the base has this' never has an empty detail."""
    outcome, _child, _gh = published

    assert outcome.ok and outcome.skipped
    assert outcome.detail, "a silent skipped=True reads exactly like 'nothing happened'"
    assert "already holds" in outcome.detail
    assert "landing(s) recorded on the base" in outcome.detail


def test_the_already_there_arm_still_cuts_and_pushes_nothing(published):
    """The recording is additional: it does not turn the skip back into a publish."""
    outcome, _child, gh = published

    assert outcome.pr_url == ""
    gh.assert_not_called()
