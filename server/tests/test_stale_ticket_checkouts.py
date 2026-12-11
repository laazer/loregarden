"""A ticket checkout left behind by a move of its own branch (lg-milestone-that-3250).

Criterion 10: the residual window's invariant. The guard refuses before the ref
moves, but a ref move and a checkout update cannot be one atomic step — a
worktree cut between the precheck and the move, or a filesystem that said no
after it, leaves exactly 1335's state with a ledger row saying the branch moved.
That is what this detects, and `git_checkouts.align` is what repairs it: it
refuses rather than overwriting, unlike the `git reset --hard` 1335 was repaired
with by hand.

The state, measured on 1335 before that repair: `git diff --cached <parent>` 0
paths, `git diff` 0 paths, `git diff --cached HEAD` 930 paths. So: the index
equals a strict ANCESTOR of the branch tip, nothing is unstaged, and HEAD is
symbolic to the branch. The scenario below is built by moving the branch with
`commit_on`, which writes onto a branch without touching the checkout holding
it — the same thing `update-ref` did.

What it must NOT match is work staged FORWARD of HEAD, which three live rows
held on 2026-12-11 (`chat-chat-reference-library-not-proce-52dcd086`,
`lg-scope-control-2851`, `blob-nightly-canary-286`). That is
`landing_uncommitted`'s business and a different fix; a detector that cannot
tell them apart repairs real work away.

The invariant is found by its ticket rather than by the name of its constant, so
these tests say nothing about spelling and everything about behaviour.
"""

from __future__ import annotations

import ast
import importlib
from datetime import date
from pathlib import Path

import pytest
from loregarden.models.domain import (
    AgentRun,
    InvariantReentry,
    RunStatus,
    Ticket,
    TicketState,
    Workspace,
    Worktree,
    WorktreeState,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services import worktree_invariants
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.invariants import run_invariant
from sqlmodel import Session
from tests.repo_paths import REPO_ROOT
from tests.worktree_helpers import commit_on, git, make_repo

TICKET = "lg-milestone-that-3250"
DETECTOR_MODULE = "loregarden.services.stale_ticket_checkouts"
BRANCH = "loregarden/lg-1"

INVARIANT = next((inv for inv in INVARIANTS if inv.ticket == TICKET), None)


@pytest.fixture(autouse=True)
def _registered():
    """Fails rather than skips: a skipped criterion reads exactly like a met one."""
    assert INVARIANT is not None, (
        f"criterion 10: no invariant in INVARIANTS names {TICKET}. Register the detector in "
        "services/stale_ticket_checkouts.py, the Invariant in services/worktree_invariants.py, "
        "and list it in services/invariant_registry.py"
    )


@pytest.fixture(name="session")
def session_fixture(client, isolated_db):
    """Seeded (via `client`): a reported re-entry files a bug, which needs a template."""
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path) -> Path:
    repo = make_repo(tmp_path)
    git(repo, "branch", BRANCH, "main")
    return repo


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="stale", name="stale", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _sha(where: Path, ref: str) -> str:
    return git(where, "rev-parse", ref).stdout.strip()


def _row(session, workspace, *, path: Path, branch: str = BRANCH, **fields) -> Worktree:
    ticket = Ticket(
        external_id="lg-stale-1",
        workspace_id=workspace.id,
        title="Holds a stale checkout",
        branch=branch,
        state=TicketState.IN_PROGRESS,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    run = AgentRun(
        run_code="r-stale",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        status=RunStatus.SUCCEEDED,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    fields.setdefault("state", WorktreeState.ACTIVE)
    row = Worktree(
        workspace_id=workspace.id,
        agent_run_id=run.id,
        ticket_id=ticket.id,
        worktree_path=str(path),
        branch=branch,
        **fields,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _stale_checkout(repo: Path, tmp_path: Path, *, behind: int = 1) -> Path:
    """A checkout of `BRANCH` whose index sits `behind` commits before its tip.

    `commit_on` writes onto a branch it does not have checked out without
    touching the checkout that does — which is what `update-ref` did to 1335.
    """
    tree = tmp_path / "ticket-tree"
    git(repo, "worktree", "add", "-q", "--force", str(tree), BRANCH)
    for step in range(behind):
        commit_on(repo, BRANCH, f"moved_{step}.txt", f"the move, step {step}\n")
    return tree


def _detected(session) -> list[str]:
    return [violation.subject_id for violation in INVARIANT.detect(session)]


def _bound() -> tuple[str, int]:
    """The named ancestor-walk bound and its value, read off the detector's module.

    A3: "a strict ancestor" needs a bound to be computable, and the criterion
    asks for a named constant carrying its reason rather than an unbounded walk.
    Found by shape, not by name, so these tests do not pin the spelling.
    """
    module = importlib.import_module(DETECTOR_MODULE)
    found = {
        name: value
        for name, value in vars(module).items()
        if name.isupper() and isinstance(value, int) and not isinstance(value, bool)
    }
    assert len(found) == 1, f"expected exactly one named bound in {module.__name__}, got {found}"
    return next(iter(found.items()))


# --- the state ----------------------------------------------------------------------------


def test_a_checkout_left_behind_by_a_move_of_its_branch_is_detected_and_repaired(
    session, workspace, repo, tmp_path
):
    """1335's state end to end: found, named, aligned, and gone on the next pass.

    The repair is `git_checkouts.align(checkout, ancestor, tip)` — the same
    two-tree `read-tree` the guard uses, which refuses rather than overwriting.
    """
    tree = _stale_checkout(repo, tmp_path, behind=1)
    row = _row(session, workspace, path=tree)
    tip = _sha(repo, BRANCH)

    violations = INVARIANT.detect(session)

    assert [v.subject_id for v in violations] == [row.id]
    assert str(tree) in violations[0].detail, "the operator goes and looks at the path"
    assert violations[0].ticket_id == row.ticket_id

    assert INVARIANT.repair is not None, "this state is the code's to undo, not a person's"
    assert INVARIANT.repair(session, violations) == 1

    assert git(tree, "diff", "--cached", "--name-only", tip).stdout.strip() == "", (
        "the index is still behind the tip"
    )
    assert git(tree, "status", "--porcelain").stdout.strip() == ""
    assert (tree / "moved_0.txt").read_text() == "the move, step 0\n"
    assert _detected(session) == [], "one pass leaves nothing for the next"


def test_work_staged_forward_of_head_is_not_this_invariants_business(
    session, workspace, repo, tmp_path
):
    """The three live rows on 2026-12-11, and `landing_uncommitted`'s to refuse.

    Their index holds work that is in no ancestor of the tip. A detector that
    reads "index differs from HEAD" alone matches them, and its repair is a
    two-tree `read-tree` that would throw that work away — or refuse forever,
    reporting a violation on every pass.
    """
    tree = tmp_path / "ticket-tree"
    git(repo, "worktree", "add", "-q", "--force", str(tree), BRANCH)
    (tree / "staged_forward.py").write_text("VALUE = 2\n")
    git(tree, "add", "staged_forward.py")
    _row(session, workspace, path=tree)

    assert _detected(session) == []


def test_a_checkout_with_unstaged_work_of_its_own_is_not_detected(
    session, workspace, repo, tmp_path
):
    """ "Nothing unstaged" is part of the state: with an edit of its own, the
    alignment would be refused anyway, and reporting it every pass is noise a
    person cannot clear."""
    tree = _stale_checkout(repo, tmp_path, behind=1)
    (tree / "seed.txt").write_text("the checkout's own edit\n")
    _row(session, workspace, path=tree)

    assert _detected(session) == []


def test_a_checkout_further_behind_than_the_bound_is_not_detected(
    session, workspace, repo, tmp_path
):
    """A3: the walk is bounded, and the boundary is asserted from both sides.

    A stale checkout is one move behind; something far behind is a checkout
    nobody has touched for a long time, which is a different question.
    """
    _name, bound = _bound()
    tree = _stale_checkout(repo, tmp_path, behind=bound + 1)
    _row(session, workspace, path=tree)

    assert _detected(session) == [], f"the walk ran past its bound of {bound}"


def test_a_checkout_exactly_at_the_bound_is_detected(session, workspace, repo, tmp_path):
    """The other side of the same boundary: an off-by-one here silently
    narrows the invariant to the one case the test above does not cover.

    The bound is read as the greatest number of commits a checkout may be
    behind its branch and still be brought along — `bound` behind is in,
    `bound + 1` is out. The criterion does not settle which end the number
    names, so this pair of tests is where it is settled.
    """
    _name, bound = _bound()
    tree = _stale_checkout(repo, tmp_path, behind=bound)
    row = _row(session, workspace, path=tree)

    assert _detected(session) == [row.id]


def test_a_detached_checkout_is_not_detected(session, workspace, repo, tmp_path):
    """HEAD symbolic to a branch is part of the state: a detached checkout has
    no branch tip to be behind, and `merge_turn`'s own scratch worktree is
    detached on purpose."""
    tree = _stale_checkout(repo, tmp_path, behind=1)
    git(tree, "checkout", "-q", "--detach")
    _row(session, workspace, path=tree)

    assert _detected(session) == []


def test_a_cleaned_row_is_not_detected(session, workspace, repo, tmp_path):
    """A settled row's directory is nobody's to write to, whatever is in it."""
    tree = _stale_checkout(repo, tmp_path, behind=1)
    _row(
        session,
        workspace,
        path=tree,
        state=WorktreeState.CLEANUP,
        cleaned_at=utcnow(),
    )

    assert _detected(session) == []


def test_a_row_whose_directory_is_gone_is_not_detected(session, workspace, repo, tmp_path):
    """`active_worktree_rows_have_their_checkout`'s state, not this one. Two
    invariants reporting one row twice is two bug tickets for one fact."""
    tree = _stale_checkout(repo, tmp_path, behind=1)
    _row(session, workspace, path=tree)
    for child in sorted(tree.rglob("*"), reverse=True):
        child.unlink() if child.is_file() or child.is_symlink() else child.rmdir()
    tree.rmdir()

    assert _detected(session) == []


def test_the_repair_rechecks_the_subject_itself(session, workspace, repo, tmp_path):
    """The world may move between detect and repair, and the repair writes files.

    A repair that trusts the list it was handed runs a `read-tree` over an edit
    that arrived a moment ago. `git_checkouts.align` refuses rather than
    overwriting, which is the whole reason the repair is the helper and not the
    `git reset --hard` 1335 was fixed with.
    """
    tree = _stale_checkout(repo, tmp_path, behind=1)
    _row(session, workspace, path=tree)
    violations = INVARIANT.detect(session)
    assert violations, "fixture: nothing to repair"
    (tree / "seed.txt").write_text("arrived between detect and repair\n")

    repaired = INVARIANT.repair(session, violations)

    assert repaired == 0, "it wrote over a checkout it had not re-read"
    assert (tree / "seed.txt").read_text() == "arrived between detect and repair\n"


def test_a_pass_reports_the_violation_and_repairs_it(session, workspace, repo, tmp_path):
    """Through `run_invariant`, which is what the reconcile pass calls.

    Backlog is repaired without a finding; what this asserts is that the whole
    pass runs at all for this invariant and converges.
    """
    tree = _stale_checkout(repo, tmp_path, behind=1)
    _row(session, workspace, path=tree)

    run_invariant(session, INVARIANT)

    assert git(tree, "status", "--porcelain").stdout.strip() == ""
    assert _detected(session) == []


# --- the registration ---------------------------------------------------------------------


def test_the_invariant_is_registered_where_criterion_10_says():
    """Detector in its own module, the constant in `worktree_invariants`, listed
    in `invariant_registry`. The registry's own contract (scheduled once, named
    by external id, prevention test resolves) is `test_invariants.py`'s."""
    detector = importlib.import_module(DETECTOR_MODULE)
    assert any(value is INVARIANT for value in vars(worktree_invariants).values()), (
        "the Invariant constant does not live in services/worktree_invariants.py"
    )
    source = Path(worktree_invariants.__file__).read_text()
    assert DETECTOR_MODULE in source, (
        f"the row-level detector belongs in {DETECTOR_MODULE}, as every other family's does; "
        "worktree_invariants holds the Invariant and the Violation wrapper"
    )
    assert any(
        callable(value) and getattr(value, "__module__", "") == DETECTOR_MODULE
        for value in vars(detector).values()
    ), f"{DETECTOR_MODULE} defines no detector of its own"
    assert INVARIANT.reentry is InvariantReentry.DEFECT


def test_the_prevention_pointer_names_the_test_that_proves_the_guard():
    """`prevented_by` must be criterion 2's test: the move that brings a clean
    checkout along. A pointer at this file would name the re-entry detector as
    its own prevention, which proves nothing about the writers."""
    pointer = INVARIANT.prevented_by
    path, _, name = pointer.partition("::")
    assert path and name, pointer
    source = (REPO_ROOT / path).read_text()
    assert f"def {name}(" in source, f"{pointer} names nothing in its own tree"
    assert "stale_ticket_checkouts" not in path, "the detector cannot be its own prevention test"


def test_the_since_date_is_past_the_round_that_writes_it():
    """R2, which went stale three times on lg-milestone-that-2831 (12-07, 12-08, 12-09).

    `run_invariant` reports re-entries BEFORE it repairs, so every pre-existing
    row at or after `since` becomes a bug ticket falsely naming this fix's own
    `prevented_by` test. The unfixed writers keep running for the whole time
    the fix is in review, so a date measured when the code was written is
    already inside the backlog when it lands. The asymmetry decides it: inside
    the window a genuine re-entry is still detected and still repaired, only
    reported as backlog; a day short files false bug tickets.
    """
    assert INVARIANT.since > date(2026, 12, 11), (
        "the state was measured on 2026-12-11, so a `since` at or before it is inside "
        "the backlog on the day it lands; pin it past any plausible review round"
    )


def test_the_ancestor_bound_carries_its_reason():
    """A3: a bare number in a detector is a rule nobody can review.

    Asserted as a `#:` comment or a docstring immediately above the constant,
    which is how the rest of this tree writes one.
    """
    name, _value = _bound()
    module = Path(importlib.import_module(DETECTOR_MODULE).__file__)
    lines = module.read_text().splitlines()
    at = next(
        i
        for i, line in enumerate(lines)
        if line.startswith(f"{name} ") or line.startswith(f"{name}:")
    )
    above = [line.strip() for line in lines[max(0, at - 6) : at]]
    assert any(line.startswith("#:") or line.startswith("#") for line in above if line), (
        f"{name} is a bare number: say why a stale checkout is this far behind and no further"
    )
    assert ast.parse(module.read_text()), "the module parses"
