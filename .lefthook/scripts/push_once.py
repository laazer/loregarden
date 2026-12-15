#!/usr/bin/env python3
"""One pre-push suite per (repository, pushed ref), however many pushes race.

    push_once.py <suite> -- <command…>

Wraps a pre-push suite. Two pushes of the same branch from the same repository
each run lefthook, each books a heavy capacity lease, and each runs the same
~300-file pytest selection; neither knows the other exists. Measured on this
machine 2026-12-15 (lg-carry-product-3353): the control plane's chat publish
(`baxter_chat_run_service.execute_chat_publish_background`) and the turn's own
`git push` raced ten times in one session, and every pair was hand-killed.

`_PUBLISH_LOCKS` serializes two *publishes* of one chat thread, but it is keyed
on the chat session, so it cannot see an agent run, a stage, or a person running
`git push` on the same ref. This lock is keyed on the ref itself, which is what
every pusher shares.

The second holder waits for the first's suite — the lock is held for the whole
command, not just the check — and then re-reads the remote. If the remote now
contains its local tip the first push landed its work, so there is nothing left
to test: it says so and exits 0. Nothing is dropped: a tip the remote does not
have still runs its own suite, because the work is genuinely different.

Exit 0 here lets git proceed with its own push. That push is often a fast
"Everything up-to-date", but not always: once the winner has moved the ref, git
still sends the update it planned against the older value and the server refuses
it. A publish reads that refusal against `git ls-remote` and calls it success
when the ref holds exactly the commit it carried (lg-carry-product-3362).

Never silent: the skip prints to the push's own output and logs at warning.
The wait prints who is ahead.

`flock(1)` is not on macOS, so the lock is `fcntl.flock` on a file in the git
*common* directory, held through `os.execvp` by an inheritable descriptor. Not
`$TMPDIR`: it differs between a shell's push and the control plane's own, which
gave two pushes of one branch two locks and two heavy suites.
"""

from __future__ import annotations

import fcntl
import hashlib
import logging
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

#: How long a second pusher waits for the first's suite before running its own.
#: A heavy suite plus its time in the capacity line is the wall limit (1800s)
#: plus the stall timeout (3600s); past that the holder is hung, not slow, and
#: waiting longer only hides it.
WAIT_SECONDS = int(os.environ.get("LOREGARDEN_PUSH_LOCK_WAIT_SECONDS", "5400"))

#: How often a waiter re-asks for the lock. Five seconds is granular enough for
#: a suite measured in minutes and costs nothing while idle; the tests set it
#: small so a race that resolves in milliseconds is not rounded up to a poll.
_POLL_SECONDS = float(os.environ.get("LOREGARDEN_PUSH_LOCK_POLL_SECONDS", "5"))

logger = logging.getLogger("loregarden.push_once")


#: Variables that bind git to a repository regardless of cwd. The pre-push hook
#: runs with GIT_DIR set, so every read here would otherwise answer for whichever
#: repository git chose — the exact confusion this guard must not have when it
#: decides whether a ref is already pushed. `services.git.git_subprocess.run_git`
#: does this in-server; a hook script is stdlib-only and cannot import it.
_REPO_BINDING = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY")


def _git_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in _REPO_BINDING}


def _git(*args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        env=_git_env(),
    )
    return done.stdout.strip() if done.returncode == 0 else ""


def common_dir() -> Path | None:
    """The git common directory, absolute, or None when git would not answer."""
    common = _git("rev-parse", "--git-common-dir") or _git("rev-parse", "--git-dir")
    return Path(common).resolve() if common else None


def ref_key() -> tuple[str, str]:
    """(repository, branch) this push is for, as the lock is keyed and labelled.

    The git *common* directory, so every worktree of one repository shares one
    key — the race this exists for is two pushers of one branch, and a worktree
    pushes its parent's refs.
    """
    common = common_dir()
    repo = str(common.parent) if common else os.getcwd()
    branch = os.environ.get("LOREGARDEN_PUSH_REF", "") or _git("branch", "--show-current")
    return repo, branch


def lock_path(repo: str, branch: str) -> Path:
    """Where the lock for this (repository, ref) lives.

    Inside the git common directory, beside the pass receipts and the scratch
    log, because that is the one directory every pusher of this repository
    shares by construction. `$TMPDIR` is not: this machine points a shell's
    TMPDIR at a scratch volume (/Volumes/lg-scratch/tmp) while the control
    plane's own pushes inherit launchd's (/var/folders/…/T). Two pushes of one
    branch then took two different locks and each ran its own heavy suite —
    the exact race this guard exists for, passing straight through it.
    """
    digest = hashlib.sha256(f"{repo}\n{branch}".encode()).hexdigest()[:16]
    common = common_dir()
    roots = [common] if common else []
    roots.append(Path(tempfile.gettempdir()))
    for root in roots:
        directory = root / "loregarden-push-locks"
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            print(
                f"pre-push: cannot hold the push lock under {directory} ({error}); "
                "falling back, so a concurrent push of this ref may run a second suite.",
                file=sys.stderr,
                flush=True,
            )
            logger.warning("push_once: lock directory %s unusable: %s", directory, error)
            continue
        return directory / f"{digest}.lock"
    return Path(tempfile.gettempdir()) / f"loregarden-push-{digest}.lock"


def remote_has_tip(branch: str, *, remote: str = "origin") -> bool:
    """Whether `remote/branch` already contains this checkout's local tip.

    False whenever it cannot be answered — no branch, no local tip, no such ref
    on the remote, a network that refused. The suite then runs, which is the
    safe direction: this guard may never drop a push's only test.
    """
    if not branch:
        return False
    local = _git("rev-parse", "--verify", "HEAD")
    if not local:
        return False
    listed = _git("ls-remote", remote, f"refs/heads/{branch}")
    if not listed:
        return False
    remote_sha = listed.split()[0]
    if remote_sha == local:
        return True
    ancestor = subprocess.run(  # noqa: S603
        ["git", "merge-base", "--is-ancestor", local, remote_sha],  # noqa: S607
        capture_output=True,
        check=False,
        env=_git_env(),
    )
    return ancestor.returncode == 0


def _acquire(handle, waited_message: str) -> bool:
    """Take the lock, waiting up to WAIT_SECONDS. False when it never came free."""
    deadline = time.monotonic() + WAIT_SECONDS
    announced = False
    while True:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        # silent-ok: LOCK_NB answers "someone else holds it" by raising, which is
        # this loop's normal path, not a failure. Both outcomes are surfaced by
        # the caller: the wait prints who is ahead, and a deadline reached logs at
        # warning and runs the suite anyway.
        except OSError:
            if time.monotonic() >= deadline:
                return False
            if not announced:
                print(waited_message, flush=True)
                announced = True
            # Never sleep past this waiter's own deadline: with a wait shorter
            # than the poll interval, a fixed sleep spends the whole interval
            # before noticing the deadline it already passed.
            time.sleep(min(_POLL_SECONDS, max(0.0, deadline - time.monotonic())))
        else:
            return True


def main(argv: list[str]) -> int:
    if "--" not in argv:
        print("usage: push_once.py <suite> -- <command…>", file=sys.stderr)
        return 2
    split = argv.index("--")
    suite = argv[0] if split > 0 else "pre-push suite"
    command = argv[split + 1 :]
    if not command:
        print("usage: push_once.py <suite> -- <command…>", file=sys.stderr)
        return 2

    repo, branch = ref_key()
    place = f"{Path(repo).name}@{branch}" if branch else Path(repo).name
    path = lock_path(repo, branch)
    handle = path.open("a+")
    os.set_inheritable(handle.fileno(), True)
    waiting = (
        f"pre-push: another push of {place} is running {suite}; waiting for it "
        f"rather than running a second copy (lock {path})."
    )
    if not _acquire(handle, waiting):
        print(
            f"pre-push: waited {WAIT_SECONDS}s for the push of {place} ahead of this one and it "
            f"never finished; running {suite} anyway.",
            file=sys.stderr,
            flush=True,
        )
        logger.warning("push_once: lock on %s never came free; running %s", place, suite)
        os.execvp(command[0], command)  # noqa: S606

    if remote_has_tip(branch):
        message = (
            f"pre-push: {suite} skipped: origin/{branch} already contains this tip — the push of "
            f"{place} that ran ahead of this one tested and pushed the same commits."
        )
        print(message, flush=True)
        print(
            "pre-push: nothing here is untested. The remote already holds this tip, so git may "
            "still refuse the ref update it planned against the older value; a publish reads "
            "that refusal as success once ls-remote reports exactly this commit.",
            flush=True,
        )
        logger.warning("push_once: %s", message)
        return 0

    os.execvp(command[0], command)  # noqa: S606
    return 0  # unreachable: execvp replaces this process


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
