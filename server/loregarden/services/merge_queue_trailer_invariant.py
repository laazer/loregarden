"""A merge-queue entry that landed without naming its ticket where the ledger reads.

The re-entry half of lg-carry-product-3303. Once `_staged_message` emits a bare
``Ticket:`` line for every ticket an entry names, an entry that merged without
one is the bad state coming back — and the done ledger reads exactly that
absence: lg-carry-product-3293's work landed as 9bff8d88ee8e, whose message
matches ``^Ticket:`` zero times, and its row still says "done, no landing
recorded".

**Keyed on the record every landing makes**, not on a card or an artifact
title: the entry's own `merge_commit`, and the commit the base holds under it.
Both halves matter. A `merge_commit` the base does not hold has delivered
nothing, and a sha the repository has never seen is evidence of nothing rather
than evidence of a missing trailer.

**The subject prefix does not count here.** ``lg-x-1: the work`` reads as a name
to a person and settles nothing, so the question this asks is the reader's
question — can `delivered_by_trailer` read this commit — and that reader reads
only the bare line.

**Report-only, `DEFECT`.** There is no repair: the base's history is immutable,
and a reconciler that claimed to fix one would be lying once a pass. The
re-entry policy is `DEFECT` because `_staged_message` is the single writer of
the staged message and a test pins it; `since` dates the guard, which is what
keeps the 221 commits on main that no reader can settle out of the re-entry
bucket instead of reporting them forever.

`invariant_registry` lists it in `INVARIANTS`; `reconciliation.PERIODIC_STEPS`
schedules it.
"""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

from loregarden.models.domain import (
    InvariantReentry,
    MergeQueueEntry,
    MergeQueueState,
    Ticket,
    Workspace,
    comparable_utc,
)
from loregarden.services.delivered_by_trailer import TICKET_TRAILER
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: git's exit code for "the answer is no" from `merge-base --is-ancestor`.
#: Anything else is git failing to answer, which is logged rather than read as no.
_NOT_AN_ANCESTOR = 1


def _landed_entries(session: Session, workspace_id: str) -> list[tuple[MergeQueueEntry, Ticket]]:
    """Merged entries of this workspace that named a ticket and carry a merge commit."""
    rows = session.exec(
        select(MergeQueueEntry, Ticket)
        .join(Ticket, col(MergeQueueEntry.ticket_id) == col(Ticket.id))
        .where(MergeQueueEntry.workspace_id == workspace_id)
        .where(MergeQueueEntry.state == MergeQueueState.MERGED)
        .where(col(MergeQueueEntry.merge_commit) != "")
    ).all()
    return [(entry, ticket) for entry, ticket in rows if ticket.external_id]


def _base_ref(repo_root: Path, base_branch: str) -> str:
    """Whichever of the local and remote base ref this repository holds; "" for neither."""
    for ref in (base_branch, f"origin/{base_branch}"):
        found = run_git(
            ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        if found.returncode == 0:
            return ref
    return ""


def _on_the_base(repo_root: Path, sha: str, base_ref: str) -> bool:
    reached = run_git(
        ["merge-base", "--is-ancestor", sha, base_ref],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if reached.returncode not in (0, _NOT_AN_ANCESTOR):
        logger.warning(
            "merge-queue trailer: whether %s is on %s in %s could not be read (exit %s): %s",
            sha[:12],
            base_ref,
            repo_root,
            reached.returncode,
            (reached.stderr or "").strip()[:200],
        )
    return reached.returncode == 0


def _message_of(repo_root: Path, sha: str) -> str:
    read = run_git(
        ["log", "-1", "--format=%B", sha],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if read.returncode != 0:
        logger.warning(
            "merge-queue trailer: %s in %s could not be read (exit %s): %s",
            sha[:12],
            repo_root,
            read.returncode,
            (read.stderr or "").strip()[:200],
        )
        return ""
    return read.stdout


def _resolved_base_ref(repo_root: Path, entry: MergeQueueEntry, refs: dict[str, str]) -> str:
    """The entry's own base ref, resolved once per distinct base and cached in `refs`."""
    base_branch = entry.base_branch
    if base_branch not in refs:
        refs[base_branch] = _base_ref(repo_root, base_branch)
        if not refs[base_branch]:
            logger.warning(
                "merge-queue trailer: %s holds neither %s nor origin/%s",
                repo_root,
                base_branch,
                base_branch,
            )
    return refs[base_branch]


def landed_entries_missing_their_trailer(session: Session) -> list[Violation]:
    """Merged entries whose commit on the base names no `Ticket:` line for their ticket."""
    violations: list[Violation] = []
    for workspace in session.exec(select(Workspace)).all():
        repo_root = resolve_workspace_root(workspace)
        if not (repo_root / ".git").exists():
            continue  # no checkout to read; the entries are not evidence either way
        landed = _landed_entries(session, workspace.id)
        if not landed:
            continue
        # Per entry, not per workspace: entries do not all share one base. The
        # resolved ref is cached because they usually do, so the probe costs one
        # `rev-parse` per distinct base rather than one per entry.
        refs: dict[str, str] = {}
        for entry, ticket in landed:
            base_ref = _resolved_base_ref(repo_root, entry, refs)
            if not base_ref:
                continue
            if not _on_the_base(repo_root, entry.merge_commit, base_ref):
                continue
            if ticket.external_id in TICKET_TRAILER.findall(
                _message_of(repo_root, entry.merge_commit)
            ):
                continue
            violations.append(
                Violation(
                    subject_id=entry.id,
                    ticket_id=ticket.id,
                    # The entry's merge time, so an entry main already holds is
                    # backlog: an undatable violation counts as re-entry, and
                    # every commit landed before the guard would then be one.
                    entered_at=comparable_utc(entry.state_changed_at),
                    detail=(
                        f"PR #{entry.pr_number} landed {ticket.external_id} as "
                        f"{entry.merge_commit[:12]} on {base_ref}, whose message carries no "
                        f"`Ticket: {ticket.external_id}` line, so the done ledger cannot settle it"
                    ),
                )
            )
    return violations


MERGE_QUEUE_SQUASH_NAMES_ITS_TICKET = Invariant(
    name="merge_queue_squash_names_its_ticket",
    ticket="lg-carry-product-3303",
    statement=(
        "every merge-queue entry on the base names the ticket it landed on a bare `Ticket:` line"
    ),
    detect=landed_entries_missing_their_trailer,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    # The day AFTER the guard was written, not the day of. Every entry merged
    # before it violates this and nobody can rewrite those commits, so this date
    # is the only thing keeping a permanent false DEFECT bucket off the report.
    # Measured on the live database the day this was written: the detector names
    # 75 entries, of which 4 merged earlier the SAME day — dated 2026-12-18 those
    # four read as re-entry and escalate to a bug nobody can close, and dated
    # 2026-12-19 they read as the backlog they are. A date is the finest grain
    # `Invariant` has, so the error goes this way on purpose: a missed re-entry
    # is caught the next time the state is entered, a false DEFECT never clears.
    since=date(2026, 12, 19),
    prevented_by=(
        "server/tests/test_merge_queue_squash_message.py"
        "::test_every_entry_shape_names_its_tickets_in_the_shape_the_reader_matches"
    ),
    unrepaired_action=(
        "no repair: the base's history is immutable, so the commit cannot be given the trailer "
        "it lacks. Settle the ticket's row by hand with `loregarden_record_delivery`, naming the "
        "merge commit in the finding, and check that `_staged_message` still emits the line for "
        "this entry shape — a finding dated after the guard means it stopped."
    ),
)
