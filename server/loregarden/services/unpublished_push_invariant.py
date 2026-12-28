"""A branch pushed to origin for a live ticket that nothing is grading.

A green push is not a landing. Several turns in a row ended with a branch on
origin, its pre-push suite green, and no pull request: `fix/a-wake-names-its-age`
(lg-carry-product-3385) sat for hours, `fix/publish-skips-an-empty-tree`
(lg-carry-product-3358) for four more, and the only thing that found either was
an agent happening to tail a `/tmp` log. The work is where no check grades it,
no queue entry holds it, and the control plane does not know it exists: a hand
push writes no landing row, so the remote ref is the only state there is.

So the ref is what this reads. A candidate is a remote-tracking ref under
`refs/remotes/origin/` that is **not merged into the workspace's base branch
on origin** (`base_branch`: `main` here, `master` in loremaker) and whose tip
carries a `Ticket:` trailer naming a ticket this workspace still has open. The
trailer is what separates 8 refs from 400: the abandoned `claude/*` branches of
months past carry none, and a squash-merged branch's ticket is `done`.

It is covered — and so not a violation — when a live merge-queue entry's head
**is** that tip or descends from it. Descent matters: an integration branch is
graded through the publish commit cut from it, and the entry names the publish
head, not the integration tip.

**Report-only.** Opening a pull request needs a body only the author can
write — the fix-coverage section names an invariant and a test, the UX section
answers three questions about a surface — so this surfaces the branch and its
head sha rather than cutting a PR over a body nobody wrote. The failure was
never that the PR was missing; it was that nobody knew.

`EXPECTED` rather than `DEFECT`: a person or an agent pushing by hand is
outside the control plane, and no writer guard here can stop them. The finding
is the mechanism, so every violation is reported on every pass until a pull
request exists, backlog included.

`invariant_registry` lists it in `INVARIANTS`; `reconciliation.PERIODIC_STEPS`
schedules it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from loregarden.models.domain import (
    InvariantReentry,
    MergeQueueEntry,
    Ticket,
    TicketState,
)
from loregarden.models.domain.merge_queue_enums import MERGE_QUEUE_TERMINAL_STATES
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.delivered_by_trailer import TICKET_TRAILER
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Ticket states that mean the work is still outstanding. A `done` or `wont_do`
#: ticket's branch is the squash-merge leftover every landing leaves behind.
_LIVE_TICKET_STATES = (
    TicketState.BACKLOG,
    TicketState.IN_PROGRESS,
    TicketState.BLOCKED,
    TicketState.PARKED,
)

#: Record and field separators for the one `for-each-ref` call. A commit message
#: can contain anything printable, so the separators are the ASCII unit and
#: record separators — control bytes git passes through and no message carries.
#: Not NUL: argv cannot hold one, and the format string is an argument.
_FIELD = "\x1f"
_RECORD = "\x1e"

#: The remote's own HEAD, under both spellings git gives it; never a ticket's
#: work. The base branch needs no entry: `--no-merged` already leaves it out.
_REMOTE_HEAD = ("origin", "origin/HEAD")


@dataclass(frozen=True)
class _Candidate:
    """A remote ref ahead of the base whose tip names a ticket."""

    ref: str
    head_sha: str
    pushed_at: datetime | None
    ticket_external_id: str


def _parse_pushed_at(raw: str) -> datetime | None:
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        # A ref with no committer date is a tag object or a broken ref; the
        # violation still reports, and an unknown entry time reads as re-entry.
        logger.warning("unpublished-push: ref date %r is not an ISO timestamp", raw)
        return None


def _unmerged_refs(root: Path, base: str) -> list[_Candidate] | None:
    """Every ref under `refs/remotes/origin/` not merged into `base`.

    One git call for the whole repository: `--no-merged` does the ancestry
    filtering inside git, and `%(contents)` brings each tip's message back with
    it, so 400 refs cost one process instead of 800. Returns None when git could
    not answer — a repository mid-fetch, a `base` never fetched — which is
    undecided, not empty.
    """
    fields = (
        f"%(refname:short){_FIELD}%(objectname){_FIELD}"
        f"%(committerdate:iso-strict){_FIELD}%(contents){_RECORD}"
    )
    result = run_git(
        [
            "for-each-ref",
            "--no-merged",
            base,
            f"--format={fields}",
            "refs/remotes/origin/",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        logger.warning(
            "unpublished-push: for-each-ref in %s exited %d: %s",
            root,
            result.returncode,
            (result.stderr or "").strip()[:200],
        )
        return None

    candidates: list[_Candidate] = []
    for record in result.stdout.split(_RECORD):
        parts = record.strip("\n").split(_FIELD)
        if len(parts) < 4:
            continue  # the trailing fragment after the last record separator
        ref, sha, pushed, message = parts[0], parts[1], parts[2], parts[3]
        if ref in _REMOTE_HEAD or not sha:
            continue
        # The one reader of a bare `Ticket:` line in the tree. A second
        # spelling here read `Ticket: lg-example-77.` as a name with the period
        # still on it, so the branch matched no ticket and was dropped — the
        # invariant then reported nothing, which reads as "no unpublished
        # pushes" (lg-carry-product-3303, C9).
        trailer = TICKET_TRAILER.search(message)
        if trailer is None:
            continue
        candidates.append(_Candidate(ref, sha, _parse_pushed_at(pushed), trailer.group(1)))
    return candidates


def _live_entry_heads(session: Session, workspace_id: str) -> list[str]:
    """Head shas of this workspace's merge-queue entries that are still running."""
    return [
        head
        for head in session.exec(
            select(MergeQueueEntry.head_sha)
            .where(MergeQueueEntry.workspace_id == workspace_id)
            .where(col(MergeQueueEntry.state).not_in(list(MERGE_QUEUE_TERMINAL_STATES)))
        ).all()
        if head
    ]


def _graded_shas(root: Path, entry_heads: list[str], base: str) -> set[str] | None:
    """Every commit the live entry heads reach, so a tip one was cut from counts.

    One `rev-list` per live head — a handful at most — rather than one
    `merge-base --is-ancestor` per (candidate, head) pair: this pass reads every
    unmerged ref in the checkout, and the pairwise form costs a git process
    each, which is minutes on a checkout with a hundred branches.

    `None` is git failing to answer (an object this checkout has not fetched),
    so the caller retries the pass rather than reading a short set as
    "not graded".
    """
    reached: set[str] = set(entry_heads)
    for head in entry_heads:
        result = run_git(
            ["rev-list", head, "--not", base],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            logger.warning(
                "unpublished-push: rev-list %s in %s exited %d: %s",
                head[:12],
                root,
                result.returncode,
                (result.stderr or "").strip()[:200],
            )
            return None
        reached.update(line.strip() for line in result.stdout.splitlines() if line.strip())
    return reached


#: `git config --get` exits 1 when the key is unset, and only then.
_CONFIG_KEY_UNSET = 1


def _has_origin(root: Path) -> bool | None:
    """Whether this checkout has an `origin` remote; None when git could not say.

    A repository with no `origin` has nothing on a remote to grade, and never
    will until a person adds one. Reading it as "git could not answer" logged a
    warning on every pass for good: two disposable experiment workspaces and an
    archived test workspace, all created local-only, did so 93 times in the
    first ninety minutes of 2026-12-20's evening.
    """
    result = run_git(
        ["config", "--get", "remote.origin.url"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return True
    if result.returncode == _CONFIG_KEY_UNSET:
        return False
    logger.warning(
        "unpublished-push: git config in %s exited %d: %s",
        root,
        result.returncode,
        (result.stderr or "").strip()[:200],
    )
    return None


def _could_have_pushed(root: Path) -> bool:
    """Whether this checkout can hold a pushed branch this pass.

    No checkout yet, or no `origin`, means nothing was pushed from it. Git
    failing to read the remote is retryable: `_has_origin` has warned, and the
    next pass asks again.
    """
    if not (root / ".git").exists():
        return False
    return bool(_has_origin(root))


def pushed_branches_without_a_pull_request(session: Session) -> list[Violation]:
    """Remote refs ahead of the base branch, naming a live ticket, that no entry is grading."""
    violations: list[Violation] = []
    # Archived: a person said the workspace is finished with, so nothing in it is graded.
    for workspace in active_workspaces(session):
        root = resolve_workspace_root(workspace)
        if not _could_have_pushed(root):
            continue
        base = f"origin/{base_branch(workspace)}"
        candidates = _unmerged_refs(root, base)
        if candidates is None:
            continue  # retryable: git could not answer this pass
        if not candidates:
            continue
        entry_heads = _live_entry_heads(session, workspace.id)
        graded = _graded_shas(root, entry_heads, base)
        if graded is None:
            continue  # retryable: git could not answer this pass
        for candidate in candidates:
            ticket = session.exec(
                select(Ticket)
                .where(Ticket.workspace_id == workspace.id)
                .where(Ticket.external_id == candidate.ticket_external_id)
                .where(col(Ticket.state).in_(list(_LIVE_TICKET_STATES)))
            ).first()
            if ticket is None:
                continue
            if candidate.head_sha in graded:
                continue
            violations.append(
                Violation(
                    subject_id=candidate.ref,
                    ticket_id=ticket.id,
                    entered_at=candidate.pushed_at,
                    detail=(
                        f"{candidate.ref} is ahead of {base} at {candidate.head_sha[:12]} for "
                        f"{candidate.ticket_external_id} ({ticket.state.value}), and no live "
                        f"merge-queue entry grades it or anything cut from it"
                    ),
                )
            )
    return violations


def unpublished_push_count(session: Session) -> int:
    """How many pushed branches nothing is grading right now. Read-only."""
    return len(pushed_branches_without_a_pull_request(session))


EVERY_PUSHED_BRANCH_REACHES_A_PULL_REQUEST = Invariant(
    name="every_pushed_branch_reaches_a_pull_request",
    ticket="lg-carry-product-3387",
    statement=(
        "every remote branch ahead of the base branch for a live ticket is graded by a merge-queue entry"
    ),
    detect=pushed_branches_without_a_pull_request,
    repair=None,
    reentry=InvariantReentry.EXPECTED,
    expected_because=(
        "a person or an agent pushing a branch by hand is outside the control plane, so no writer "
        "guard here can stop the state being entered; the report is the mechanism"
    ),
    unrepaired_action=(
        "open a pull request from the branch named in the finding and enqueue it "
        "(loregarden_enqueue_merge), or delete the branch if its work landed another way"
    ),
    since=date(2026, 12, 16),
)
