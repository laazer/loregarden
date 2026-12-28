"""A release a crash cut short is finished, and no settle leaves git's registration.

lg-workflow-integrity-3254: a crash after `release_directory` parked a checkout
and before its `git worktree prune` left the row settled by boot and the path
still registered, so the ticket's branch stayed "checked out".
lg-workflow-integrity-3255: the parked checkout itself stayed in
`.worktrees-releasing/<uuid>`, which nothing read.
"""

from __future__ import annotations

import ast
import os
import re
import threading
import time
from pathlib import Path
from unittest import mock
from uuid import uuid4

import pytest
from loregarden.models.domain import AgentRun, RunStatus, Workspace, Worktree, WorktreeState
from loregarden.services import directory_release, worktree_service
from loregarden.services.directory_release import ParkBusy, park_lock
from loregarden.services.disk_usage import cleanup as disk_cleanup
from loregarden.services.interrupted_releases import (
    cleaned_rows_still_registered,
    finish_interrupted_releases,
    parked_without_a_row,
)
from loregarden.services.invariants import run_invariant
from loregarden.services.worktree_invariants import (
    CLEANED_WORKTREE_ROWS_LEAVE_NO_REGISTRATION,
    RELEASES_LEAVE_NO_PARKED_CHECKOUT,
)
from loregarden.services.worktree_service import WorktreeService
from loregarden.services.worktree_state import transition
from loregarden.services.worktree_sweep import sweep_idle_worktrees
from sqlmodel import Session
from tests import crashpoints
from tests.worktree_helpers import git, make_repo

PACKAGE = Path(worktree_service.__file__).resolve().parents[1]


class _World:
    """A repository, a workspace on it, and one registered worktree with its row."""

    def __init__(self, session: Session, root: Path) -> None:
        self.session = session
        self.repo = make_repo(root)
        workspace = Workspace(slug=f"ws-{uuid4().hex[:8]}", name="ws", repo_path=str(self.repo))
        session.add(workspace)
        session.commit()
        run = AgentRun(
            run_code=f"run-{workspace.slug}",
            workspace_id=workspace.id,
            agent_id="backend_implementer",
            status=RunStatus.SUCCEEDED,
        )
        session.add(run)
        session.commit()
        self.service = WorktreeService(session, str(self.repo))
        self.tree = self.service.worktree_base / "ticket-one"
        git(self.repo, "worktree", "add", "-q", "-b", "loregarden/one", str(self.tree))
        self.row = Worktree(
            workspace_id=workspace.id,
            agent_run_id=run.id,
            worktree_path=str(self.tree),
            branch="loregarden/one",
        )
        session.add(self.row)
        session.commit()
        session.refresh(self.row)

    def park(self) -> Path:
        """What a release does before its prune: rename the checkout under the park root."""
        self.service.park_root.mkdir(parents=True, exist_ok=True)
        parked = self.service.park_root.resolve() / uuid4().hex
        os.replace(self.tree, parked)
        return parked

    def parked(self) -> list[str]:
        root = self.service.park_root
        return sorted(p.name for p in root.glob("*")) if root.exists() else []

    def linked(self) -> list[str]:
        return crashpoints.linked_worktrees(self.repo)


@pytest.fixture(name="world")
def world_fixture(db_session: Session, tmp_path: Path) -> _World:
    return _World(db_session, tmp_path)


# --- prevention: every CLEANUP writer drops git's record of a vanished path --


def _cleanup_writers() -> set[str]:
    """Every `transition(..., WorktreeState.CLEANUP, caller=...)` in the package, by caller."""
    found: set[str] = set()
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", None) == "transition"
                and len(node.args) >= 2
                and ast.unparse(node.args[1]) == "WorktreeState.CLEANUP"
            ):
                continue
            caller = next(k.value for k in node.keywords if k.arg == "caller")
            found.add(ast.literal_eval(caller))
    return found


def _callers_of_mark_cleaned() -> set[str]:
    tree = ast.parse(Path(worktree_service.__file__).read_text(encoding="utf-8"))
    return {
        fn.name
        for fn in ast.walk(tree)
        if isinstance(fn, ast.FunctionDef)
        and fn.name != "_mark_cleaned"
        and re.search(r"self\._mark_cleaned\(", ast.unparse(fn))
    }


def _settle_absent(world: _World) -> None:
    world.park()
    world.service.settle_absent_checkout(world.row)


def _remove_present(world: _World) -> None:
    world.service.remove_checkout(world.row)


def _retire_missing(world: _World) -> None:
    world.park()
    world.service._retire_missing(world.row)  # noqa: SLF001


def _sweep_idle(world: _World) -> None:
    """The idle sweep reaches a row no live run holds: the checkout is still there."""
    world.row.state = WorktreeState.MERGED
    world.session.add(world.row)
    world.session.commit()
    with mock.patch("loregarden.services.disk_usage.safety.list_process_cwds", return_value=[]):
        sweep_idle_worktrees(world.session, now=time.time() + 4 * 24 * 3600, idle_hours=72)


def _forget(world: _World) -> None:
    world.park()
    disk_cleanup._forget_worktree(world.session, world.tree.resolve(), str(world.repo))  # noqa: SLF001
    world.session.commit()


#: Each writer of CLEANUP, reached the way production reaches it, with the
#: checkout gone (parked by a release that died) where that is the writer's case.
_WRITER_PATHS = {
    "WorktreeService._mark_cleaned": {
        "settle_absent_checkout": _settle_absent,
        "remove_checkout": _remove_present,
    },
    "WorktreeService._retire_missing": {"_retire_missing": _retire_missing},
    "disk_usage.cleanup._forget_worktree": {"_forget_worktree": _forget},
    "worktree_sweep._retire_rows": {"sweep_idle_worktrees": _sweep_idle},
}


def test_every_cleanup_writer_leaves_no_registration(db_session: Session, tmp_path: Path):
    """Enumerates the writers from source, then settles a row through each one."""
    assert _cleanup_writers() == set(_WRITER_PATHS), (
        "a new writer of CLEANUP: prune git's registration in it and add it here"
    )
    assert _callers_of_mark_cleaned() == set(_WRITER_PATHS["WorktreeService._mark_cleaned"])

    for writer, paths in _WRITER_PATHS.items():
        for name, settle in paths.items():
            world = _World(db_session, tmp_path / name)
            settle(world)
            db_session.refresh(world.row)
            assert world.row.state is WorktreeState.CLEANUP, f"{writer} via {name}"
            assert world.linked() == [], f"{writer} via {name} left {world.linked()} registered"


# --- the repros, now permanent ---------------------------------------------


@pytest.fixture(name="retire_world")
def retire_world_fixture(tmp_path: Path, isolated_db, monkeypatch):
    from tests.test_crashpoints_worktree_retire import RetireWorld

    crashpoints.arm_land_verification(monkeypatch, tmp_path, ["retire-one"], "true")
    return RetireWorld(isolated_db, tmp_path, "one")


def _crash_then_recover(world, name: str):
    from tests.test_crashpoints_worktree_retire import WRITE_POINTS

    run = world.run(WRITE_POINTS.index(name) + 1)
    assert run.point is not None and run.point.name == name, (
        f"the crash meant for {name} fired at {run.point}"
    )
    world.recover()
    return world


def test_a_crash_before_the_release_prune_leaves_no_stale_registration(retire_world):
    world = _crash_then_recover(retire_world, "git worktree prune#1")
    linked = crashpoints.linked_worktrees(world.repo)
    assert linked == [], f"git still lists the retired checkout: {linked}"


def test_a_crash_before_the_parked_delete_leaves_no_parked_checkout(retire_world):
    world = _crash_then_recover(retire_world, "fs rmtree#1")
    parked = sorted(p.name for p in world.parking.glob("*")) if world.parking.exists() else []
    assert parked == [], f"recovery left parked checkouts in {world.parking}: {parked}"


# --- releases_leave_no_parked_checkout --------------------------------------


def test_a_parked_checkout_no_row_names_is_detected_and_finished(world: _World):
    parked = world.park()

    assert parked_without_a_row(world.session) == [parked]
    check = run_invariant(world.session, RELEASES_LEAVE_NO_PARKED_CHECKOUT)

    assert (check.found, check.repaired) == (1, 1)
    assert world.parked() == []
    assert world.linked() == [], "finishing the release also prunes what it registered"


def test_a_parked_checkout_a_row_names_is_left_for_a_person(world: _World):
    """`parked_at` is a failed restore, which `_restore` hands to a person."""
    world.row.parked_at = str(world.park())
    world.session.add(world.row)
    world.session.commit()

    assert parked_without_a_row(world.session) == []
    assert finish_interrupted_releases(world.session) == 0
    assert len(world.parked()) == 1


def test_a_park_under_a_running_release_is_not_taken(world: _World):
    world.park()

    with park_lock(world.service.park_root, shared=True):
        assert parked_without_a_row(world.session) == []
        assert finish_interrupted_releases(world.session) == 0

    assert len(world.parked()) == 1


def test_a_release_holds_the_park_lock_from_claim_to_delete(world: _World, monkeypatch):
    """Recovery tells an interrupted release from a running one by this lock."""
    seen: list[str] = []
    prune = directory_release._prune_metadata  # noqa: SLF001
    rmtree = directory_release.shutil.rmtree

    def probe() -> None:
        def other_thread() -> None:
            try:
                with park_lock(world.service.park_root, shared=False):
                    seen.append("free")
            except ParkBusy:
                seen.append("held")

        thread = threading.Thread(target=other_thread)
        thread.start()
        thread.join()

    def probing_prune(parked: Path) -> None:
        probe()
        prune(parked)

    def probing_rmtree(path, *args, **kwargs):
        probe()
        return rmtree(path, *args, **kwargs)

    monkeypatch.setattr(directory_release, "_prune_metadata", probing_prune)
    monkeypatch.setattr(directory_release.shutil, "rmtree", probing_rmtree)

    world.service.remove_checkout(world.row)

    assert seen == ["held", "held"]
    assert world.parked() == []


# --- cleaned_worktree_rows_leave_no_registration ----------------------------


def test_a_cleaned_row_git_still_registers_is_detected_and_pruned(world: _World):
    """The state a settle that skipped the prune left behind, built directly."""
    world.park()
    transition(world.row, WorktreeState.CLEANUP, caller="test")
    world.session.add(world.row)
    world.session.commit()

    assert [row.id for row in cleaned_rows_still_registered(world.session)] == [world.row.id]
    check = run_invariant(world.session, CLEANED_WORKTREE_ROWS_LEAVE_NO_REGISTRATION)

    assert check.repaired == 1
    assert world.linked() == []
    assert cleaned_rows_still_registered(world.session) == []


def test_a_cleaned_row_whose_checkout_is_still_there_is_not_this_invariants(world: _World):
    """A present checkout is `cleaned_worktree_rows_leave_no_checkout`; no prune clears it."""
    transition(world.row, WorktreeState.CLEANUP, caller="test")
    world.session.add(world.row)
    world.session.commit()

    assert cleaned_rows_still_registered(world.session) == []
