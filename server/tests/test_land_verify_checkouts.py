"""Land verification's scratch checkouts outlive no process (lg-workflow-integrity-3252).

A killed verifier runs no `finally`, so its `git worktree add` checkout used to
stay on disk and registered forever. Each holder is now made by
`temp_holders.held_holder`, whose lock the verifying process holds while the
checkout exists, and `abandoned_land_verify_checkouts_are_reclaimed` reclaims a
holder whose maker is known to be gone, registration and all. These pin both
halves: the writer always holds the lock, and the repair takes exactly the dead
holders and never a live one.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path

import pytest
from loregarden.models.domain import Workspace
from loregarden.services import land_verification, land_verify_checkouts
from loregarden.services.git.git_merge_noco import merge_candidate
from loregarden.services.invariants import run_invariant
from loregarden.services.land_verify_checkout_invariant import (
    ABANDONED_LAND_VERIFY_CHECKOUTS_ARE_RECLAIMED,
)
from loregarden.services.land_verify_checkouts import LAND_VERIFY_HOLDER_PREFIX, TREE_NAME
from loregarden.services.temp_holders import OWNER_FILE, held_holder, make_holder
from sqlmodel import Session
from tests import crashpoints
from tests import land_receipt_helpers as helpers
from tests.land_receipt_helpers import PASSING_SUITE
from tests.worktree_helpers import git, make_repo


@pytest.fixture(name="scratch")
def scratch_fixture(tmp_path: Path, monkeypatch) -> Path:
    """This test's own temporary directory, where every holder is made and looked for."""
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    return scratch


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


def _workspace(session: Session, repo: Path) -> None:
    session.add(Workspace(slug=repo.name, name=repo.name, repo_path=str(repo)))
    session.commit()


def _cut(repo: Path, holder: Path) -> Path:
    tree = holder / TREE_NAME
    git(repo, "worktree", "add", "--detach", str(tree), "main")
    return tree


def _linked(repo: Path) -> list[Path]:
    return [Path(p).resolve() for p in crashpoints.linked_worktrees(repo)]


def _holders(scratch: Path) -> list[str]:
    return sorted(p.name for p in scratch.glob(f"{LAND_VERIFY_HOLDER_PREFIX}*"))


def test_a_verification_holds_its_owner_lock_for_as_long_as_its_checkout_exists(
    session, tmp_path, scratch, monkeypatch
):
    """The writer's guard: while the suite runs in the checkout, the reconcile pass
    must read the holder as live; once the verifier returns, nothing is left."""
    landing = helpers.build(session, tmp_path, "owned", commands=[PASSING_SUITE])
    made = merge_candidate(
        landing.repo,
        helpers.sha(landing.repo, landing.target),
        landing.tip,
        subject="candidate",
    )
    assert made.ok and not made.already_contained, made
    candidate = made.sha
    seen: list[tuple[bool, list[str]]] = []
    real_run = land_verification.run_verify_command

    def run(command, tree, **kwargs):
        abandoned = [str(a.holder) for a in land_verify_checkouts.abandoned_checkouts(session)]
        seen.append((Path(tree).is_dir(), abandoned))
        return real_run(command, tree, **kwargs)

    monkeypatch.setattr(land_verification, "run_verify_command", run)
    verifier = land_verification.land_verifier(session, landing.ticket, landing.workspace)
    outcome = verifier(candidate)

    assert outcome.ok, outcome
    assert seen == [(True, [])], f"mid suite, the reconcile pass read {seen} as abandoned"
    assert _holders(scratch) == []
    assert _linked(landing.repo) == []


def test_the_repair_reclaims_a_dead_owners_checkout_and_keeps_a_live_one(
    session, tmp_path, scratch
):
    repo = make_repo(tmp_path, "reclaim")
    _workspace(session, repo)
    with held_holder(LAND_VERIFY_HOLDER_PREFIX) as dead:
        dead_tree = _cut(repo, dead)
    # The owner is gone (its lock released) and its checkout is still there.
    with held_holder(LAND_VERIFY_HOLDER_PREFIX) as live:
        live_tree = _cut(repo, live)

        check = run_invariant(session, ABANDONED_LAND_VERIFY_CHECKOUTS_ARE_RECLAIMED)

        assert (check.found, check.repaired) == (1, 1), check
        assert not dead.exists()
        assert live_tree.is_dir()
        assert _linked(repo) == [live_tree.resolve()]
    assert dead_tree.resolve() not in _linked(repo)


def test_a_holder_whose_owner_died_before_cutting_its_checkout_is_reclaimed(session, scratch):
    """A crash between `mkdtemp` and `git worktree add`: no registration, only the holder."""
    with held_holder(LAND_VERIFY_HOLDER_PREFIX) as early:
        pass

    check = run_invariant(session, ABANDONED_LAND_VERIFY_CHECKOUTS_ARE_RECLAIMED)

    assert (check.found, check.repaired) == (1, 1), check
    assert not early.exists()


def test_a_holder_from_before_the_owner_lock_is_reclaimed_only_once_it_cannot_be_live(
    session, tmp_path, scratch
):
    """Holders made before the lock carry no marker, so the lock cannot speak for
    them. A registration whose directory is gone, or a holder with no owner claim
    older than `LEGACY_HOLDER_AGE_SECONDS`, cannot be a live verification; a
    younger one may be one waiting in the capacity line, and is kept, as is an old
    one whose owner claim names this live process."""
    repo = make_repo(tmp_path, "legacy")
    _workspace(session, repo)
    stale = Path(tempfile.mkdtemp(prefix=LAND_VERIFY_HOLDER_PREFIX))
    _cut(repo, stale)
    past = time.time() - land_verify_checkouts.LEGACY_HOLDER_AGE_SECONDS - 60
    os.utime(stale, (past, past))
    gone = Path(tempfile.mkdtemp(prefix=LAND_VERIFY_HOLDER_PREFIX))
    gone_tree = _cut(repo, gone)
    shutil.rmtree(gone)
    waiting = Path(tempfile.mkdtemp(prefix=LAND_VERIFY_HOLDER_PREFIX))
    waiting_tree = _cut(repo, waiting)
    claimed = make_holder(LAND_VERIFY_HOLDER_PREFIX)
    assert (claimed / OWNER_FILE).exists()
    claimed_tree = _cut(repo, claimed)
    os.utime(claimed, (past, past))

    check = run_invariant(session, ABANDONED_LAND_VERIFY_CHECKOUTS_ARE_RECLAIMED)

    assert (check.found, check.repaired) == (2, 2), check
    assert not stale.exists()
    assert gone_tree.resolve() not in _linked(repo)
    assert sorted(_linked(repo)) == sorted([waiting_tree.resolve(), claimed_tree.resolve()])
