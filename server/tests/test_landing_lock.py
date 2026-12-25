"""One ticket, one publish commit: the landing lock on `TreePublishClaim`.

Two landings of `lg-carry-product-817` ran a minute apart on 2026-12-15 and each
cut its own publish commit on `publish/integration/lg-carry-product-817`
(`94e3878ddf0f` at 04:01:10Z, `92e546a90f59` at 04:02:09Z). Fifteen minutes
later the loser was still verifying, holding this machine's one heavy slot ahead
of the push that would have unblocked the same ticket — and had it passed, it
would have reset PR #1393's head to a tree with neither test fix
(lg-milestone-that-3350).

`TreePublishClaim` is already primary-keyed on `root_id`, and
`tree_publish_scheduler.publish_and_settle`'s docstring already asserts that
every publishing path comes through it. So the lock is that row, taken there.

`land_ticket` itself publishes nothing — it returns `LandSkip.BASE_TARGET` for a
root — so these tests drive the two callers that *do* publish:
`landing._land_unless_blocked` (via `land_before_done`) and
`mcp.ticket_ops_tools._land_ticket` (via `execute_ticket_ops_tool`). A test
racing `land_ticket` would pass today and prove nothing.

The second landing is re-entered from inside the first one's verification, which
is where the real pair overlapped: the first holds the claim for its whole
publish, and the loser's own publish began while that verification ran.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from datetime import datetime
from unittest import mock

import pytest
from loregarden.models.domain import TreePublishClaim
from loregarden.services import publish_tree as publish_tree_module
from loregarden.services import tree_publish_claims as tree_publish_claims_module
from loregarden.services.landing import land_before_done
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.publish_ref import publish_ref_for
from loregarden.services.tree_publish_claims import write_claim
from loregarden.services.tree_publish_scheduler import publish_and_settle
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select
from tests.tree_publish_helpers import (
    clear_process_state,
    landed_tree,
    make_workspace,
    pending_publish_cards,
    repo_with_remote,
)
from tests.worktree_helpers import git

#: A pid no process of this test run has: the server that was mid-publish.
DEAD_PID = 2**22 + 17

#: A pid that is alive and is not this process's. A fabricated row carrying
#: *our own* pid is the wedged row `tree_publish_claims` now steals — this
#: process knows it is publishing nothing — so a test that means "another live
#: process holds it" has to say so with a pid that is really another process's.
LIVE_OTHER_PID = os.getppid()

#: Push only. The PR and merge steps need `gh` and the queue, and neither is
#: what the lock is about.
PUSH_ONLY = {"commit": True, "push": True, "open_pr": False}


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
    repo = repo_with_remote(tmp_path)
    # A bare repository keeps no reflog by default, and the reflog is how
    # `_publish_commits` tells one push of a ref from two.
    git(repo.parent / "remote.git", "config", "core.logAllRefUpdates", "true")
    return repo


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "landing-lock")


@pytest.fixture(name="tree")
def tree_fixture(session, workspace, repo):
    """A milestone whose child has landed on the integration branch, nothing published."""
    ms, child, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    return ms, child, target


def _publish_commits(repo, branch: str) -> list[str]:
    """Every commit the remote has ever held as `publish/<branch>`, newest first.

    Read from the remote's reflog rather than its tip: two landings that each
    push leave one tip and two commits, and the tip alone cannot tell the
    difference between that and a single publish.
    """
    ref = f"refs/heads/{publish_ref_for(branch)}"
    log = subprocess.run(
        ["git", "reflog", "show", "--format=%H", ref],
        cwd=repo.parent / "remote.git",
        check=False,
        capture_output=True,
        text=True,
    )
    if log.returncode != 0:
        return []
    return [line.strip() for line in log.stdout.splitlines() if line.strip()]


def _claims(session) -> list[TreePublishClaim]:
    session.expire_all()
    return list(session.exec(select(TreePublishClaim)).all())


def _names_started_at(detail: str, started_at: datetime) -> bool:
    """Whether ``detail`` renders ``started_at`` at second resolution, either spelling."""
    return any(
        rendering in detail
        for rendering in (started_at.isoformat(timespec="seconds"), str(started_at)[:19])
    )


def _land_by_hand(session, ticket) -> dict:
    """`loregarden_land_ticket`, the MCP publishing entry point, as a person runs it."""
    from loregarden.mcp.ticket_ops_tools import execute_ticket_ops_tool

    return json.loads(
        execute_ticket_ops_tool(
            "loregarden_land_ticket",
            session,
            OrchestrationCallbackService(session),
            {"ticket_id": ticket.id},
        )
    )


def _while_verifying(second_landing):
    """Run ``second_landing`` from inside the first publish's land verification.

    The real pair overlapped exactly here: the winner was verifying its cut when
    the loser's landing began. Deterministic, and it runs the real
    `_verify_cut` afterwards so the first publish still finishes normally.

    Fires once: two landings is the defect, and without the lock the second one
    reaches this patch again, which is a recursion rather than a readable red.
    """
    verify = publish_tree_module._verify_cut  # noqa: SLF001
    ran: list[object] = []

    def verify_and_race(*args, **kwargs):
        if not ran:
            ran.append(None)
            ran[0] = second_landing()
        return verify(*args, **kwargs)

    return mock.patch.object(publish_tree_module, "_verify_cut", verify_and_race), ran


# --- AC1: exactly one publish commit, from either entry point ------------------------------


def test_two_concurrent_landings_for_one_ticket_cut_one_publish_commit(
    session, workspace, repo, tree
):
    """AC1. The pipeline's landing publishes; `loregarden_land_ticket` arrives mid-verify.

    One `squash_onto`, one commit on `publish/<branch>`, and the second landing
    comes back `ok=True, skipped=True` naming the pid holding the claim and that
    row's `started_at`.
    """
    ms, _, target = tree
    race, ran = _while_verifying(lambda: _land_by_hand(session, ms))

    with (
        race,
        mock.patch.object(
            publish_tree_module, "squash_onto", wraps=publish_tree_module.squash_onto
        ) as cut,
    ):
        assert land_before_done(session, ms, mock.Mock(), [], stage_key="done")

    assert cut.call_count == 1, "the second landing cut a publish commit of its own"
    assert len(_publish_commits(repo, target)) == 1, "two commits reached the publish ref"
    [payload] = ran
    published = payload["published"]
    assert published["ok"] is True, published
    assert published["skipped"] is True, "a refused landing is not a failure"
    assert str(os.getpid()) in published["detail"], published["detail"]
    assert pending_publish_cards(session, ms) == [], "a refusal must file no card"


def test_the_refusal_names_the_holder_and_when_it_started(session, workspace, repo, tree):
    """AC1. The two facts a person needs to tell a wedged claim from a live one."""
    ms, _, _ = tree
    held = TreePublishClaim(root_id=ms.id, workspace_id=workspace.id, server_pid=LIVE_OTHER_PID)
    session.add(held)
    session.commit()
    session.refresh(held)

    outcome = publish_and_settle(session, ms, workspace)

    assert outcome.ok and outcome.skipped
    assert str(LIVE_OTHER_PID) in outcome.detail
    assert _names_started_at(outcome.detail, held.started_at), outcome.detail


def test_the_other_order_cuts_one_commit_too(session, workspace, repo, tree):
    """AC1, the other way round: `loregarden_land_ticket` holds, the pipeline arrives.

    The lock is on the row, not on which caller got there first, so neither
    order may cut twice. A guard written into only one of the two call sites
    passes the test above and fails this one.
    """
    ms, _, target = tree
    race, ran = _while_verifying(
        lambda: land_before_done(session, ms, mock.Mock(), [], stage_key="done")
    )

    with (
        race,
        mock.patch.object(
            publish_tree_module, "squash_onto", wraps=publish_tree_module.squash_onto
        ) as cut,
    ):
        payload = _land_by_hand(session, ms)

    assert payload["published"]["ok"] is True, payload
    assert cut.call_count == 1
    assert len(_publish_commits(repo, target)) == 1
    assert ran == [True], "the refused landing must not block the ticket it landed"
    assert pending_publish_cards(session, ms) == []


def test_the_claim_is_dropped_when_the_publish_ends_so_the_next_landing_runs(
    session, workspace, repo, tree
):
    """AC1's other half: a lock nothing releases is a wedge, not a lock.

    A take that never drops passes every refusal test above and stops the tree
    from ever publishing again.
    """
    ms, _, _ = tree

    first = publish_and_settle(session, ms, workspace)

    assert first.ok and not first.skipped, first.detail
    assert _claims(session) == [], "the claim outlived the publish that took it"


def test_a_publish_that_raises_still_drops_its_claim(session, workspace, repo, tree):
    """AC1. The same wedge, reached by the path that does not return normally."""
    ms, _, _ = tree

    with mock.patch.object(
        publish_tree_module, "_cut_and_publish", side_effect=RuntimeError("cut died")
    ):
        with pytest.raises(RuntimeError, match="cut died"):
            publish_and_settle(session, ms, workspace)

    assert _claims(session) == []


# --- AC2: a dead holder's claim is stolen, a live one's is not -----------------------------


def test_a_claim_whose_pid_is_gone_is_stolen_by_the_next_landing(
    session, workspace, repo, tree, caplog
):
    """AC2. A crash mid-publish must not wedge a tree's publishes for good.

    `write_claim` deliberately replaced any older row, so nothing could wedge;
    a conditional take that refuses a dead pid's row would.
    """
    ms, _, target = tree
    stale = TreePublishClaim(root_id=ms.id, workspace_id=workspace.id, server_pid=DEAD_PID)
    session.add(stale)
    session.commit()
    session.refresh(stale)
    started_at = stale.started_at

    with caplog.at_level(logging.WARNING):
        outcome = publish_and_settle(session, ms, workspace)

    assert outcome.ok and not outcome.skipped, outcome.detail
    assert len(_publish_commits(repo, target)) == 1, "the stolen claim published nothing"
    stolen = [r for r in caplog.records if str(DEAD_PID) in r.getMessage()]
    assert stolen, "stealing a dead process's claim is logged, never silent"
    assert all(r.levelno == logging.WARNING for r in stolen), [r.levelname for r in stolen]
    assert any(_names_started_at(r.getMessage(), started_at) for r in stolen), [
        r.getMessage() for r in stolen
    ]


def test_a_claim_whose_pid_is_alive_is_never_stolen(session, workspace, tree):
    """AC2. The liveness test must actually be consulted.

    A steal that reads the row's age, or steals unconditionally, passes the
    steal test above and reopens the whole defect.
    """
    ms, _, _ = tree
    session.add(
        TreePublishClaim(root_id=ms.id, workspace_id=workspace.id, server_pid=LIVE_OTHER_PID)
    )
    session.commit()

    refused = write_claim(session, ms.id, workspace.id)

    assert refused is not None, "a live holder's claim was taken anyway"
    assert refused.pid == LIVE_OTHER_PID
    assert len(_claims(session)) == 1, "the live holder's row was replaced"


def test_a_free_root_is_taken_and_another_root_is_not_blocked_by_it(session, workspace, tree, repo):
    """AC2's boundary: the lock is per root, not a global publish mutex.

    A take keyed on anything coarser (a table-wide lock, or the workspace) would
    serialize every tree's publishes behind one, which no criterion asks for
    and which the `_IN_FLIGHT`/`_AGAIN` pair already answers per root.
    """
    ms, _, _ = tree
    other, _, _ = landed_tree(
        session, workspace, repo, root_id="ms2", chain=PUSH_ONLY, filename="c2.txt"
    )

    assert write_claim(session, ms.id, workspace.id) is None
    assert write_claim(session, other.id, workspace.id) is None

    assert {claim.root_id for claim in _claims(session)} == {ms.id, other.id}


def test_a_refused_take_writes_nothing(session, workspace, tree):
    """AC2. A refusal that still stamps the row hands the holder's own `started_at` away.

    The refusal's whole value is saying how long the holder has held it; a take
    that refuses *after* touching `started_at` reports zero seconds every time.
    """
    ms, _, _ = tree
    held = TreePublishClaim(root_id=ms.id, workspace_id=workspace.id, server_pid=LIVE_OTHER_PID)
    session.add(held)
    session.commit()
    session.refresh(held)
    before = held.started_at

    assert write_claim(session, ms.id, workspace.id) is not None

    [row] = _claims(session)
    assert row.started_at == before
    assert row.server_pid == LIVE_OTHER_PID


def test_a_take_that_loses_the_insert_race_is_refused_not_raised(session, workspace, tree, repo):
    """AC1/AC2. The lock's one atomic moment: two reads before either insert.

    `write_claim` reads the row, finds none, and inserts — and two landings
    dispatched together both read "free" before either writes. The primary key
    on `root_id` settles it, but the loser's `IntegrityError` is then read as
    "the ledger could not be written", so `publish_and_settle` proceeds as
    though it held the lock with a session that has been rolled back under it.
    A refusal is the only correct answer, and it is the answer AC1 names.

    The competing insert is driven from `os.getpid`, which `write_claim`
    evaluates after its read and before its insert — the window itself, without
    a thread whose timing the test could not pin.
    """
    ms, _, _ = tree
    other_pid = os.getpid()

    def competing_take():
        """The other landing's take lands between our read and our insert.

        It goes through `write_claim`, not a hand-built row: the take is also
        what records the publish as running in this process, and a row planted
        behind that record is the wedged row the steal is meant to clear.
        `getpid` is restored for the inner take, which would otherwise re-enter
        this side effect.
        """
        with (
            mock.patch.object(tree_publish_claims_module.os, "getpid", return_value=other_pid),
            Session(session.get_bind()) as other,
        ):
            if other.get(TreePublishClaim, ms.id) is None:
                assert write_claim(other, ms.id, workspace.id) is None, "the winner was refused"
        return other_pid

    with mock.patch.object(tree_publish_claims_module.os, "getpid", side_effect=competing_take):
        held = write_claim(session, ms.id, workspace.id)

    assert held is not None, "a take that lost the race must be refused, not reported as taken"
    assert held.pid == other_pid
    assert len(_claims(session)) == 1


def test_a_database_error_mid_publish_still_drops_its_claim(session, workspace, tree):
    """AC1. The lock has to be released on the path that poisons the session, too.

    `_release_the_tree` calls `drop_claim` in a `finally` and swallows
    `SQLAlchemyError`. Anything inside the publish that fails a flush — a
    `SQLITE_BUSY` on this control plane's one writer, or the `IntegrityError`
    `write_claim`'s own take raises when it loses the insert race — leaves the
    session needing a rollback, so `drop_claim`'s read raises
    `PendingRollbackError`, which IS a `SQLAlchemyError`. The row then outlives
    the publish carrying a pid that is still alive, so it is never stolen and
    every later landing of this ticket is refused `skipped=True` for the life of
    the process: no card, no publish, and the superseded detector names nothing
    because the ref never moved.

    `RuntimeError` (the sibling test above) does not reach this: it leaves the
    session clean, so the release succeeds and the wedge is invisible.
    """
    ms, _, _ = tree

    def fails_a_flush(*_args, **_kwargs):
        session.add(TreePublishClaim(root_id=ms.id, workspace_id=workspace.id, server_pid=1))
        session.commit()

    with mock.patch.object(publish_tree_module, "_cut_and_publish", side_effect=fails_a_flush):
        with pytest.raises(SQLAlchemyError):
            publish_and_settle(session, ms, workspace)

    session.rollback()
    assert _claims(session) == [], (
        "the lock outlived the publish holding a live pid: this tree can never publish again"
    )
