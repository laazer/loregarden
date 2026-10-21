"""The gate's edges: the fallthrough, a stale reason, and the detector itself.

lg-external-harness-1026, AC11/AC12/AC15. The suites beside this one pin every
premise the spec enumerates, and `test_worktree_gate_premises.py` pins what each
refusal records. These are the cases that survive all of them.

1. **The fallthrough is the destructive step.** AC11 says the refusal is never a
   branch per member, and pins it by parametrizing over `list(KeepReason)` — so
   every member the *test* knows about is covered and the next member somebody
   adds is covered by nobody. A reason the decision site has never heard of is
   the only input that tells `if refusal is not None: keep` apart from a chain
   of `elif`s whose `else` deletes.
2. **A reason from an earlier pass is worse than none.** `unresolved_reason`
   exists to be read later, so a row still describing Monday's condition sends
   an operator after the wrong thing — "land the branch" for a tree whose actual
   problem is that nobody could stat it.
3. **The sweep test is order-dependent.** "One unreadable tree does not end the
   sweep" asserts the rest of the pass still ran with the bad row inserted
   first, which is the one arrangement an aborting loop fails. The position is
   incidental to the fixture and decisive for the assertion, so both are run —
   and the seam's own raise (`DirectoryReleaseFailed`) gets the same treatment,
   because a catch placed around the loop rather than inside it passes every
   single-row test.
4. **The chokepoint detector cannot see an alias.** The existing static test
   matches call *names* in the AST, so `import release_directory as _rd`
   followed by `_rd(...)` is invisible to it — and a static test that cannot
   fail reads as proof. So the detector here follows import aliases, and it has
   its own test that it fires (this repo has shipped a mutation control that
   silently did not).
"""

from __future__ import annotations

import ast
import enum
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import (
    TicketState,
    Workspace,
    Worktree,
    WorktreeState,
)
from loregarden.services import worktree_lifecycle, worktree_service
from loregarden.services.directory_release import DirectoryReleaseFailed
from loregarden.services.ticket_worktree import resolve_execution_root
from loregarden.services.worktree_lifecycle import (
    KeepReason,
    reconcile_worktrees,
    retire_worktree,
)
from loregarden.services.worktree_service import CleanupRefusal, WorktreeService
from sqlmodel import Session, select
from tests.worktree_helpers import git, grant_receipt, make_repo, make_run
from tests.worktree_helpers import make_ticket_on_id_branch as _ticket

SERVER = Path(__file__).resolve().parents[1] / "loregarden"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="proj", name="proj", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _tree_for(session, workspace, ticket) -> Path:
    return resolve_execution_root(
        session,
        make_run(session, workspace, ticket, f"run-{ticket.external_id}"),
        ticket,
        workspace,
    )


def _row(session, ticket) -> Worktree:
    return session.exec(select(Worktree).where(Worktree.ticket_id == ticket.id)).one()


def _service(session, workspace):
    return worktree_lifecycle._service_for(session, workspace.id)


def _landed(session, workspace, external_id="LG-1"):
    """A finished ticket whose tree has a real receipt and clears every premise:
    the input for which the gate's next step is the destructive one."""
    ticket = _ticket(session, workspace, external_id)
    path = _tree_for(session, workspace, ticket)
    # A file per ticket (lg-external-harness-1026 implement, AC18): the receipt
    # each tree earns lands its work in `main`, so a second tree committing the
    # same path with the same contents is "nothing to commit" and the FIXTURE
    # fails rather than the assertion.
    (path / f"{external_id.lower()}.txt").write_text(f"real work in {external_id}\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "work")
    grant_receipt(session, ticket, Path(workspace.repo_path))
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()
    return ticket, path


# ---------------------------------------------------------------------------
# AC11 — the fallthrough is the destructive step
# ---------------------------------------------------------------------------


def test_a_reason_the_decision_site_has_never_seen_still_keeps_the_tree(session, workspace):
    """The shape of the code, asserted through its behaviour.

    Two spellings satisfy every parametrized-over-`list(KeepReason)` test:

        if refusal is not None: keep          # the fallthrough is the keep
        if refusal is NO_RECEIPT: keep
        elif refusal is UNREADABLE: keep
        ...
        else: remove                          # the fallthrough is the delete

    The second is one forgotten `elif` away from deleting a tree somebody meant
    to keep, and no test written against today's members can tell them apart.
    An unknown member can: under the first spelling it is kept, under the second
    it falls through and the checkout is gone.

    A raise is an acceptable answer here (it keeps the tree, and `retire_worktree`
    is reached from a sweep that AC11 requires to survive one). Deleting is not.
    """
    ticket, path = _landed(session, workspace)
    unknown = enum.Enum("LaterKeepReason", {"SOMETHING_NOBODY_HAS_WRITTEN_YET": "a later premise"})

    with mock.patch.object(
        worktree_lifecycle,
        "_keep_reason",
        return_value=unknown.SOMETHING_NOBODY_HAS_WRITTEN_YET,
    ):
        try:
            outcome = retire_worktree(session, _service(session, workspace), _row(session, ticket))
        except Exception:
            outcome = None

    assert path.is_dir(), "an unrecognised premise fell through to the removal"
    if outcome is not None:
        assert outcome.refusal is not None
        assert outcome.deleted_nothing is True


# ---------------------------------------------------------------------------
# AC11/AC14 — the evidence columns describe this pass, not an earlier one
# ---------------------------------------------------------------------------


def test_a_second_refusal_replaces_the_first_reason_rather_than_keeping_it(session, workspace):
    """Two passes, two different reasons, one column. The column has to mean
    "why this tree is still here", and a reason from an earlier condition sends
    an operator after the wrong thing — the `land the branch` advice for a tree
    whose actual problem is that nobody can stat it."""
    ticket, path = _landed(session, workspace)

    with mock.patch.object(
        worktree_lifecycle, "directory_state", side_effect=PermissionError(13, "Permission denied")
    ):
        retire_worktree(session, _service(session, workspace), _row(session, ticket))
    first = _row(session, ticket).unresolved_reason

    ticket.landed_sha = ""
    ticket.landed_branch = ""
    session.add(ticket)
    session.commit()
    second_outcome = retire_worktree(session, _service(session, workspace), _row(session, ticket))

    assert second_outcome.refusal is KeepReason.NO_RECEIPT
    second = _row(session, ticket).unresolved_reason
    assert second and second != first, (
        f"the row still describes the earlier condition: {second!r} after {first!r}"
    )
    assert first not in second, "the reasons accumulated instead of being replaced"
    assert path.is_dir()


# ---------------------------------------------------------------------------
# AC11 — the sweep survives the raise wherever it falls
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("position", ["first", "last"])
def test_the_sweep_visits_every_other_tree_whatever_position_the_bad_one_is_in(
    session, workspace, position: str
):
    """Order is incidental to the fixture and decisive for the assertion.

    A loop that aborts on the raise still settles everything *before* the
    unreadable row, so a one-bad-row-first fixture is the only arrangement that
    catches it — and that arrangement is an artefact of insertion order, which
    nothing in `reconcile_worktrees` promises. Both positions, so the test
    cannot be passed by luck.
    """
    names = ["LG-A", "LG-B", "LG-C"]
    trees = {}
    for name in names:
        ticket, path = _landed(session, workspace, external_id=name)
        trees[name] = (ticket, path)

    broken = "LG-A" if position == "first" else "LG-C"
    broken_path = trees[broken][1]
    real_state = worktree_lifecycle.directory_state

    def refuse_one(path, *args, **kwargs):
        if str(path) == str(broken_path):
            raise PermissionError(13, "Permission denied")
        return real_state(path, *args, **kwargs)

    with mock.patch.object(worktree_lifecycle, "directory_state", side_effect=refuse_one):
        settled = reconcile_worktrees(session)

    assert settled == 2, f"the sweep stopped early with the bad row {position}"
    assert broken_path.is_dir()
    for name in names:
        if name == broken:
            continue
        assert not trees[name][1].exists(), f"{name} was never visited"


def test_a_release_failure_mid_sweep_does_not_end_the_sweep_either(session, workspace):
    """`DirectoryReleaseFailed` is the seam's answer (AC14) and it is a raise, so
    it has the same power to end a pass as the stat does. `retire_worktree` is
    the one place that catches it — which only helps if the catch is inside the
    loop's per-row scope rather than around the loop.
    """
    first, first_path = _landed(session, workspace, external_id="LG-FAILS")
    second, second_path = _landed(session, workspace, external_id="LG-GOES")
    real_remove = WorktreeService.remove_checkout

    def fail_the_first(self, worktree):
        if worktree.worktree_path == str(first_path):
            raise DirectoryReleaseFailed(
                "rmtree failed",
                refusal=CleanupRefusal.REMOVE_RAISED,
                uncleaned_path=str(first_path),
                parked_path=f"{first_path}.parked-deadbeef",
            )
        return real_remove(self, worktree)

    with mock.patch.object(WorktreeService, "remove_checkout", fail_the_first):
        reconcile_worktrees(session)

    assert not second_path.exists(), "the second tree was never visited"
    assert _row(session, first).parked_at, "the failed row recorded no park path"
    assert _row(session, second).state == WorktreeState.CLEANUP.value


# ---------------------------------------------------------------------------
# AC15 — the detector, and a test that the detector fires
# ---------------------------------------------------------------------------


def _destructive_calls(source: str, names: set[str]) -> set[str]:
    """Which of `names` this source reaches, following import aliases.

    Name-matching the call site is not enough: `import ... as _release` renames
    the function at the import and the call site then says nothing about what it
    reaches. Attribute access (`service.remove_checkout(...)`) and plain calls
    are both counted, and so is a module alias
    (`from loregarden.services import directory_release as dr; dr.release_directory(...)`).
    """
    tree = ast.parse(source)
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for imported in node.names:
                if imported.name in names:
                    aliases[imported.asname or imported.name] = imported.name
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        if called in names:
            found.add(called)
        elif called in aliases:
            found.add(aliases[called])
    return found


def test_the_detector_sees_the_evasions_a_name_match_misses():
    """The control for the test below it.

    A static assertion that cannot fail is indistinguishable from one that
    passes, and this repo has shipped one before (a router that bound a name at
    import, so the swap under test never took effect). So the detector is
    exercised against the three spellings it has to catch and the one it must
    not flag, before it is trusted to say a module is clean.
    """
    names = {"remove_checkout", "release_directory"}

    assert _destructive_calls("release_directory(p, inside=b, park_root=r)", names) == {
        "release_directory"
    }
    assert _destructive_calls("service.remove_checkout(row)", names) == {"remove_checkout"}
    assert _destructive_calls(
        "from loregarden.services.directory_release import release_directory as _rd\n"
        "_rd(p, inside=b, park_root=r)\n",
        names,
    ) == {"release_directory"}
    assert _destructive_calls("release_elsewhere(p)\nrow.remove_branch()\n", names) == set()


@pytest.mark.parametrize("name", ["remove_checkout", "release_directory"])
def test_no_module_reaches_the_destructive_half_under_another_name(name: str):
    """AC15, with the aliases closed.

    The gate is a chokepoint only if every route to the destructive half goes
    through it, and an alias is a route. `worktree_service` and
    `directory_release` are where the two functions live; `worktree_lifecycle`
    is the gate.
    """
    allowed = {"worktree_lifecycle.py", "worktree_service.py", "directory_release.py"}
    offenders = [
        str(module.relative_to(SERVER))
        for module in SERVER.rglob("*.py")
        if module.name not in allowed
        and name in _destructive_calls(module.read_text(encoding="utf-8"), {name})
    ]

    assert offenders == [], f"{name} is reached outside the gate from: {offenders}"


# ---------------------------------------------------------------------------
# AC11 — the SECOND stat, on the removal path, where no handler was waiting
# ---------------------------------------------------------------------------


def _refuse_only(broken_path: Path):
    """A `directory_state` that raises EACCES for one path and answers for the rest.

    The real function for every other path, so the fixture cannot pass by
    disabling the stat everywhere — the other trees in the sweep still have to
    be stat'ed, released and settled for the assertions below to mean anything.
    """
    real_state = worktree_service.directory_state

    def answer(path, *args, **kwargs):
        if str(path) == str(broken_path):
            raise PermissionError(13, "Permission denied", str(broken_path))
        return real_state(path, *args, **kwargs)

    return answer


def test_a_stat_the_kernel_refuses_on_the_REMOVAL_path_is_a_refusal_not_a_raise(session, workspace):
    """AC11 converts a `directory_state` raise at the decision site. There are TWO.

    `_premise_or_uncertainty` wraps `_keep_reason`, which stats the path once to
    ask whether there is a checkout at all. Once every premise holds, the
    removal path stats it AGAIN — inside `remove_checkout`, before the release —
    and that second reading is the one with no handler around it: `_remove`
    catches `DirectoryReleaseFailed` only, so a bare `PermissionError`, `EIO` or
    `ENAMETOOLONG` from the second stat escapes `retire_worktree` entirely.

    Both stats are the same uncertainty about the same path, so both must answer
    the same way: UNREADABLE, nothing deleted, recorded on the row. A raise out
    of `retire_worktree` is not that answer — it is the seam's safety bar
    becoming the thing that ends the pass (see the sweep test below), and it is
    what `test_a_second_refusal_replaces_the_first_reason_rather_than_keeping_it`
    above cannot catch, because it patches the decision site's stat.
    """
    ticket, path = _landed(session, workspace)

    with mock.patch.object(worktree_service, "directory_state", side_effect=_refuse_only(path)):
        outcome = retire_worktree(session, _service(session, workspace), _row(session, ticket))

    assert outcome.refusal is KeepReason.UNREADABLE
    assert outcome.deleted_nothing is True
    assert path.is_dir(), "the checkout the kernel would not describe was released anyway"
    settled = _row(session, ticket)
    assert settled.state == WorktreeState.ACTIVE.value, "ownership was released on an unknown"
    assert settled.unresolved_reason, "the refusal was not recorded on the row"


@pytest.mark.parametrize("position", ["first", "last"])
def test_a_removal_path_stat_raise_mid_sweep_does_not_end_the_sweep_either(
    session, workspace, position: str
):
    """The same arrangement as the decision-site sweep test, one stat later.

    `reconcile_worktrees` guards its own `_on_disk` stat and converts the
    decision site's, and its docstring claims "every refusal is handled INSIDE
    the loop, per row". The removal path's stat is the one that is not: it
    escapes `_settle_one`, escapes the loop, and ends the pass with every
    remaining ACTIVE row unvisited — silently, because an aborted pass and a
    clean pass both finish with no error. Both positions, because a loop that
    aborts on the raise still settles everything inserted before the bad row.
    """
    names = ["LG-A", "LG-B", "LG-C"]
    trees = {name: _landed(session, workspace, external_id=name) for name in names}
    broken = "LG-A" if position == "first" else "LG-C"
    broken_path = trees[broken][1]

    with mock.patch.object(
        worktree_service, "directory_state", side_effect=_refuse_only(broken_path)
    ):
        settled = reconcile_worktrees(session)

    assert settled == 2, f"the sweep stopped early with the bad row {position}"
    assert broken_path.is_dir()
    assert _row(session, trees[broken][0]).unresolved_reason, "the kept row recorded no reason"
    for name in names:
        if name == broken:
            continue
        assert not trees[name][1].exists(), f"{name} was never visited"
