"""Commit and push a ticket's workspace changes to its branch."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path

from loregarden.db.write_lock_hold import refuse_slow_work_under_write_lock
from loregarden.mcp.shaped_errors import UnknownWorkspaceSlug
from loregarden.models.domain import Ticket
from loregarden.services.branch_names import resolve_ticket_branch, validate_branch_name
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.git.git_tree_paths import working_tree_paths
from loregarden.services.own_tree_files import excluding_own_files
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session

logger = logging.getLogger(__name__)


class NothingToCommitError(ValueError):
    """Raised when the workspace has no working-tree changes to commit."""


def head_commit_sha(repo_root: Path) -> str:
    """Current HEAD, or "" when the workspace has no commits or is not a repo.

    Evidence is stamped with this server-side rather than taken from the agent:
    an agent that picks its own sha can claim proof against a commit its work
    predates.

    "Not a repo" includes "not a directory". A workspace whose repo_path does not
    exist on this machine made `subprocess` raise on the missing cwd rather than
    returning the empty string this promises — so a caller doing nothing more
    than asking which commit is current inherited an exception from a path it
    never touched.
    """
    try:
        proc = run_git(
            ["rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
        )
    except OSError:
        logger.warning(
            "Could not read HEAD of %s; evidence for this run carries no commit sha",
            repo_root,
            exc_info=True,
        )
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def commit_paths(session: Session, ticket: Ticket, message: str, paths: Iterable[str]) -> bool:
    """Commit only `paths` on the checked-out branch. Returns False if nothing staged.

    The scoped counterpart to committing the whole tree: anything the ticket's
    own work did not touch stays uncommitted, so unrelated edits sitting in the
    workspace are never swept into this ticket's history.
    """
    wanted = sorted({path for path in paths if path})
    if not wanted:
        return False

    workspace = workspace_for_ticket(session, ticket)
    if not workspace:
        return False
    if not (resolve_workspace_root(workspace) / ".git").exists():
        return False
    # The stage wrote these paths in the ticket's worktree. Staging them in the
    # shared checkout would match nothing and silently commit no work.
    repo_root = resolve_ticket_root(session, ticket, workspace)
    return commit_paths_in(repo_root, message, wanted)


def commit_paths_in(repo_root: Path, message: str, paths: Iterable[str]) -> bool:
    """`commit_paths` against an explicit tree, for callers that know theirs.

    A fan-out attempt's tree is one of those: it belongs to the attempt, not to
    the ticket, so resolving the ticket's worktree would commit in the wrong
    place.
    """
    wanted = sorted({path for path in paths if path})
    if not wanted:
        return False

    # Only stage what is still dirty; a path recorded earlier may have been
    # committed or reverted since, and `git add` on a pathspec matching nothing
    # is an error rather than a no-op.
    # Nothing to commit if we cannot see what is dirty — better than
    # committing a guess.
    live = (working_tree_paths(repo_root) or set()) & set(wanted)
    return _add_and_commit(repo_root, message, live)


def commit_all_dirty_in(repo_root: Path, message: str) -> bool:
    """Commit every path dirty in `repo_root` right now. False if none were.

    The dirty set is read here, immediately before the commit that consumes it,
    rather than taken from a caller: a set read earlier and carried in would
    name paths reverted since, and `git add` on a pathspec matching nothing is
    an error (lg-build-verification-847).
    """
    return _add_and_commit(repo_root, message, working_tree_paths(repo_root) or set())


def _ignored(repo_root: Path, paths: set[str]) -> set[str]:
    """Those of ``paths`` that git ignores and does not track."""
    checked = run_git(
        ["check-ignore", "--stdin", "-z"],
        cwd=repo_root,
        input="\0".join(sorted(paths)),
        capture_output=True,
        text=True,
    )
    if checked.returncode not in (0, 1):  # 1 is "none of them"
        raise ValueError((checked.stderr or "git check-ignore failed").strip())
    return {path for path in checked.stdout.split("\0") if path}


def _already_removed(repo_root: Path, paths: set[str]) -> set[str]:
    """Those of ``paths`` the index already records as gone.

    A path renamed or `git rm`-ed by the stage is dirty (git status reports the
    deletion) but is on neither disk nor the index, and `git add` of a pathspec
    matching nothing is fatal, not a no-op — the error that blocked
    lg-carry-product-3279 was `pathspec '.lefthook/scripts/ts_git_diff.cjs' did
    not match any files` after the stage renamed that gate script. The index
    already holds the removal, so the commit needs no add for it at all.

    A deletion the stage has NOT staged is a different case and stays in: the
    path is absent from disk but still listed by `ls-files`, and `git add` of it
    is what records the removal.
    """
    listed = run_git(
        ["ls-files", "-z", "--", *sorted(paths)],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if listed.returncode != 0:
        raise ValueError((listed.stderr or "git ls-files failed").strip())
    indexed = {path for path in listed.stdout.split("\0") if path}
    return {path for path in paths if path not in indexed and not (repo_root / path).exists()}


def _add_and_commit(repo_root: Path, message: str, live: set[str]) -> bool:
    if not live:
        return False
    # The commit runs the repository's pre-commit hooks: minutes, under load.
    refuse_slow_work_under_write_lock(f"git commit in {repo_root}")

    # A path that is dirty and ignored was untracked with `git rm --cached`: the
    # index already holds its removal, and `git add` of it is an error.
    # What is left git either does not ignore or already tracks. A tracked file
    # inside an ignored directory (a marker under an excluded `.loregarden/`) is
    # still refused by `git add` unless forced; nothing ignored-and-untracked is
    # left for `-f` to pull in.
    nameable = live - _ignored(repo_root, live)
    to_add = sorted(nameable - _already_removed(repo_root, nameable))
    # Everything dirty was a removal the index already holds: nothing to add,
    # and `git add --` with no pathspec would stage the whole tree.
    if to_add:
        add = run_git(["add", "-f", "--", *to_add], cwd=repo_root, capture_output=True, text=True)
        if add.returncode != 0:
            raise ValueError((add.stderr or add.stdout or "git add failed").strip())

    commit = run_git(
        ["commit", "-m", message],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if commit.returncode != 0:
        combined = f"{commit.stdout}\n{commit.stderr}".lower()
        if "nothing to commit" in combined:
            return False
        raise ValueError((commit.stderr or commit.stdout or "git commit failed").strip())
    return True


def commit_and_push_ticket_branch(session: Session, ticket: Ticket) -> dict:
    """Commit and push the whole working tree for an operator-triggered request.

    Still `git add -A`, deliberately: this runs when a human asks to commit a
    ticket's branch, and their hand edits are part of that intent but were never
    recorded against any agent run. Scoping it to recorded paths would silently
    commit nothing. Automated commits go through commit_paths instead.
    """
    workspace = workspace_for_ticket(session, ticket)
    if not workspace:
        raise UnknownWorkspaceSlug(ticket.external_id)

    if not (resolve_workspace_root(workspace) / ".git").exists():
        raise ValueError("Workspace repo is not a git repository")

    # The ticket's tree, which is its worktree once it has run: `git add -A` in
    # the shared checkout would commit whatever else is sitting there and miss
    # everything the stages wrote.
    repo_root = resolve_ticket_root(session, ticket, workspace)

    branch = resolve_ticket_branch(ticket)
    validate_branch_name(branch)
    # Hooks on the commit and the push: minutes, under load.
    refuse_slow_work_under_write_lock(f"git commit and push in {repo_root}")

    add = run_git(
        ["add", "-A", *excluding_own_files(repo_root)],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if add.returncode != 0:
        raise ValueError((add.stderr or add.stdout or "git add failed").strip())

    message = f"{ticket.external_id}: {ticket.title}"
    commit = run_git(
        ["commit", "-m", message],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if commit.returncode != 0:
        combined = f"{commit.stdout}\n{commit.stderr}".lower()
        if "nothing to commit" in combined:
            raise NothingToCommitError(
                "No changes to commit on this branch. Check Branch Triage to review its state."
            )
        raise ValueError((commit.stderr or commit.stdout or "git commit failed").strip())

    push_branch(repo_root, branch)
    return {"branch": branch, "committed": True, "pushed": True}


def push_branch(repo_root: Path, branch: str) -> None:
    """Push ``branch`` to origin and track it there; ValueError with git's words when refused."""
    push = run_git(
        ["push", "-u", "origin", branch],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if push.returncode != 0:
        raise ValueError((push.stderr or push.stdout or "git push failed").strip())
