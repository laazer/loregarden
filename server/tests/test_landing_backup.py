"""lg-carry-product-3294: landed work that reaches no remote ref.

Each test drives real git repositories in a tmp_path: an "origin" bare repo and
a clone, so a push, a divergence and a fetch are the real operations rather than
a mock's idea of them.
"""

from __future__ import annotations

import fcntl
import json
import logging
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

import pytest
from loregarden.core.process_liveness import pid_alive
from loregarden.core.process_tree import descendants
from loregarden.models.domain import Workspace
from loregarden.services import landing_backup
from loregarden.services.backup_push_record import record_refusal, refusal_at
from loregarden.services.git import git_subprocess
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.invariants import Violation
from loregarden.services.landing_backup import (
    LANDINGS_REACH_A_REMOTE,
    back_up_landings,
    diverged_remote_tip,
    integration_tips,
    landings_reach_a_remote,
    push_branch,
    remote_refs_containing,
)
from loregarden.services.push_checkout import PUSH_CHECKOUT_DIR
from sqlmodel import Session


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _commit(repo: Path, name: str, body: str) -> str:
    (repo / name).write_text(body, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", f"add {name}")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A clone of a bare origin, with one commit on main on both sides."""
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "--bare", "--initial-branch=main", ".")
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "--initial-branch=main", ".")
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    _git(work, "remote", "add", "origin", str(origin))
    _commit(work, "base.txt", "base")
    _git(work, "push", "-q", "origin", "main")
    _git(work, "fetch", "-q", "origin")
    return work


def test_an_integration_branch_nothing_pushed_reaches_no_remote(clone: Path) -> None:
    """The state the ticket measured: 20 of 25 branches reachable from no remote."""
    _git(clone, "checkout", "-q", "-b", "integration/lg-milestone-1")
    tip = _commit(clone, "landed.txt", "a child's landed work")

    assert integration_tips(clone) == {"integration/lg-milestone-1": tip}
    assert remote_refs_containing(clone, tip) == []


def test_the_push_is_what_makes_it_reachable(clone: Path) -> None:
    """The repair, and the same call land_ticket makes on every landing."""
    _git(clone, "checkout", "-q", "-b", "integration/lg-milestone-1")
    tip = _commit(clone, "landed.txt", "a child's landed work")

    assert push_branch(clone, "integration/lg-milestone-1") is True
    _git(clone, "fetch", "-q", "origin")

    assert "origin/integration/lg-milestone-1" in remote_refs_containing(clone, tip)


def test_a_branch_the_base_already_carries_is_not_reported(clone: Path) -> None:
    """Work merged to a pushed main is backed up, whatever its own branch does."""
    _git(clone, "checkout", "-q", "-b", "integration/lg-milestone-1")
    tip = _commit(clone, "landed.txt", "landed")
    _git(clone, "checkout", "-q", "main")
    _git(clone, "merge", "-q", "--ff-only", "integration/lg-milestone-1")
    _git(clone, "push", "-q", "origin", "main")
    _git(clone, "fetch", "-q", "origin")

    assert "origin/main" in remote_refs_containing(clone, tip)


def test_a_remote_ahead_of_the_local_tip_is_named_as_diverged(clone: Path) -> None:
    """The blobert loss: a remote carrying commits the local tip does not."""
    branch = "integration/lg-milestone-1"
    _git(clone, "checkout", "-q", "-b", branch)
    _commit(clone, "landed.txt", "landed")
    _git(clone, "push", "-q", "origin", branch)
    remote_only = _commit(clone, "fix.txt", "a fix that made the PR green")
    _git(clone, "push", "-q", "origin", branch)
    _git(clone, "reset", "-q", "--hard", "HEAD~1")
    _git(clone, "fetch", "-q", "origin")

    assert diverged_remote_tip(clone, branch) == remote_only


def test_a_remote_behind_the_local_tip_is_not_diverged(clone: Path) -> None:
    """A plain push fast-forwards it; nothing is overwritten."""
    branch = "integration/lg-milestone-1"
    _git(clone, "checkout", "-q", "-b", branch)
    _commit(clone, "landed.txt", "landed")
    _git(clone, "push", "-q", "origin", branch)
    _commit(clone, "second.txt", "a later landing")
    _git(clone, "fetch", "-q", "origin")

    assert diverged_remote_tip(clone, branch) is None
    assert push_branch(clone, branch) is True


def test_a_branch_with_no_remote_at_all_is_not_diverged(clone: Path) -> None:
    """Nothing to overwrite, so the repair pushes it."""
    _git(clone, "checkout", "-q", "-b", "integration/lg-milestone-1")
    _commit(clone, "landed.txt", "landed")

    assert diverged_remote_tip(clone, "integration/lg-milestone-1") is None


def test_a_push_that_fails_says_so_rather_than_returning_quietly(tmp_path: Path) -> None:
    """A landing is not refused for a failed backup, so the failure must be loud."""
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "--initial-branch=main", ".")
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    _git(work, "remote", "add", "origin", str(tmp_path / "nowhere.git"))
    _commit(work, "base.txt", "base")

    assert push_branch(work, "main") is False


def test_only_integration_branches_are_read(clone: Path) -> None:
    """A ticket branch is not landed work; the tree publish owns the rest."""
    _git(clone, "checkout", "-q", "-b", "loregarden/lg-milestone-1")
    _commit(clone, "wip.txt", "a ticket's own branch")

    assert integration_tips(clone) == {}


def test_the_invariant_is_registered_and_names_its_ticket() -> None:
    assert LANDINGS_REACH_A_REMOTE in INVARIANTS
    assert LANDINGS_REACH_A_REMOTE.ticket == "lg-carry-product-3294"


def test_the_invariant_is_scheduled_so_a_missed_push_is_carried_later() -> None:
    """Registered but unscheduled would mean nothing ever runs the repair."""
    from loregarden.services.reconciliation import PERIODIC_STEPS

    named = [getattr(step, "name", "") for step in PERIODIC_STEPS]
    assert any("landings_reach_a_remote" in name for name in named)


def test_the_landing_pushes_its_target_only_where_the_chain_pushes() -> None:
    """Prevention: `_back_up_target` is the landing's own backup, and a workspace
    whose chain stops before the push publishes nothing by design."""
    source = Path(__file__).resolve().parents[1] / "loregarden/services/land_ticket.py"
    text = source.read_text(encoding="utf-8")

    assert "_back_up_target" in text
    assert 'if "push" not in enabled_steps(resolve_git_automation(workspace, ticket)):' in text
    assert text.count("_back_up_target(repo_root, ticket, workspace, target)") == 2


# ---- a refused push is asked once per tip; a timed-out one leaves nothing running ----


BRANCH = "integration/lg-milestone-1"


def _hook(clone: Path, body: str) -> Path:
    """Install a pre-push hook; returns the file it appends one line to per run."""
    runs = clone.parent / "hook-runs.txt"
    hook = clone / ".git" / "hooks" / "pre-push"
    hook.write_text(f"#!/bin/sh\necho run >> '{runs}'\n{body}\n", encoding="utf-8")
    hook.chmod(0o755)
    return runs


def _runs(runs: Path) -> int:
    return len(runs.read_text(encoding="utf-8").splitlines()) if runs.exists() else 0


@pytest.fixture
def workspace(db_session: Session, clone: Path) -> Workspace:
    found = Workspace(slug=f"ws-{uuid4().hex[:8]}", name="ws", repo_path=str(clone))
    db_session.add(found)
    db_session.commit()
    return found


def _pass(session: Session) -> list[Violation]:
    """One reconciliation pass of the invariant: detect, then repair."""
    found = landings_reach_a_remote(session)
    back_up_landings(session, found)
    return found


def test_a_refused_push_is_not_asked_again_until_the_branch_moves(
    db_session: Session, clone: Path, workspace: Workspace
) -> None:
    """2026-12-15..17: every pass re-ran each workspace's pre-push suite on the same
    tips, 975 runs and 32.5 hours of capacity, and pushed nothing."""
    runs = _hook(clone, "echo 'py-tests: 3 failed (test_terrain_seam)' >&2\nexit 1")
    _git(clone, "checkout", "-q", "-b", BRANCH)
    tip = _commit(clone, "landed.txt", "landed")

    _pass(db_session)
    assert _runs(runs) == 1
    refused = refusal_at(clone, BRANCH, tip)
    assert refused is not None and "py-tests: 3 failed (test_terrain_seam)" in refused.reason

    (violation,) = _pass(db_session)
    assert _runs(runs) == 1, "the same tip is not pushed again"
    assert "not retried until the branch moves" in violation.detail
    assert "test_terrain_seam" in violation.detail, "the hook's own words reach the report"

    _commit(clone, "second.txt", "a later landing")
    _pass(db_session)
    assert _runs(runs) == 2, "a moved tip is pushed again"


def test_a_push_that_succeeds_forgets_its_refusal(clone: Path) -> None:
    runs = _hook(clone, "exit 1")
    _git(clone, "checkout", "-q", "-b", BRANCH)
    tip = _commit(clone, "landed.txt", "landed")
    assert push_branch(clone, BRANCH) is False
    assert refusal_at(clone, BRANCH, tip) is not None

    _hook(clone, "exit 0")
    assert push_branch(clone, BRANCH) is True
    assert refusal_at(clone, BRANCH, tip) is None
    assert _runs(runs) == 2


def test_a_remote_that_cannot_be_reached_is_retried_and_not_recorded(tmp_path: Path) -> None:
    """Exit 128 comes before any hook runs: cheap, and usually transient."""
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "--initial-branch=main", ".")
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    _git(work, "remote", "add", "origin", str(tmp_path / "nowhere.git"))
    tip = _commit(work, "base.txt", "base")

    assert push_branch(work, "main") is False
    assert refusal_at(work, "main", tip) is None


# ---- a push that runs out of time ---------------------------------------------------

#: The push budget the deadline tests pass. It reaches only the refusal's words:
#: the deadline itself passes when the hook has written, not after 2 real seconds.
BUDGET_SECONDS = 2


@contextmanager
def _deadline_passes_once_written(marker: Path):
    """`git push` whose deadline passes the moment its hook has written `marker`.

    `run_git_to_deadline` gets the real git and the real hook, and its kill of the
    process tree and its drain of the pipe afterwards are real. Only the wait is
    not: Popen returns once the hook has done its part, and the first
    `communicate(timeout=...)` raises as a passed deadline does. With a real 2s
    deadline, a loaded host let it pass before the hook had printed, the shape
    that blocked lg-carry-product-896's landing (#1473).
    """
    real_popen = subprocess.Popen

    def spawn(argv, *args, **kwargs):
        process = real_popen(argv, *args, **kwargs)
        if list(argv[:2]) != ["git", "push"]:
            return process
        give_up = time.monotonic() + 60
        while not marker.exists():
            assert time.monotonic() < give_up, "the pre-push hook never wrote its marker"
            time.sleep(0.01)
        communicate = process.communicate

        def expire_first(input=None, timeout=None):  # noqa: A002 - Popen's own name
            if timeout is not None and not getattr(process, "_expired_once", False):
                process._expired_once = True
                raise subprocess.TimeoutExpired(process.args, timeout)
            return communicate(input=input, timeout=timeout)

        process.communicate = expire_first
        return process

    faked = SimpleNamespace(**{**vars(subprocess), "Popen": spawn})
    with mock.patch.object(git_subprocess, "subprocess", faked):
        yield


def test_a_timed_out_push_stops_its_hook_and_what_left_the_hooks_group(clone: Path) -> None:
    """lefthook starts capacity-run.sh in a process group of its own, so killing git,
    or git's group, left the hook waiting in the capacity line for nobody."""
    pid_file = clone.parent / "waiter.pid"
    waiter = (
        f"{sys.executable} -c 'import os,time; os.setpgid(0,0); "
        f'open("{pid_file}","w").write(str(os.getpid())); time.sleep(120)\''
    )
    _hook(clone, waiter)
    _git(clone, "checkout", "-q", "-b", BRANCH)
    tip = _commit(clone, "landed.txt", "landed")

    with _deadline_passes_once_written(pid_file):
        assert push_branch(clone, BRANCH, timeout=BUDGET_SECONDS) is False
    waiter_pid = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 5
    while pid_alive(waiter_pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not pid_alive(waiter_pid), "the hook's own process group was killed too"
    held = refusal_at(clone, BRANCH, tip)
    assert held is not None and held.reason.startswith(f"unfinished: stopped at {BUDGET_SECONDS}s")
    assert held.retry_after, "nothing had failed, so it is asked again later"


def test_descendants_follow_parent_pids_across_process_groups() -> None:
    parents = {10: 1, 11: 10, 12: 11, 13: 12, 20: 1, 21: 20}
    assert descendants(10, parents) == {11, 12, 13}
    assert descendants(13, parents) == set()


# ---- a pass's push budget; a repository with no remote ---------------------------


def test_a_pass_starts_no_push_past_its_budget_and_leaves_the_rest_for_the_next(
    db_session: Session, clone: Path, workspace: Workspace
) -> None:
    """Pushes run inside the reconciliation pass; at up to 600s each, eleven of them
    held every other repair up for an hour or more."""
    for name in ("a", "b", "c"):
        _git(clone, "checkout", "-q", "-b", f"integration/lg-milestone-{name}", "main")
        _commit(clone, f"{name}.txt", name)
    found = landings_reach_a_remote(db_session)
    assert len(found) == 3, "the control: three unbacked branches"
    over = landing_backup.PASS_PUSH_BUDGET_SECONDS
    readings = iter([0.0, 0.0, float(over)])

    assert back_up_landings(db_session, found, clock=lambda: next(readings, float(over))) == 1
    assert len(landings_reach_a_remote(db_session)) == 2, "two are left for the next pass"

    assert back_up_landings(db_session, landings_reach_a_remote(db_session)) == 2
    assert landings_reach_a_remote(db_session) == []


def test_a_repository_with_no_remote_is_reported_and_not_pushed(
    db_session: Session, tmp_path: Path, monkeypatch
) -> None:
    """lg898-canvas and lg898-canvas-2: four branches failed the same push every pass."""
    work = tmp_path / "remoteless"
    work.mkdir()
    _git(work, "init", "--initial-branch=main", ".")
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    _commit(work, "base.txt", "base")
    _git(work, "checkout", "-q", "-b", BRANCH)
    _commit(work, "landed.txt", "landed")
    db_session.add(Workspace(slug=f"ws-{uuid4().hex[:8]}", name="ws", repo_path=str(work)))
    db_session.commit()
    pushes: list[str] = []
    monkeypatch.setattr(landing_backup, "push_branch", lambda _root, branch: pushes.append(branch))

    (violation,) = landings_reach_a_remote(db_session)
    assert "has no `origin` remote" in violation.detail

    assert back_up_landings(db_session, [violation]) == 0
    assert pushes == []


# ---- what a refusal says; a push that only ran out of time ------------------------


def test_a_check_that_failed_before_the_deadline_is_a_refusal_named_by_the_check(
    clone: Path,
) -> None:
    """2026-12-17: all six live refusals read "timed out" though a check had failed."""
    written = clone.parent / "written"
    _hook(
        clone,
        "printf \"\\033[31mcapacity: 'pre-push web-backend-tests · blobert@main' exited 1 "
        f'after waiting 0s\\033[0m\\n"\n: > {written}\nsleep 30',
    )
    _git(clone, "checkout", "-q", "-b", BRANCH)
    tip = _commit(clone, "landed.txt", "landed")

    with _deadline_passes_once_written(written):
        assert push_branch(clone, BRANCH, timeout=BUDGET_SECONDS) is False
    refused = refusal_at(clone, BRANCH, tip)
    assert refused is not None and not refused.retry_after, "held until the branch moves"
    assert refused.reason.startswith("failed pre-push web-backend-tests (exit 1)")
    assert "\x1b[" not in refused.reason, "no terminal colour codes in the record"


def test_an_unfinished_push_is_asked_again_once_its_retry_time_passes(clone: Path) -> None:
    _git(clone, "checkout", "-q", "-b", BRANCH)
    tip = _commit(clone, "landed.txt", "landed")

    record_refusal(clone, BRANCH, tip, "unfinished", retry_in=timedelta(hours=1))
    assert refusal_at(clone, BRANCH, tip) is not None
    record_refusal(clone, BRANCH, tip, "unfinished", retry_in=timedelta(seconds=-1))
    assert refusal_at(clone, BRANCH, tip) is None


def test_the_repair_gives_its_pushes_the_longer_deadline(
    db_session: Session, clone: Path, workspace: Workspace, monkeypatch
) -> None:
    _git(clone, "checkout", "-q", "-b", BRANCH)
    _commit(clone, "landed.txt", "landed")
    deadlines: list[float] = []
    monkeypatch.setattr(
        landing_backup, "push_branch", lambda _root, _branch, timeout: deadlines.append(timeout)
    )

    _pass(db_session)

    assert deadlines == [landing_backup.BACKUP_PUSH_TIMEOUT_SECONDS]
    assert landing_backup.BACKUP_PUSH_TIMEOUT_SECONDS > landing_backup.PUSH_TIMEOUT_SECONDS


def test_a_diverged_branch_is_logged_once_and_named_every_pass(
    db_session: Session, clone: Path, workspace: Workspace, caplog
) -> None:
    """lor-shared-groundwork-52 logged the same warning 25 times in two hours."""
    _git(clone, "checkout", "-q", "-b", BRANCH)
    _commit(clone, "landed.txt", "landed")
    _git(clone, "push", "-q", "origin", BRANCH)
    _commit(clone, "fix.txt", "remote only")
    _git(clone, "push", "-q", "origin", BRANCH)
    _git(clone, "reset", "-q", "--hard", "HEAD~1")
    _commit(clone, "local.txt", "local only")
    _git(clone, "fetch", "-q", "origin")

    with caplog.at_level(logging.WARNING, logger=landing_backup.__name__):
        for _ in range(3):
            (violation,) = _pass(db_session)
            assert "needs a person" in violation.detail
    assert sum("has diverged" in r.getMessage() for r in caplog.records) == 1


# ---- work the remote's base already holds -------------------------------------------


def _squashed_onto_main(clone: Path) -> str:
    """Two landings on BRANCH, squashed onto local main the way a publish does it."""
    _git(clone, "checkout", "-q", "-b", BRANCH)
    _commit(clone, "one.txt", "first child")
    tip = _commit(clone, "two.txt", "second child")
    _git(clone, "checkout", "-q", "main")
    _git(clone, "merge", "-q", "--squash", BRANCH)
    _git(clone, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "publish the tree")
    return tip


def test_a_branch_squashed_onto_the_remote_base_is_backed_up(
    db_session: Session, clone: Path, workspace: Workspace
) -> None:
    """lor-shared-groundwork-52: on main as #80, reported as losing 78 commits for 18 days."""
    tip = _squashed_onto_main(clone)
    _git(clone, "push", "-q", "origin", "main")

    assert remote_refs_containing(clone, tip) == []
    assert landings_reach_a_remote(db_session) == []


def test_a_squash_only_on_the_local_base_is_still_reported(
    db_session: Session, clone: Path, workspace: Workspace
) -> None:
    """A main nobody pushed is on the same disk as the branch, so it backs up nothing."""
    _squashed_onto_main(clone)

    (violation,) = landings_reach_a_remote(db_session)
    assert violation.subject_id == f"{workspace.slug}:{BRANCH}"


def test_a_landing_after_the_publish_is_still_reported(
    db_session: Session, clone: Path, workspace: Workspace
) -> None:
    """The base holds the tree as published, not what landed on the branch since."""
    _squashed_onto_main(clone)
    _git(clone, "push", "-q", "origin", "main")
    _git(clone, "checkout", "-q", BRANCH)
    _commit(clone, "three.txt", "landed after the publish")

    (violation,) = landings_reach_a_remote(db_session)
    assert violation.subject_id == f"{workspace.slug}:{BRANCH}"


def test_a_branch_git_cannot_compare_with_the_base_stays_reported(
    db_session: Session, clone: Path, workspace: Workspace, monkeypatch, caplog
) -> None:
    _squashed_onto_main(clone)
    _git(clone, "push", "-q", "origin", "main")

    def unreadable(*_args):
        raise RuntimeError("fatal: bad object")

    monkeypatch.setattr(landing_backup, "landing_commit", unreadable)
    with caplog.at_level(logging.WARNING, logger=landing_backup.__name__):
        (violation,) = landings_reach_a_remote(db_session)

    assert violation.subject_id == f"{workspace.slug}:{BRANCH}"
    assert any("fatal: bad object" in r.getMessage() for r in caplog.records)


# ---- the hook tests the pushed tree, not the primary checkout ---------------------


def test_the_hook_runs_on_the_pushed_tip_not_the_primary_checkouts_files(clone: Path) -> None:
    """2026-12-17: every refusal tested blobert's primary checkout (ten commits
    behind, uncommitted work, a local scratch/.env), not the branch."""
    _git(clone, "checkout", "-q", "-b", BRANCH)
    _commit(clone, "landed.txt", "landed")
    _git(clone, "checkout", "-q", "main")
    (clone / "local-only.env").write_text("PROVIDER=triposr\n", encoding="utf-8")
    runs = _hook(
        clone,
        "test -f landed.txt || { echo 'not the pushed tree'; exit 1; }\n"
        "test ! -f local-only.env || { echo 'saw the primary checkout'; exit 1; }",
    )

    assert push_branch(clone, BRANCH) is True
    assert _runs(runs) == 1


def test_a_backup_push_does_not_wait_on_the_merge_queues_push_checkout(clone: Path) -> None:
    """Its pushes may run for most of half an hour; sharing one lock would hold the
    merge queue's push of the same repository that long, and the other way round."""
    _git(clone, "checkout", "-q", "-b", BRANCH)
    _commit(clone, "landed.txt", "landed")
    lock = clone / ".git" / f"{PUSH_CHECKOUT_DIR}.lock"
    done: list[bool] = []
    with lock.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        pusher = threading.Thread(target=lambda: done.append(push_branch(clone, BRANCH)))
        pusher.start()
        pusher.join(timeout=30)
        pushed_while_held = list(done)
        fcntl.flock(held, fcntl.LOCK_UN)
    pusher.join(timeout=60)
    assert pushed_while_held == [True], "the backup waited on the merge queue's push checkout"


def test_refusals_recorded_from_the_primary_checkout_are_dropped(clone: Path) -> None:
    _git(clone, "checkout", "-q", "-b", BRANCH)
    tip = _commit(clone, "landed.txt", "landed")
    retired = clone / ".git" / "loregarden-backup-refused.json"
    retired.write_text(
        json.dumps({BRANCH: {"tip": tip, "at": "2026-12-17T19:25:19+00:00", "reason": "x"}}),
        encoding="utf-8",
    )

    assert refusal_at(clone, BRANCH, tip) is None
    assert not retired.exists()


def test_a_refusal_with_no_repository_to_keep_it_in_is_reported_not_raised(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        record_refusal(tmp_path, "main", "abc123", "refused")

    assert refusal_at(tmp_path, "main", "abc123") is None
    assert any(
        str(tmp_path) in record.getMessage() and "no git dir" in record.getMessage()
        for record in caplog.records
    )
