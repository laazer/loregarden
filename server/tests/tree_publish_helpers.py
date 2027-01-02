"""A repository with a remote, and a tree whose child has landed, for publish tests."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Ticket,
    WorkItemType,
    Workspace,
)
from loregarden.services import (
    base_delivery,
    landing_claims,
    landing_repairs,
    process_claims,
    publish_cards,
    tree_publish_claims,
    tree_publish_scheduler,
    unpublished_trees,
)
from loregarden.services.land_ticket import land_ticket
from loregarden.services.target_branch import resolve_target_branch
from sqlmodel import Session, select
from tests.repo_templates import from_template
from tests.worktree_helpers import commit_on, git, make_repo, make_tree_ticket

PR = "https://github.com/example/repo/pull/7"
FULL_CHAIN = {"commit": True, "push": True, "tree_open_pr": True, "tree_auto_merge": True}
NO_PUSH_CHAIN = {"commit": True, "push": False}


def repo_with_remote(tmp_path: Path) -> Path:
    """`make_repo`'s repository, pushed to a bare `origin` beside it.

    The pair is copied from a per-process template; only the remote's URL,
    which is absolute, is pointed at this copy's `remote.git`.
    """
    root = from_template(
        tmp_path / "with-remote", "repo_with_remote", _build_with_remote, repos=("project",)
    )
    repo = root / "project"
    git(repo, "remote", "set-url", "origin", str(root / "remote.git"))
    return repo


def _build_with_remote(root: Path) -> None:
    root.mkdir()
    repo = make_repo(root)
    remote = root / "remote.git"
    git(root, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "-u", "origin", "main")


def make_workspace(session: Session, repo: Path, slug: str) -> Workspace:
    ws = Workspace(slug=slug, name=slug, repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def landed_tree(
    session: Session,
    workspace: Workspace,
    repo: Path,
    *,
    root_id: str = "ms",
    chain: dict | None = None,
    filename: str = "c1.txt",
) -> tuple[Ticket, Ticket, str]:
    """`tree_with_child_branch`, with the child landed and nothing published."""
    ms, child, target = tree_with_child_branch(
        session, workspace, repo, root_id=root_id, chain=chain, filename=filename
    )
    assert land_ticket(session, child, workspace).ok
    session.refresh(child)
    return ms, child, target


def squash_onto_remote_main(repo: Path, filename: str = "c1.txt") -> None:
    """A PR squash-merged on GitHub: the branch's content as one base commit."""
    commit_on(repo, "main", filename, "child work\n")
    git(repo, "push", "-q", "origin", "main")


def fake_gh(*, failing: str = ""):
    """`git_automation._gh`: lists no PR and opens one at `PR`.

    ``failing`` names the `gh pr` subcommand to refuse (`create`). Auto-merge goes
    through the merge queue, not `gh`; refuse it by patching `merge_queue.enqueue`.
    """

    def fake(args, cwd):
        if args[:2] == ["pr", "list"]:
            return subprocess.CompletedProcess(args, 0, stdout="\n", stderr="")
        if failing and args[:2] == ["pr", failing]:
            return subprocess.CompletedProcess(
                args, 1, stdout="", stderr=f"gh pr {failing} refused"
            )
        return subprocess.CompletedProcess(args, 0, stdout=f"{PR}\n", stderr="")

    return fake


def tree_with_child_branch(
    session: Session,
    workspace: Workspace,
    repo: Path,
    *,
    root_id: str = "ms",
    chain: dict | None = None,
    filename: str = "c1.txt",
) -> tuple[Ticket, Ticket, str]:
    """A milestone and a child with one commit on its branch, not yet landed.

    Returns (root, child, the integration branch it lands on).
    """
    ms = make_tree_ticket(
        session,
        workspace,
        root_id,
        kind=WorkItemType.MILESTONE,
        git_automation_json=json.dumps(chain or FULL_CHAIN),
    )
    child = make_tree_ticket(session, workspace, f"{root_id}-c1", parent=ms)
    target = resolve_target_branch(session, child, workspace, repo_root=repo)
    git(repo, "branch", child.branch, target)
    commit_on(repo, child.branch, filename, "child work\n")
    return ms, child, target


def clear_process_state() -> None:
    """The module-level caches and guards these tests cross."""
    base_delivery._FETCHED.clear()
    base_delivery._NOT_HELD.clear()
    unpublished_trees._ATTEMPTED.clear()
    publish_cards._CARD_TIPS.clear()
    tree_publish_scheduler._IN_FLIGHT.clear()
    tree_publish_scheduler._AGAIN.clear()
    # Both registries, and the actor they share. `tree_publish_claims._HELD_HERE`
    # was a module-level dict; the state is per instance now (`process_claims`),
    # and `_TAKING_HERE` was never cleared at all — a take that died mid-write
    # left a marker the next test read as "this process is taking it".
    tree_publish_claims.reset_process_state()
    landing_claims.reset_process_state()
    process_claims.reset_actor()
    landing_repairs._IN_FLIGHT.clear()


def pending_publish_cards(session: Session, root: Ticket) -> list[Approval]:
    """The pending "Publish failed" cards on ``root``, read fresh."""
    session.expire_all()
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == root.id,
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.status == ApprovalStatus.PENDING,
                Approval.title == tree_publish_scheduler.publish_card_title(root),
            )
        ).all()
    )


def refuse_publish_pushes(repo: Path) -> Path:
    """The remote takes the base but refuses every publish ref, as a pull-only account does.

    Returns the hook, so a test can lift the refusal by deleting it.
    """
    hook = repo.parent / "remote.git" / "hooks" / "pre-receive"
    hook.write_text(
        "#!/bin/sh\nwhile read old new ref; do\n"
        '  case "$ref" in refs/heads/publish/*) echo "denied" >&2; exit 1;; esac\n'
        "done\n"
    )
    hook.chmod(0o755)
    return hook
