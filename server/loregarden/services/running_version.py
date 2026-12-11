"""Which commit the server and the operator's page are running, against main.

"Did the server pick my change up?" had no answer in the app. The checkout's
head says nothing about the process: `follow_main` fast-forwards the checkout on
every tick but reloads the server only when `server/` changed, and waits for
in-flight runs before it does. So the commit that matters is the one the
running process booted on, which `follow_main.remember_running_build` records
at startup, and the question is whether main has changed `server/` since then.

The client has the same split. Vite serves the checkout's files, but a page
keeps the modules it loaded until it is refreshed, so the page reports the
commit it was served at (stamped into `index.html`, `client/vite.config.ts`)
and this module counts the `client/` commits on main it lacks.

Reads only: no fetch. Main's tip is the remote-tracking ref `follow_main`
refreshes on each tick, so it is at most one tick old.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from loregarden.models.domain import FollowMainState
from loregarden.services.follow_main import SERVER_TREE, running_build
from loregarden.services.follow_main_status import read_follow_status
from loregarden.services.git.git_subprocess import run_git
from pydantic import BaseModel

#: A commit id a client may name. Anything else never reaches git's argv.
_SHA = re.compile(r"^[0-9a-f]{7,40}$")
_GIT_TIMEOUT_SECONDS = 10


def _git(repo_root: Path, args: list[str]) -> tuple[str, str]:
    """`git *args`'s stdout, stripped, and "" or the reason it failed."""
    try:
        result = run_git(
            args,
            cwd=str(repo_root),
            check=False,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return "", f"git {' '.join(args)} took over {_GIT_TIMEOUT_SECONDS}s"
    if result.returncode != 0:
        return "", f"git {' '.join(args)} failed: {result.stderr.strip() or result.returncode}"
    return result.stdout.strip(), ""


class CommitRef(BaseModel):
    sha: str
    short: str
    subject: str
    committed_at: str


class FollowView(BaseModel):
    state: FollowMainState
    detail: str
    at: str


class PartVersion(BaseModel):
    """One half (server or page): what it runs and what main has that it lacks.

    ``behind`` counts main's commits since ``running`` that touch this half's
    directory; None with ``error`` set when that could not be worked out, so
    "unknown" never reads as "up to date".
    """

    running: CommitRef | None = None
    behind: int | None = None
    error: str = ""


class RunningVersion(BaseModel):
    main: CommitRef | None
    main_error: str = ""
    server: PartVersion
    booted_at: str = ""
    client: PartVersion | None = None
    follow: FollowView | None = None
    follow_error: str = ""


def _commit(repo_root: Path, ref: str) -> tuple[CommitRef | None, str]:
    out, error = _git(repo_root, ["log", "-1", "--format=%H%x00%h%x00%s%x00%cI", ref, "--"])
    if error:
        return None, error
    sha, short, subject, committed_at = out.split("\x00")
    return CommitRef(sha=sha, short=short, subject=subject, committed_at=committed_at), ""


def _part(repo_root: Path, sha: str, main_ref: str, directory: str) -> PartVersion:
    running, error = _commit(repo_root, sha)
    if running is None:
        return PartVersion(error=error)
    count, error = _git(
        repo_root, ["rev-list", "--count", f"{running.sha}..{main_ref}", "--", directory]
    )
    if error:
        return PartVersion(running=running, error=error)
    return PartVersion(running=running, behind=int(count))


def running_version(repo_root: Path, base_branch: str, client_sha: str) -> RunningVersion:
    """The server's and (when named) the page's commit, each against main.

    Raises ValueError for a ``client_sha`` that is not a commit id.
    """
    if client_sha and not _SHA.match(client_sha):
        raise ValueError(f"not a commit id: {client_sha!r}")
    main_ref = f"refs/remotes/origin/{base_branch}"
    main, main_error = _commit(repo_root, main_ref)

    head, booted_at = running_build()
    if booted_at is None:
        server = PartVersion(error="this server has not recorded the commit it booted on")
    elif not head:
        server = PartVersion(error="this server could not read the commit it booted on")
    else:
        server = _part(repo_root, head, main_ref, SERVER_TREE)

    client = _part(repo_root, client_sha, main_ref, "client/") if client_sha else None

    follow: FollowView | None = None
    follow_error = ""
    try:
        status = read_follow_status(repo_root)
    except ValueError as exc:
        follow_error = str(exc)
    else:
        if status is not None:
            follow = FollowView(state=status.state, detail=status.detail, at=status.at)

    return RunningVersion(
        main=main,
        main_error=main_error,
        server=server,
        booted_at=booted_at.isoformat() if booted_at else "",
        client=client,
        follow=follow,
        follow_error=follow_error,
    )
