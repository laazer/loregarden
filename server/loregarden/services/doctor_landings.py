"""The doctor's check that every landed ticket's new files reached the base.

`integration/lg-milestone-that-491` lost lg-milestone-that-1316's landing
before the tree was published, and six files it added never reached main
though the ticket read done and delivered (lg-milestone-that-2624). It was
found by a measurement written by hand on 2026-11-14: for every landed ticket,
the files its landing added, against every path main's history ever added.
1316 was the only ticket with any missing. This is that measurement, kept.

"Ever added" rather than "present now": a file a later change deleted on
purpose was still delivered, and stays in the base's history. What the check
cannot see is a landing's edits to files that already existed; it measures
added files only, which is what caught 1316 (`landings_survive_their_branch`
is the ancestry check that sees the rest).

A landing its integration branch still holds and the base does not is waiting
to be published, not lost, and is skipped, but only while the branch still has
the files it added. History alone is not holding: `8ee19bc68` resolved a merge
by deleting 1316's files, and the branch went on carrying the landing as an
ancestor with none of its work (lg-milestone-that-2622). Its own module for the reason
`doctor_docker` is: `doctor.py` is near its size cap. Read-only, and it does
not fetch: it reads the local `origin/<base>` and `<base>` refs as they are.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from loregarden.models.domain import (
    DoctorCheck,
    DoctorFinding,
    DoctorStatus,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_merge_noco import is_ancestor, rev
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.reload_sentinel import RELOAD_SENTINEL
from sqlmodel import Session, col, select

#: Tickets named in the finding before it says "and N more".
_NAMED = 5


@dataclass(frozen=True)
class DeliveredInPart:
    """Files a person decided a ticket's delivery leaves out, and where that was decided."""

    files: frozenset[str]
    decided_in: str


#: Reviewed exemptions, by ticket. Only the named files are excused: any other
#: file the ticket added that never reached the base still fails the check, and
#: an excused one is named in every finding so it is never silently passed.
DELIVERED_IN_PART: dict[str, DeliveredInPart] = {
    # Rescued by #865; these two pinned an expand-on-hover toast that main's
    # clamp fence (lg-external-harness-954) replaced, so they were left out.
    "lg-milestone-that-1316": DeliveredInPart(
        files=frozenset(
            {
                "client/src/components/__tests__/ToastHostRecovery.test.tsx",
                "client/src/components/__tests__/ToastHostTimer.test.tsx",
            }
        ),
        decided_in="#865",
    ),
    # loregarden's dev-server reload sentinel, meaningless in loremaker: the
    # repair agent touched one and the stage-end sweep committed it (4e2b9410).
    # Removed on purpose in 1e38206c, so the landing is right to leave it out.
    "lmkr-execution-leaves-13": DeliveredInPart(
        files=frozenset({str(RELOAD_SENTINEL)}),
        decided_in="1e38206c",
    ),
    # A shim re-exporting four worktree invariants. main's #1188 had added two
    # more, so the merged registry could not import; 2c3eb05b4 pointed the
    # registry at worktree_invariants, where all six live on main, and dropped
    # the shim no other module imported. The invariants landed; the file did not.
    "lg-milestone-that-1428": DeliveredInPart(
        files=frozenset({"server/loregarden/services/worktree_row_invariants.py"}),
        decided_in="2c3eb05b4",
    ),
}


@dataclass(frozen=True)
class LostFiles:
    """A done ticket whose landing added files no base history has ever had."""

    ticket: Ticket
    missing: tuple[str, ...]


@dataclass(frozen=True)
class LandingFileAudit:
    #: The base branch, and whether it exists here to be compared against.
    base: str
    has_base: bool
    lost: tuple[LostFiles, ...]
    #: Landings git could not read (a collected commit, a root commit): not
    #: cleared, so the finding says how many went unexamined.
    unreadable: tuple[str, ...]
    examined: int
    #: Files `DELIVERED_IN_PART` excused, as (ticket, files, where decided).
    excused: tuple[tuple[str, tuple[str, ...], str], ...] = ()
    #: Files the base reached under a new name, as (ticket, "old → new" pairs).
    moved: tuple[tuple[str, tuple[str, ...]], ...] = ()


def _git_lines(repo_root: Path, args: list[str]) -> list[str]:
    """Stdout lines of a read-only git command; raises `RuntimeError` when git fails."""
    result = run_git(args, cwd=str(repo_root), check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {(result.stderr or result.stdout).strip()}")
    return [line for line in result.stdout.splitlines() if line]


def base_tips(repo_root: Path, base: str) -> list[str]:
    tips: list[str] = []
    for ref in (f"refs/remotes/origin/{base}", f"refs/heads/{base}"):
        sha = rev(repo_root, ref)
        if sha and sha not in tips:
            tips.append(sha)
    return tips


def ever_added(repo_root: Path, tips: list[str]) -> set[str]:
    """Every path any commit reachable from ``tips`` added."""
    return set(
        _git_lines(
            repo_root, ["log", "--format=", "--name-only", "--no-renames", "--diff-filter=A", *tips]
        )
    )


@lru_cache(maxsize=4096)
def renamed_since(repo_root: Path, landed_sha: str, tip: str) -> tuple[tuple[str, str], ...]:
    """Old path -> new path for files the landing added that ``tip`` holds under another name.

    `ever_added` reads history with `--no-renames`, and the rename often lives on the
    integration branch a rollup squashed, so it is in neither history: the only reader
    that can see it is a tree diff from the landing to the tip (lor-shared-groundwork-137
    added `agents/environment.py`; `488a276` promoted it to `environment.py` before the
    rollup, and main has the work under the new name).
    """
    moved: list[tuple[str, str]] = []
    for line in _git_lines(
        repo_root,
        ["diff", "--find-renames", "--diff-filter=R", "--name-status", landed_sha, tip],
    ):
        parts = line.split("\t")
        if len(parts) == 3 and parts[0].startswith("R"):
            moved.append((parts[1], parts[2]))
    return tuple(moved)


@lru_cache(maxsize=4096)
def _added_by(repo_root: Path, landed_sha: str) -> tuple[str, ...]:
    """The files a landing added: its change against its first parent.

    Cached: a commit's change never changes, and the invariant asks every pass.
    A failure raises, so it is never cached.
    """
    return tuple(
        _git_lines(
            repo_root,
            [
                "diff",
                "--name-only",
                "--no-renames",
                "--diff-filter=A",
                f"{landed_sha}^1",
                landed_sha,
            ],
        )
    )


def files_dropped_at(repo_root: Path, ticket: Ticket, tip: str) -> tuple[str, ...]:
    """Files ``ticket``'s landing added that ``tip`` no longer has.

    Files `DELIVERED_IN_PART` excuses for the ticket are left out. Raises
    `RuntimeError` when git cannot read the landing or the tip.
    """
    added = _added_by(repo_root, ticket.landed_sha)
    if not added:
        return ()
    present = set(_git_lines(repo_root, ["ls-tree", "-r", "--name-only", tip, "--", *added]))
    exemption = DELIVERED_IN_PART.get(ticket.external_id)
    excused = exemption.files if exemption is not None else frozenset()
    return tuple(path for path in added if path not in present and path not in excused)


def _awaiting_publish(repo_root: Path, ticket: Ticket, base: str, tips: dict[str, str]) -> bool:
    """Whether the ticket's own branch still holds its landing and nothing recorded delivery.

    Holding is the landing in the tip's history *and* its added files in the
    tip's tree. A landing on the base itself is delivered, never waiting.
    """
    if ticket.on_base_sha:
        return False
    branch = ticket.landed_branch
    if not branch or branch == base:
        return False
    tip = tips.setdefault(branch, rev(repo_root, f"refs/heads/{branch}"))
    if not tip or not (tip == ticket.landed_sha or is_ancestor(repo_root, ticket.landed_sha, tip)):
        return False
    return not files_dropped_at(repo_root, ticket, tip)


def _clear_renamed(
    repo_root: Path, ticket: Ticket, missing: tuple[str, ...], tip: str
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``missing`` without the paths the base holds under another name, and those moves."""
    if not missing:
        return missing, ()
    renames = dict(renamed_since(repo_root, ticket.landed_sha, tip))
    moved = tuple(f"{path} → {renames[path]}" for path in missing if path in renames)
    return tuple(path for path in missing if path not in renames), moved


def _clear_excused(
    ticket: Ticket, missing: tuple[str, ...]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``missing`` without the paths `DELIVERED_IN_PART` excuses, and those paths."""
    exemption = DELIVERED_IN_PART.get(ticket.external_id)
    if exemption is None:
        return missing, ()
    return (
        tuple(path for path in missing if path not in exemption.files),
        tuple(path for path in missing if path in exemption.files),
    )


def audit_landed_files(session: Session, workspace: Workspace, repo_root: Path) -> LandingFileAudit:
    """Done tickets in ``workspace`` whose landing added files the base never had.

    With no base ref to compare against, nothing is examined and ``has_base``
    says so: every ticket would otherwise read lost. Raises `RuntimeError`
    when the base exists and git cannot read its history.
    """
    base = base_branch(workspace)
    tips = base_tips(repo_root, base)
    if not tips:
        return LandingFileAudit(base=base, has_base=False, lost=(), unreadable=(), examined=0)
    history = ever_added(repo_root, tips)

    tickets = session.exec(
        select(Ticket)
        .where(
            col(Ticket.workspace_id) == workspace.id,
            col(Ticket.state) == TicketState.DONE,
            col(Ticket.landed_sha) != "",
        )
        .order_by(col(Ticket.resolved_at))
    ).all()

    lost: list[LostFiles] = []
    unreadable: list[str] = []
    branch_tips: dict[str, str] = {}
    excused: list[tuple[str, tuple[str, ...], str]] = []
    moved: list[tuple[str, tuple[str, ...]]] = []
    examined = 0
    for ticket in tickets:
        try:
            if _awaiting_publish(repo_root, ticket, base, branch_tips):
                continue
            added = _added_by(repo_root, ticket.landed_sha)
        except RuntimeError:  # counted in `unreadable` and named in the finding
            unreadable.append(ticket.external_id)
            continue
        examined += 1
        missing = tuple(path for path in added if path not in history)
        try:
            missing, renamed = _clear_renamed(repo_root, ticket, missing, tips[0])
        except RuntimeError:  # counted in `unreadable` and named in the finding
            unreadable.append(ticket.external_id)
            continue
        if renamed:
            moved.append((ticket.external_id, renamed))
        missing, left_out = _clear_excused(ticket, missing)
        exemption = DELIVERED_IN_PART.get(ticket.external_id)
        if left_out and exemption is not None:
            excused.append((ticket.external_id, left_out, exemption.decided_in))
        if missing:
            lost.append(LostFiles(ticket=ticket, missing=missing))
    return LandingFileAudit(
        base=base,
        has_base=True,
        lost=tuple(lost),
        unreadable=tuple(unreadable),
        examined=examined,
        excused=tuple(excused),
        moved=tuple(moved),
    )


def _excused_note(audit: LandingFileAudit) -> str:
    """The exemptions that applied, named, so a pass never hides what it excused."""
    if not audit.excused:
        return ""
    named = "; ".join(
        f"{ticket} ({len(files)} file(s) left out by decision in {where}: {', '.join(files)})"
        for ticket, files, where in audit.excused
    )
    return f" Excused by DELIVERED_IN_PART: {named}."


def _moved_note(audit: LandingFileAudit) -> str:
    """The renames that cleared a path, named, so a pass never hides a move."""
    if not audit.moved:
        return ""
    named = "; ".join(f"{ticket} ({', '.join(files)})" for ticket, files in audit.moved)
    return f" Reached {audit.base} under a new name: {named}."


def check_landed_files_reach_base(
    session: Session, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    audit = audit_landed_files(session, workspace, repo_root)
    base = audit.base
    if not audit.has_base:
        return DoctorFinding(
            check=DoctorCheck.LANDED_FILES_REACH_BASE,
            status=DoctorStatus.WARN,
            finding=f"Neither origin/{base} nor {base} exists here, so no landing was examined.",
            remediation=(
                f"Set the workspace's base branch to the one its tickets land on, or create {base}."
            ),
        )
    skipped = (
        f" {len(audit.unreadable)} landing(s) git could not read went unexamined: "
        f"{', '.join(audit.unreadable[:_NAMED])}."
        if audit.unreadable
        else ""
    )
    skipped += _excused_note(audit)
    skipped += _moved_note(audit)
    if not audit.lost:
        status = DoctorStatus.WARN if audit.unreadable else DoctorStatus.PASS
        return DoctorFinding(
            check=DoctorCheck.LANDED_FILES_REACH_BASE,
            status=status,
            finding=(
                f"Every file the {audit.examined} delivered landing(s) added is in {base}'s "
                f"history.{skipped}"
            ),
            remediation=(
                "Check those commits still exist (git cat-file -e <landed_sha>)."
                if audit.unreadable
                else ""
            ),
        )
    named = "; ".join(
        f"{item.ticket.external_id} ({len(item.missing)}: {', '.join(item.missing[:3])}"
        f"{', …' if len(item.missing) > 3 else ''})"
        for item in audit.lost[:_NAMED]
    )
    more = f"; and {len(audit.lost) - _NAMED} more" if len(audit.lost) > _NAMED else ""
    return DoctorFinding(
        check=DoctorCheck.LANDED_FILES_REACH_BASE,
        status=DoctorStatus.FAIL,
        finding=(
            f"{len(audit.lost)} done ticket(s) added files that never reached {base}: "
            f"{named}{more}.{skipped}"
        ),
        remediation=(
            "Their landing was dropped before it was published. Restore the work from the "
            f"landing (git diff <landed_sha>^1 <landed_sha>) onto {base}, or reopen the ticket "
            "if the work is not wanted."
        ),
    )
