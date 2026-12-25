"""A tree publish a restart interrupts is published again, and says so.

2026-12-18 00:08:33Z: a follow-main reload ended the server process while
`lg-carry-product-817`'s publish was in land verification (lease
`gates land-verify 06958ce91093`, ended `pid_gone`). Nothing logged the publish
ending, and nothing published the tree again: the publish lived only in an
in-memory set, and the pending card from the 23:52Z push failure stood for the
same tip, so the unpublished-trees sweep read the tree as in front of a person.
PR #1478 stayed on its old head until someone ran `loregarden_land_ticket` by hand.

A publish now records itself in `tree_publish_claims` while it runs; the reload
watcher counts the row (`test_follow_main.py`), and the boot publishes every tree
whose row a dead process left.
"""

from __future__ import annotations

import logging
import os
from unittest import mock

import pytest
from loregarden import main
from loregarden.models.domain import (
    TreePublishClaim,
)
from loregarden.services import tree_publish_claims, tree_publish_scheduler
from loregarden.services.git import git_automation
from loregarden.services.publish_tree import PublishOutcome
from loregarden.services.self_improve_restart import evaluate_reload_readiness
from loregarden.services.tree_publish_claims import claims_here, write_claim
from loregarden.services.tree_publish_scheduler import (
    resume_interrupted_publishes,
    run_tree_publish,
)
from loregarden.services.unpublished_trees import publish_trees, violations
from sqlmodel import Session, select
from tests.tree_publish_helpers import (
    clear_process_state,
    fake_gh,
    landed_tree,
    make_workspace,
    pending_publish_cards,
    refuse_publish_pushes,
    repo_with_remote,
)
from tests.worktree_helpers import git

#: A pid no process of this test run has: the server that was running the publish.
DEAD_PID = 2**22 + 17


@pytest.fixture(autouse=True)
def _fresh_process_state():
    clear_process_state()
    yield
    clear_process_state()


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "publish-claims")


def _claims(session) -> list[TreePublishClaim]:
    session.expire_all()
    return list(session.exec(select(TreePublishClaim)).all())


def _left_by_a_dead_server(session, root, workspace) -> None:
    session.add(TreePublishClaim(root_id=root.id, workspace_id=workspace.id, server_pid=DEAD_PID))
    session.commit()


def test_a_publish_holds_its_claim_while_it_runs_and_drops_it_after(session, workspace, repo):
    """The row is taken and dropped by `publish_and_settle`, not by the thread around it.

    It moved there when the row became the landing lock: the two synchronous
    publishing paths never come through this thread, and a lock only the
    scheduler takes is not a lock (lg-milestone-that-3350). So the observation
    is from inside the publish, which is where the row now lives.
    """
    ms, _, _ = landed_tree(session, workspace, repo)
    seen: list[list[tuple[str, int]]] = []

    def publishing(session_arg, root, workspace_arg):
        with Session(tree_publish_scheduler.engine) as inner:
            seen.append([(claim.root_id, claim.server_pid) for claim in claims_here(inner)])
        return PublishOutcome(ok=True, branch="", skipped=True)

    with mock.patch.object(tree_publish_scheduler, "publish_tree", side_effect=publishing):
        run_tree_publish(ms.id, workspace.id)

    assert seen == [[(ms.id, os.getpid())]]
    assert _claims(session) == []


def test_a_publish_that_raises_still_drops_its_claim(session, workspace, repo):
    ms, _, _ = landed_tree(session, workspace, repo)

    with mock.patch.object(
        tree_publish_scheduler, "publish_tree", side_effect=RuntimeError("thread died")
    ):
        with pytest.raises(RuntimeError, match="thread died"):
            tree_publish_scheduler.publish_and_settle(session, ms, workspace)

    assert _claims(session) == []


def test_a_running_publish_blocks_the_reload_by_name(session, workspace, repo):
    ms, _, _ = landed_tree(session, workspace, repo)
    write_claim(session, ms.id, workspace.id)

    readiness = evaluate_reload_readiness(session, workspace_slug=workspace.slug)

    assert "tree_publishes" in readiness["blockers"]
    assert [p["external_id"] for p in readiness["tree_publishes"]] == [ms.external_id]


def test_a_claim_another_process_left_does_not_hold_this_ones_reload(session, workspace, repo):
    """Only the process running a publish can be killed mid-publish by its own reload."""
    ms, _, _ = landed_tree(session, workspace, repo)
    _left_by_a_dead_server(session, ms, workspace)

    readiness = evaluate_reload_readiness(session, workspace_slug=workspace.slug)

    assert "tree_publishes" not in readiness["blockers"]


def test_an_interrupted_publish_the_sweep_cannot_see_is_published_again_at_boot(
    session, workspace, repo, caplog
):
    """817's shape: a card filed for this tip, then the retry cut short by a reload."""
    ms, _, branch = landed_tree(session, workspace, repo)
    hook = refuse_publish_pushes(repo)
    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        assert publish_trees(session, violations(session)) == 1
    assert len(pending_publish_cards(session, ms)) == 1
    hook.unlink()
    # The retry of the same tip was running when the process ended.
    _left_by_a_dead_server(session, ms, workspace)
    clear_process_state()  # a new process: no in-memory card tip, nothing in flight
    assert violations(session) == [], "the card stands for the tip, so the sweep stays off it"

    with (
        caplog.at_level(logging.WARNING, logger=tree_publish_scheduler.__name__),
        mock.patch.object(git_automation, "_gh", side_effect=fake_gh()),
    ):
        assert resume_interrupted_publishes(session) == 1

    session.refresh(ms)
    assert ms.landed_sha == git(repo, "rev-parse", branch).stdout.strip()
    assert pending_publish_cards(session, ms) == []
    assert _claims(session) == []
    [line] = [r for r in caplog.records if "interrupted by a restart" in r.getMessage()]
    assert line.levelno == logging.WARNING
    assert ms.external_id in line.getMessage()
    assert str(DEAD_PID) in line.getMessage()


def test_boot_resumes_interrupted_publishes_before_the_reconcile_pass(session):
    """The sweep in the reconcile pass would see the resumed publish in flight and leave it."""
    order: list[str] = []
    with (
        mock.patch.object(
            main, "resume_interrupted_publishes", side_effect=lambda s: order.append("resume")
        ),
        mock.patch.object(
            main, "reconcile_once", side_effect=lambda s, **_: order.append("reconcile")
        ),
        mock.patch.object(
            main,
            "resume_interrupted_orchestrations",
            side_effect=lambda s: order.append("orchestrations"),
        ),
    ):
        main._recover_previous_boot(session)  # noqa: SLF001

    assert order == ["resume", "reconcile", "orchestrations"]


def test_a_stop_with_a_publish_running_says_the_next_boot_resumes_it(
    session, workspace, repo, caplog
):
    ms, _, _ = landed_tree(session, workspace, repo)
    write_claim(session, ms.id, workspace.id)

    with caplog.at_level(logging.WARNING, logger=main.__name__):
        main._note_publishes_cut_short()  # noqa: SLF001

    [line] = [r for r in caplog.records if "tree publish" in r.getMessage()]
    assert ms.id in line.getMessage()
    assert "next boot" in line.getMessage()


def test_a_claim_stolen_from_a_dead_server_is_gone_for_every_session(session, workspace, repo):
    ms, _, _ = landed_tree(session, workspace, repo)
    _left_by_a_dead_server(session, ms, workspace)

    assert tree_publish_claims._holder_or_steal(session, ms.id) is None

    with Session(session.get_bind()) as other:
        assert other.get(TreePublishClaim, ms.id) is None


def test_a_claim_this_process_left_behind_is_stolen_rather_than_refusing_every_landing(
    session, workspace, repo, caplog
):
    """2026-12-25: nine `lg-carry-product-817` landings in a row cut nothing.

    Each was refused `ok=True, skipped=True` naming "pid 17754, started
    14:11:16" — which was uvicorn, this server itself, hours older than the
    time on the row. The publish that took the row had ended without dropping
    it (`_release_the_tree`'s rollback arm, or a failure between the take and
    the drop), and `pid_alive` on the *server's* pid can only ever say yes, so
    the tree was wedged for the life of the process. Inside this process the
    question is answerable, so it is asked.
    """
    ms, _, _ = landed_tree(session, workspace, repo)
    session.add(TreePublishClaim(root_id=ms.id, workspace_id=workspace.id, server_pid=os.getpid()))
    session.commit()
    assert not tree_publish_claims.held_here(ms.id), "no publish of this tree runs here"

    with caplog.at_level(logging.WARNING, logger=tree_publish_claims.__name__):
        assert write_claim(session, ms.id, workspace.id) is None, "the stale row is not a holder"

    [line] = [r for r in caplog.records if "outlived its publish" in r.getMessage()]
    assert str(os.getpid()) in line.getMessage()
    assert tree_publish_claims.held_here(ms.id), "the retake is this process's claim now"


def test_a_publish_running_here_still_refuses_a_second_landing_of_the_same_tree(
    session, workspace, repo
):
    """The steal above must not reopen the race the lock exists for (lg-milestone-that-3350)."""
    ms, _, _ = landed_tree(session, workspace, repo)
    assert write_claim(session, ms.id, workspace.id) is None

    held = write_claim(session, ms.id, workspace.id)

    assert held is not None
    assert held.pid == os.getpid()
    assert "already running under pid" in held.detail


def test_a_drop_the_database_refuses_still_frees_the_tree_for_the_next_landing(
    session, workspace, repo
):
    """The row may survive the drop; the refusal must not."""
    ms, _, _ = landed_tree(session, workspace, repo)
    assert write_claim(session, ms.id, workspace.id) is None

    with mock.patch.object(session, "delete", side_effect=RuntimeError("database is locked")):
        with pytest.raises(RuntimeError, match="database is locked"):
            tree_publish_claims.drop_claim(session, ms.id)

    assert not tree_publish_claims.held_here(ms.id)
    assert write_claim(session, ms.id, workspace.id) is None, "the surviving row is stealable"


def test_a_claim_a_finished_publish_left_does_not_hold_this_process_reload(
    session, workspace, repo
):
    """The row's pid is this server's, so only the in-process record can tell it is stale."""
    ms, _, _ = landed_tree(session, workspace, repo)
    session.add(TreePublishClaim(root_id=ms.id, workspace_id=workspace.id, server_pid=os.getpid()))
    session.commit()

    assert claims_here(session) == []
    readiness = evaluate_reload_readiness(session, workspace_slug=workspace.slug)
    assert "tree_publishes" not in readiness["blockers"]
