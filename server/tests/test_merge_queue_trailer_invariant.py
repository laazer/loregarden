"""A landed entry whose commit on the base names its ticket (lg-carry-product-3303).

The re-entry half of the fix for the bad state, per AC7. Once the queue's
squash message carries a bare ``Ticket:`` line for every ticket an entry names,
an entry that merged *without* one is the state coming back — and nobody can
repair it, because the base's history is immutable. So the invariant is
registered report-only, with a `DEFECT` re-entry policy and an
`unrepaired_action` that says there is no repair.

The detector is keyed on the record every landing makes — the entry's own
`merge_commit` and the commit the base holds under it — not on an artifact
title or a card, and it dates each violation by when the entry merged, which is
what keeps the 221 commits on main that no reader can settle out of the
re-entry bucket.

The invariant is looked up out of `INVARIANTS` by name rather than imported
from a module, because which module it is defined in is the implementer's call
(`invariant_registry`'s own docstring puts it beside its detector), while the
name is the contract `pr_fix_coverage_check` and the finding's stage key read.
"""

from __future__ import annotations

import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from loregarden.models.domain import (
    InvariantReentry,
    MergeQueueEntry,
    MergeQueueState,
    Ticket,
    WorkItemType,
    Workspace,
)
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.invariants import Invariant, reentries
from sqlmodel import Session

#: The registered name AC7's invariant answers to.
NAME = "merge_queue_squash_names_its_ticket"


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert result.returncode == 0, f"git {' '.join(args)} in {cwd}: {result.stderr.strip()}"
    return result.stdout.strip()


@pytest.fixture(name="invariant")
def invariant_fixture() -> Invariant:
    for registered in INVARIANTS:
        if registered.name == NAME:
            return registered
    raise AssertionError(
        f"no invariant named {NAME!r} is registered in invariant_registry.INVARIANTS; "
        f"AC7 asks for one that detects a landed entry whose commit names no ticket"
    )


@pytest.fixture(name="repo")
def repo_fixture(tmp_path) -> Path:
    repo = tmp_path / "repo"
    git(tmp_path, "init", "-q", "-b", "main", str(repo))
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "commit.gpgsign", "false")
    (repo / "seed.txt").write_text("seed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "seed")
    return repo


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo) -> Workspace:
    ws = Workspace(slug="mq", name="mq", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _on_main(repo: Path, message: str, name: str) -> str:
    """One commit on the base, with `message` exactly as written."""
    (repo / name).write_text(f"{name}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def _landed(
    session,
    workspace,
    *,
    external_id: str | None,
    merge_commit: str,
    merged_at: datetime | None = None,
    pr: int = 7,
) -> MergeQueueEntry:
    """A merged entry, the way the queue leaves one once GitHub has merged it."""
    ticket = None
    if external_id is not None:
        ticket = Ticket(
            external_id=external_id,
            workspace_id=workspace.id,
            title=f"t {external_id}",
            work_item_type=WorkItemType.FEATURE,
        )
        session.add(ticket)
        session.commit()
        session.refresh(ticket)
    entry = MergeQueueEntry(
        workspace_id=workspace.id,
        ticket_id=ticket.id if ticket is not None else None,
        pr_number=pr,
        head_sha="0" * 40,
        base_branch="main",
        position=pr,
        state=MergeQueueState.MERGED,
        merge_commit=merge_commit,
    )
    if merged_at is not None:
        entry.state_changed_at = merged_at.replace(tzinfo=None)
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return entry


def _after(invariant: Invariant) -> datetime:
    return datetime(
        invariant.since.year, invariant.since.month, invariant.since.day, tzinfo=timezone.utc
    ) + timedelta(days=1)


def _before(invariant: Invariant) -> datetime:
    return datetime(
        invariant.since.year, invariant.since.month, invariant.since.day, tzinfo=timezone.utc
    ) - timedelta(days=1)


def test_the_invariant_is_registered_as_this_ticket_declares_it(invariant):
    """AC7's four decided fields, pinned so they cannot drift.

    Report-only with a reason, because the base's history cannot be rewritten:
    a repair that pretended otherwise would be a lie the reconciler tells every
    pass.
    """
    assert invariant.ticket == "lg-carry-product-3303"
    assert invariant.reentry is InvariantReentry.DEFECT
    assert invariant.report_only, "there is no repair: the base's history is immutable"
    assert "immutable" in invariant.unrepaired_action.lower(), invariant.unrepaired_action
    assert invariant.prevented_by.startswith("server/tests/"), invariant.prevented_by
    assert isinstance(invariant.since, date)


def test_a_landed_entry_whose_commit_names_no_ticket_is_detected(
    session, workspace, repo, invariant
):
    """The state itself: 9bff8d88ee8e, whose message matches `^Ticket:` zero times
    while the entry behind it named lg-carry-product-3293."""
    merge_commit = _on_main(repo, "squash #1358\n\nSome prose about the change.\n", "a.txt")
    _landed(
        session,
        workspace,
        external_id="lg-carry-product-3293",
        merge_commit=merge_commit,
        merged_at=_after(invariant),
    )

    violations = list(invariant.detect(session))

    assert len(violations) == 1, violations
    assert "lg-carry-product-3293" in violations[0].detail
    assert merge_commit[:12] in violations[0].detail, (
        "the detail must name the commit nobody can fix"
    )


def test_a_landed_entry_whose_commit_carries_the_trailer_is_not_a_violation(
    session, workspace, repo, invariant
):
    """The fixed state. A subject prefix is NOT enough here: the detector's
    question is whether `delivered_by_trailer` can read the commit, and that
    reader reads only the bare line."""
    merge_commit = _on_main(
        repo, "lg-carry-product-3293: the work\n\nTicket: lg-carry-product-3293\n", "a.txt"
    )
    _landed(
        session,
        workspace,
        external_id="lg-carry-product-3293",
        merge_commit=merge_commit,
        merged_at=_after(invariant),
    )

    assert list(invariant.detect(session)) == []


def test_a_subject_prefix_on_the_landed_commit_is_still_a_violation(
    session, workspace, repo, invariant
):
    """The trap that would make the detector agree with a person and disagree
    with the sweep. `lg-x-1: ...` reads as a name and settles nothing, so a
    detector that accepted it would report zero while the done ledger still
    read 'no landing recorded'."""
    merge_commit = _on_main(repo, "lg-carry-product-3293: the work\n", "a.txt")
    _landed(
        session,
        workspace,
        external_id="lg-carry-product-3293",
        merge_commit=merge_commit,
        merged_at=_after(invariant),
    )

    assert len(list(invariant.detect(session))) == 1


def test_a_commit_the_base_does_not_hold_is_not_a_violation(session, workspace, repo, invariant):
    """AC7 says 'whose merge_commit the base holds'. A commit off the base has
    not delivered anything, and a 40-hex sha the repository has never seen is
    not evidence of a missing trailer — it is evidence of nothing."""
    git(repo, "checkout", "-q", "-b", "side")
    off_base = _on_main(repo, "squash #1358\n", "a.txt")
    git(repo, "checkout", "-q", "main")
    _landed(
        session,
        workspace,
        external_id="lg-a-1",
        merge_commit=off_base,
        merged_at=_after(invariant),
        pr=7,
    )
    _landed(
        session,
        workspace,
        external_id="lg-a-2",
        merge_commit="f" * 40,
        merged_at=_after(invariant),
        pr=8,
    )

    assert list(invariant.detect(session)) == []


def test_an_entry_with_no_merge_commit_and_one_naming_no_ticket_are_not_violations(
    session, workspace, repo, invariant
):
    """The two empty inputs. An entry still in the queue has merged nothing, and
    an entry admitted by number that named no ticket has no name to look for —
    neither is the state, and a detector that read `""` as 'the base holds it'
    or a missing ticket as 'the trailer is absent' would report every row in
    the table."""
    _on_main(repo, "squash #1358\n", "a.txt")
    _landed(session, workspace, external_id="lg-a-1", merge_commit="", merged_at=_after(invariant))
    _landed(
        session,
        workspace,
        external_id=None,
        merge_commit=git(repo, "rev-parse", "HEAD"),
        merged_at=_after(invariant),
        pr=8,
    )

    assert list(invariant.detect(session)) == []


def test_an_entry_merged_before_the_guard_shipped_is_backlog_not_reentry(
    session, workspace, repo, invariant
):
    """AC7's exclusion, measured through `invariants.reentries` rather than by
    reading `since`.

    Every entry main already holds violates this invariant and no one can
    rewrite those commits, so a detector that left `entered_at` None would
    escalate a DEFECT forever — `invariants._entered_after` counts an undatable
    violation as re-entry on purpose. The entry's merge time is the date it
    must carry.
    """
    old = _on_main(repo, "squash #1358\n", "a.txt")
    new = _on_main(repo, "squash #1503\n", "b.txt")
    _landed(
        session, workspace, external_id="lg-old-1", merge_commit=old, merged_at=_before(invariant)
    )
    _landed(
        session,
        workspace,
        external_id="lg-new-1",
        merge_commit=new,
        merged_at=_after(invariant),
        pr=8,
    )

    violations = list(invariant.detect(session))
    reentered = reentries(invariant, violations)

    assert len(violations) == 2, "both are the state; only one falsifies the guard"
    assert [v.detail for v in reentered] != [], "the entry merged after the guard is a re-entry"
    assert len(reentered) == 1, [v.detail for v in reentered]
    assert "lg-new-1" in reentered[0].detail


def test_a_repository_the_detector_cannot_read_reports_nothing_and_does_not_raise(
    session, workspace, repo, invariant
):
    """A detector reached on a workspace whose checkout is gone must not invent
    violations for every merged entry, and must not take the reconcile pass
    down with it — `reconciliation` runs every invariant in one pass."""
    merge_commit = _on_main(repo, "squash #1358\n", "a.txt")
    _landed(
        session,
        workspace,
        external_id="lg-a-1",
        merge_commit=merge_commit,
        merged_at=_after(invariant),
    )
    workspace.repo_path = str(repo.parent / "gone")
    session.add(workspace)
    session.commit()

    assert list(invariant.detect(session)) == []
