"""A ref move brings its checkouts along, at every writer (lg-milestone-that-3250).

The merge turn merged `integration/lg-code-knowledge-273` into
`loregarden/lg-code-knowledge-1335` and moved the branch through
`integration_branch_moves.move_integration_branch`. That branch was checked out
in the ticket's own worktree; moving the ref touched neither its index nor its
files, so they stayed at the parent. Measured before the hand repair:
`git diff --cached <parent>` 0 paths, `git diff` 0 paths, `git diff --cached
HEAD` 930 paths — the merge, read backwards. The done stage then refused the
whole landing over 1030 "uncommitted" files.

Criteria 2-6 and 10-11 live here, with criterion 1's deletion half. Criterion
1's unit tests of the leaf are in `test_git_checkouts.py`; criterion 5(b)'s are
in `test_branch_takes_target.py`, beside that module's own scenarios; criterion
7's in `test_stale_ticket_checkouts.py`; criterion 8's in
`test_landing_verification_repair.py`. Criterion 9 is a read-only live-database
census — implement-stage evidence, and no test can stand in for it.

The criteria were renumbered when the spec stage consolidated them (12 -> 9, then
+2); the numbers here are the current ones.

Two notes on how these are asserted, because the alternatives pass under the defect:

- **Cleanliness is `git status --porcelain` on a bare scratch repository**
  (`make_repo`), not through `excluding_own_files`: these trees hold no
  loregarden-own files and no untracked output, so empty means empty. The one
  place `excluding_own_files` is the right oracle is a real ticket tree, and
  `test_git_checkouts.py` covers that at the leaf.
- **Staleness is read off the INDEX, never `rev-parse HEAD`.** A worktree's HEAD
  is symbolic to its branch, so the moment the ref moves `HEAD` already answers
  the new tip while the files sit at the old one. An assertion on HEAD passes
  against the bug.
"""

from __future__ import annotations

import ast
import subprocess
import tokenize
from io import StringIO
from pathlib import Path

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)

import pytest
from loregarden.models.domain import IntegrationBranchMove, Workspace
from loregarden.services import integration_branch_moves
from loregarden.services.git import git_checkouts, git_subprocess
from loregarden.services.git.git_call_index import RefWrite, index_git_calls
from loregarden.services.git.git_checkouts import CheckoutLookupError
from loregarden.services.git.git_merge_noco import is_ancestor, merge_without_checkout
from loregarden.services.integration_branch_moves import (
    BranchMoveRefused,
    move_integration_branch,
    mover,
)
from loregarden.services.integration_merge_agent import _move_branch
from loregarden.services.settled_refs import settled_tips
from sqlmodel import Session, select
from tests.test_landing_survival import KNOWN_REF_WRITERS
from tests.worktree_helpers import commit_on, git, make_repo

PACKAGE = Path(__file__).resolve().parents[1] / "loregarden"
BRANCH = "loregarden/lg-1"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path) -> Path:
    repo = make_repo(tmp_path)
    git(repo, "branch", BRANCH, "main")
    return repo


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="checkouts", name="checkouts", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="tree")
def tree_fixture(repo, tmp_path) -> Path:
    """The ticket's own worktree, holding the ticket branch at its tip.

    `--force`: the branch may already be checked out elsewhere in these
    scenarios, and more than one holder is a state the helper has to handle.
    """
    path = tmp_path / "ticket-worktree"
    git(repo, "worktree", "add", "-q", "--force", str(path), BRANCH)
    return path


def _sha(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", ref).stdout.strip()


def _clean(tree: Path) -> str:
    return git(tree, "status", "--porcelain").stdout.strip()


def _index_is_at(tree: Path, sha: str) -> bool:
    return git(tree, "diff", "--cached", "--name-only", sha).stdout.strip() == ""


def _a_merge_commit(repo: Path, tmp_path: Path, branch: str) -> tuple[str, str, Path]:
    """`branch`'s tip, a commit built off it, and the throwaway worktree holding it.

    What `merge_turn` does: `commit-tree` in a scratch worktree, then the ref
    move. A merge commit has the branch tip as a parent, so this move IS a fast
    forward — which is what 1335's was, and which means `_keep` and
    `refuse_dropping_landings` are skipped on it. The refusal's "nothing was
    written" is therefore asserted on a diverged tip instead
    (`_a_diverged_tip`), where those two really run.
    """
    expected = _sha(repo, branch)
    scratch = tmp_path / "merge-worktree"
    git(repo, "worktree", "add", "-q", "--force", "--detach", str(scratch), expected)
    (scratch / "merged.txt").write_text("what the merge brought in\n")
    git(scratch, "add", "-A")
    git(scratch, "commit", "-q", "-m", "merge integration/x into loregarden/lg-1")
    return expected, _sha(scratch, "HEAD"), scratch


def _a_diverged_tip(repo: Path) -> tuple[str, str]:
    """`BRANCH`'s tip and a tip that is NOT a descendant of it.

    The refresh-to-the-base shape: one writer both merges forward and rewinds.
    Only a move that is not a fast forward reaches `refuse_dropping_landings`
    and `_keep`, so this is the only setup in which "a refusal leaves no
    settled ref" asserts anything at all.
    """
    commit_on(repo, BRANCH, "own.txt", "the branch's own work\n")
    commit_on(repo, "main", "landed.txt", "landed elsewhere\n")
    expected, diverged = _sha(repo, BRANCH), _sha(repo, "main")
    assert not is_ancestor(repo, expected, diverged), (
        "fixture: the move is a fast forward, so _keep is skipped and the "
        "settled-ref assertion below is vacuous"
    )
    return expected, diverged


def _turns_mover(session, workspace, repo: Path):
    """The `MoveRef` the merge turn builds at `integration_merge_agent.py:274`.

    `merge_turn` itself dispatches a CLI subprocess and is not runnable in a
    test (decision A1), so what is exercised is the mover it hands down and
    `_move_branch`, the function that calls it.
    """
    return mover(
        session,
        workspace,
        writer="integration_merge_agent.merge_turn",
        why="merge integration/x into loregarden/lg-1 (turn TEST-1)",
        repo_root=repo,
    )


def _moves(session, workspace) -> list[IntegrationBranchMove]:
    return list(
        session.exec(
            select(IntegrationBranchMove).where(IntegrationBranchMove.workspace_id == workspace.id)
        ).all()
    )


# --- criterion 2: a clean checkout is brought along ---------------------------------------


def test_the_merge_turns_move_brings_the_ticket_worktree_along(
    session, workspace, repo, tree, tmp_path
):
    """1335's own shape, and the one `prevented_by` names.

    The branch the merge turn moves is the branch the ticket's worktree has
    checked out. Afterwards that worktree is at the new tip with nothing
    uncommitted — not holding the merge backwards as 930 staged deletions.
    """
    expected, merged, scratch = _a_merge_commit(repo, tmp_path, BRANCH)

    # `merge_turn` hands `_move_branch` the worktree it built the merge in, not
    # the ticket's; the tip it moves the branch to is that worktree's HEAD.
    resolution = _move_branch(
        scratch, branch=BRANCH, expected=expected, move=_turns_mover(session, workspace, repo)
    )

    assert resolution.ok, resolution.detail
    assert _sha(repo, f"refs/heads/{BRANCH}") == merged
    assert _sha(tree, "HEAD") == merged, "the checkout resolves HEAD to the new tip"
    assert _index_is_at(tree, merged), (
        "the index is still at the old tip: the ref moved and nothing followed it (1335)"
    )
    assert _clean(tree) == "", _clean(tree)
    assert (tree / "merged.txt").read_text() == "what the merge brought in\n", (
        "the move's files never arrived in the checkout"
    )


def test_a_move_with_no_checkout_holding_the_branch_is_unchanged(
    session, workspace, repo, tmp_path
):
    """The ordinary case: nothing holds the branch, nothing to align, the move stands."""
    expected, merged, _scratch = _a_merge_commit(repo, tmp_path, BRANCH)

    row = move_integration_branch(
        session, workspace, BRANCH, merged, "merge", writer="t.move", expected=expected
    )

    assert row is not None and _sha(repo, f"refs/heads/{BRANCH}") == merged


# --- criterion 3: a checkout with its own work refuses, and nothing is written -------------


@pytest.mark.parametrize("staged", [True, False], ids=["index-vs-head", "worktree-vs-index"])
def test_a_checkout_holding_a_tracked_edit_refuses_the_move(
    session, workspace, repo, tree, tmp_path, staged
):
    """And the refusal leaves NO settled ref and NO ledger row.

    The precheck sits above `refuse_dropping_landings` and `_keep`, so a move
    that never happened leaves nothing behind that says it did. Asserting only
    the unchanged tip passes against a guard placed below `_keep`, which is why
    both absences are asserted here (R6).
    """
    expected, diverged = _a_diverged_tip(repo)
    (tree / "seed.txt").write_text("the checkout's own work\n")
    if staged:
        git(tree, "add", "seed.txt")

    with pytest.raises(BranchMoveRefused) as refused:
        move_integration_branch(
            session, workspace, BRANCH, diverged, "refresh", writer="t.move", expected=expected
        )

    assert str(tree) in str(refused.value), "the operator is told which worktree is in the way"
    assert _sha(repo, f"refs/heads/{BRANCH}") == expected, "the ref moved anyway"
    assert (tree / "seed.txt").read_text() == "the checkout's own work\n"
    assert settled_tips(repo, BRANCH) == [], "a settled ref for a move that never happened"
    assert _moves(session, workspace) == [], "a ledger row for a move that never happened"


def test_an_untracked_file_in_the_checkout_does_not_refuse_the_move(
    session, workspace, repo, tree, tmp_path
):
    """A2: untracked stays ignored, on `landing_uncommitted`'s own reasoning.

    The only untracked entry in 1335's tree was a `node_modules` symlink.
    A guard that refuses on `git status --porcelain` alone stops every move in
    every tree that has generated output in it.
    """
    expected, merged, _scratch = _a_merge_commit(repo, tmp_path, BRANCH)
    (tree / "baked_texture.png").write_bytes(b"\x89PNG")

    assert move_integration_branch(
        session, workspace, BRANCH, merged, "merge", writer="t.move", expected=expected
    )
    assert _sha(repo, f"refs/heads/{BRANCH}") == merged


# --- criterion 4(a): the delete leg ----------------------------------------------------------


def test_deleting_a_branch_that_is_checked_out_is_refused(session, workspace, repo, tree):
    """`update-ref -d` does not refuse as `git branch -d` would.

    So the guard is the only thing between the owner's delete leg and a
    checkout with no branch — which is `checkouts_keep_their_branch`'s state,
    reached here by the one deleter that is in this ticket's scope. The
    checkout is CLEAN: there is no new tip to align to, so cleanliness is not
    what decides this one.
    """
    assert _clean(tree) == "", "the checkout must be clean, or this tests the dirt guard instead"

    with pytest.raises(BranchMoveRefused) as refused:
        move_integration_branch(session, workspace, BRANCH, "", "retire the branch", writer="t.del")

    assert str(tree) in str(refused.value)
    assert _sha(repo, f"refs/heads/{BRANCH}"), "the branch was deleted under its checkout"
    assert _moves(session, workspace) == []


# --- criterion 4(b): the residual window -----------------------------------------------------


def test_a_failed_alignment_after_the_move_says_the_ref_has_already_moved(
    session, workspace, repo, tree, tmp_path, monkeypatch
):
    """R1: the fix must not re-enter the bug and then describe it wrongly.

    The precheck passes, the ref moves, and the alignment fails anyway (a
    worktree that appeared in between, a filesystem that said no). The ref HAS
    moved and there is no rollback — a second compare-and-swap has its own race
    and a second ledger row, and the window is criterion 7's invariant's job.
    So the operator must be told the move HAPPENED, or they go and fix a move
    that never did.

    Forced by making the leaf's `align` fail, which requires the writer to call
    it through the module (`from loregarden.services.git import git_checkouts`)
    rather than from-importing the symbol — so a reader of the writer can see
    where alignment comes from.
    """
    expected, merged, _scratch = _a_merge_commit(repo, tmp_path, BRANCH)
    monkeypatch.setattr(
        git_checkouts, "align", lambda *_args, **_kwargs: "error: the filesystem said no"
    )

    with pytest.raises(BranchMoveRefused) as refused:
        move_integration_branch(
            session, workspace, BRANCH, merged, "merge", writer="t.move", expected=expected
        )

    message = str(refused.value)
    assert str(tree) in message, "which worktree is behind the ref"
    assert "moved" in message, "that the ref has already moved, not merely that a tree is stale"
    assert merged[:12] in message, "and where it moved to, so the operator can see for themselves"
    assert "the filesystem said no" in message, "git's own words, not a paraphrase"
    assert _sha(repo, f"refs/heads/{BRANCH}") == merged, (
        "criterion 4(b) is 'refused', not 'rolled back': the ref stays where it went"
    )
    assert [row.new_tip for row in _moves(session, workspace)] == [merged], (
        "the move happened, so the ledger says so"
    )


# --- criterion 5(a): git_merge_noco's bare arm ------------------------------------------------


def test_the_bare_update_ref_arm_brings_the_checkout_along(repo, tree, tmp_path):
    """`git_merge_noco._move` with `move=None` on a branch that is not `integration/*`.

    Reached from `land_ticket.py:572`'s pre-land refresh, `root_integration_sync`
    and `branch_takes_target.record_merged`. It is not a caller of the owner in
    either direction, so a guard only in the owner leaves this writer exactly as
    it was.
    """
    commit_on(repo, "main", "from_main.txt", "landed elsewhere\n")
    before = _sha(repo, BRANCH)

    outcome = merge_without_checkout(
        repo, target=BRANCH, source="main", subject="Refresh the ticket branch"
    )

    assert outcome.ok, outcome.detail
    assert _sha(repo, f"refs/heads/{BRANCH}") == outcome.sha != before
    assert (tree / "from_main.txt").read_text() == "landed elsewhere\n"
    assert _clean(tree) == "", _clean(tree)


def test_the_bare_update_ref_arm_is_refused_by_a_dirty_checkout(repo, tree):
    """The refusal comes back as the `str` that arm already returns, naming the worktree."""
    commit_on(repo, "main", "from_main.txt", "landed elsewhere\n")
    before = _sha(repo, BRANCH)
    (tree / "seed.txt").write_text("the checkout's own work\n")

    outcome = merge_without_checkout(
        repo, target=BRANCH, source="main", subject="Refresh the ticket branch"
    )

    assert not outcome.ok
    assert str(tree) in outcome.detail, outcome.detail
    assert _sha(repo, f"refs/heads/{BRANCH}") == before


# --- criterion 1: one owner ---------------------------------------------------------------


def test_the_job_has_one_owner_and_the_three_copies_are_gone():
    """Two owners is what is being removed; double alignment would be harmless.

    Each of the three had a leg the others did not (the `-z` parser, the
    "unknown is not nobody" rule, the one-tree refusal), and the helper keeps
    all three. `root_integration_sync._merge_in_checkout` stays: merging in
    place is a different operation from moving a ref, and only its checkout
    lookup moves.
    """
    from loregarden.services import branch_takes_target, land_ticket, root_integration_sync
    from loregarden.services.git import git_branch

    for module, gone in (
        (land_ticket, "_align_worktrees"),
        (land_ticket, "_worktrees"),
        (land_ticket, "_stale"),
        (branch_takes_target, "bring_tree_along"),
        (root_integration_sync, "_checkout_holding"),
        (root_integration_sync, "_CheckoutLookupError"),
    ):
        assert not hasattr(module, gone), (
            f"{module.__name__}.{gone} still exists: the job has two owners again"
        )
    assert hasattr(root_integration_sync, "_merge_in_checkout"), (
        "merging in place is deliberately kept; only its checkout lookup moved"
    )
    assert "bring_tree_along" not in Path(git_branch.__file__).read_text(), (
        "git_branch.py:345 still calls the copy that was removed"
    )


# --- criterion 6: the census --------------------------------------------------------------

#: The ref writes that land on a LOCAL ref. A remote one (`push --force`, `gh api
#: DELETE git/refs`) moves nothing anybody here has checked out.
LOCAL_WRITES = frozenset({RefWrite.UPDATE_REF, RefWrite.BRANCH_FORCE, RefWrite.CHECKOUT_FORCE})

#: Per-module: how a `refs/heads/*` move in it brings its checkouts along, and why.
#: Membership alone is not the answer — a disarmed census reads exactly like a
#: passing one (lg-milestone-that-1417) — so the two mechanical answers are
#: DERIVED from the module below and have to agree with what is claimed here.
#:
#: `git_checkouts`: the module calls the helper itself.
#: `mover`: its heads moves go through `move_integration_branch`, which does.
#: `deleter`: it only deletes, after releasing the checkout; the resulting state
#:   is `checkouts_keep_their_branch`'s, and the four deleters are out of scope.
#: `not-heads`: its ref writes are not under `refs/heads/`.
CHECKOUT_ANSWERS = {
    "services/integration_branch_moves.py": (
        "git_checkouts",
        "the owner: prechecks above the keep, moves, then aligns every holding checkout",
    ),
    "services/git/git_merge_noco.py": (
        "git_checkouts",
        "its bare `move is None` arm moves a ticket branch and is no caller of the owner",
    ),
    "services/branch_takes_target.py": (
        "git_checkouts",
        "a bare update-ref on the ticket branch, on paths that may hold no session",
    ),
    "services/branch_triage_service.py": (
        "mover",
        "integration branches through the owner; its `branch -D` releases the checkout first",
    ),
    "services/change_pr.py": ("deleter", "deletes the branch it created a moment before"),
    "services/chat_branch_sweep.py": ("deleter", "chat branches, released before deletion"),
    "services/fanout_attempt_discard.py": (
        "deleter",
        "a losing attempt's branch, and the discard keeps it when the removal fails",
    ),
    "services/merge_queue_pull_heads.py": ("not-heads", "the queue's own pull refs"),
    "services/root_integration_sync.py": (
        "not-heads",
        "its own fix-base refs; the branch itself moves through git_merge_noco",
    ),
}


@pytest.fixture(name="local_ref_writers", scope="module")
def local_ref_writers_fixture() -> set[str]:
    """Every module whose indexed git calls write a local ref.

    Module-scoped, so the whole-package index (about 2s of parsing on a quiet
    machine, 9s on a loaded CI runner) is setup rather than the census's call,
    which the per-test ceiling times (`tests/slow_test_ceiling.py`); the same
    reason `tests/source_ast.py` gives for `package_trees`.
    """
    return {
        str(Path(call.runs_at.rpartition(":")[0]).relative_to(PACKAGE.name))
        for call in index_git_calls(PACKAGE)
        if call.ref_write in LOCAL_WRITES
    }


def _imports(module: str) -> set[str]:
    tree = ast.parse((PACKAGE.parent / PACKAGE.name / module).read_text())
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_every_module_that_moves_a_local_ref_answers_for_its_checkouts(local_ref_writers):
    """Driven from the git call index, not a hand-maintained list of call sites.

    `index_git_calls` follows wrappers to the `run_git` line, so a new bare
    writer appears here the moment it is written and fails until it is answered
    for. The message names `git_checkouts`, because that is the answer.
    """
    found = local_ref_writers

    missing = sorted(found - set(CHECKOUT_ANSWERS))
    assert not missing, (
        f"{missing} move a local ref and say nothing about the checkouts holding it. "
        "Call loregarden.services.git.git_checkouts from each one (precheck before the "
        "move, align after), then record its answer in CHECKOUT_ANSWERS with its reason."
    )
    stale = sorted(set(CHECKOUT_ANSWERS) - found)
    assert not stale, (
        f"{stale} no longer writes a local ref; remove the entry rather than leaving the "
        "census answering for a module it is not reading"
    )


@pytest.mark.parametrize("module", sorted(CHECKOUT_ANSWERS))
def test_each_modules_checkout_answer_is_the_one_it_can_actually_give(module):
    """The per-module answer, derived — not read back out of the table it claims.

    The two mechanical answers are checkable from the module's own imports, and
    a module claiming one it cannot give is the disarmed-census failure that
    lg-milestone-that-1417 paid for.
    """
    answer, reason = CHECKOUT_ANSWERS[module]
    assert answer in {"git_checkouts", "mover", "deleter", "not-heads"}, answer
    assert len(reason.split()) >= 4, "the reason is the point of the entry"
    imports = _imports(module)
    if answer == "git_checkouts":
        assert "loregarden.services.git.git_checkouts" in imports, (
            f"{module} claims it brings its checkouts along and never calls the helper"
        )
    if answer == "mover":
        assert "loregarden.services.integration_branch_moves" in imports, (
            f"{module} claims its moves go through the owner and never imports it"
        )


def test_the_checkout_census_covers_only_modules_the_landing_census_knows():
    """The two censuses read the same index and must not drift apart.

    `test_landing_survival.py:KNOWN_REF_WRITERS` answers "can it drop a
    landing?" for every ref write, remote ones included; this one answers "what
    about its checkouts?" for the local ones. A module in this table and not in
    that one means one of the two stopped being read from the index.
    """
    assert set(CHECKOUT_ANSWERS) <= set(KNOWN_REF_WRITERS)


def test_the_owner_prechecks_before_it_keeps_the_tip_it_leaves():
    """R6, read off the owner's own syntax: ordering is what criterion 3 pins.

    Asserted structurally as well as behaviourally, because the behavioural
    test above can only see the ABSENCE of a settled ref — which is also what a
    `_keep` that happened to fail looks like.
    """
    tree = ast.parse(Path(integration_branch_moves.__file__).read_text())
    owner = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "move_integration_branch"
    )
    at: dict[str, int] = {}
    for node in ast.walk(owner):
        if not isinstance(node, ast.Call):
            continue
        name = (
            node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        )
        if name in {"_checkouts_to_bring_along", "checkouts_holding", "would_refuse", "dirt_in"}:
            at["precheck"] = min(at.get("precheck", node.lineno), node.lineno)
        elif name in {"refuse_dropping_landings", "_keep"}:
            at[name] = min(at.get(name, node.lineno), node.lineno)

    assert "precheck" in at, "move_integration_branch asks nothing about the checkouts holding it"
    assert at["precheck"] < at["refuse_dropping_landings"], (
        "the checkout precheck runs below the landing guard"
    )
    assert at["precheck"] < at["_keep"], (
        "the checkout precheck runs below the settled-ref keep, so a refusal leaves a "
        "settled ref for a move that never happened"
    )


# --- criterion 10: the refactor leaves no dead helpers behind ------------------------------

#: Every module this change strips a helper out of, and what it lost. An orphan
#: is only findable per module, because a private name is module-local by
#: convention: `_git` is dead in `land_ticket` and alive in `git_checkouts`, so a
#: scan that pools the package's names together finds neither (measured — the
#: first version of the scan below reported zero orphans for exactly that reason).
STRIPPED_MODULES = {
    "services/land_ticket.py": "the `_align_worktrees`/`_worktrees`/`_stale` trio",
    "services/branch_takes_target.py": "`bring_tree_along`",
    "services/root_integration_sync.py": "`_checkout_holding`",
    "services/integration_branch_moves.py": "the precheck and the alignment it gained",
    "services/git/git_branch.py": "its call to `bring_tree_along`",
    "services/git/git_merge_noco.py": "the guard its bare arm gained",
}


def _orphaned_private_helpers(module: str) -> list[str]:
    """Top-level `_name` functions in ``module`` that nothing in the package reaches.

    References are counted in the DEFINING module plus any `from … import _name`
    anywhere in the package, which is what a private helper's reachability is.
    A helper reached only through `globals()` or a name built at runtime would
    read as an orphan here; nothing in these six modules does that, and the
    module list is deliberately this change's own.
    """
    tree = ast.parse((PACKAGE / module).read_text())
    used: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used.add(node.id)
        elif isinstance(node, ast.Attribute):
            used.add(node.attr)
    unreferenced = frozenset(
        node.name
        for node in tree.body
        if isinstance(node, _FUNCTION_NODES)
        and node.name.startswith("_")
        and not node.name.startswith("__")
        and node.name not in used
    )
    if not unreferenced:
        return []
    return sorted(unreferenced - _imported_anywhere(unreferenced))


def _imported_anywhere(names: frozenset[str]) -> set[str]:
    """Which of ``names`` some `from … import` in the package binds.

    A module is parsed only when its text holds one of the names, because a
    `from … import _x` cannot exist in a file that never spells `_x`. Parsing
    every module in the package instead put a parametrized case over the
    per-test slow ceiling on CI (6.00s against 5.61s, PR #1436), six times over
    for one answer that depends on at most a handful of names.
    """
    found: set[str] = set()
    for source in PACKAGE.rglob("*.py"):
        text = source.read_text()
        if not any(name in text for name in names):
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ImportFrom):
                found.update(alias.name for alias in node.names if alias.name in names)
    return found


def test_land_ticket_defines_neither_git_nor_words():
    """Criterion 10, in the criterion's own words: the two helpers, and zero calls.

    They existed only for the trio criterion 1 deletes, and no configured ruff
    rule reports an unused private function — so nothing else in this repository
    would ever say they are dead. Measured at 5ca2e100b: both still defined
    (:602, :606), zero references in the module.
    """
    land_ticket = PACKAGE / "services" / "land_ticket.py"
    tree = ast.parse(land_ticket.read_text())

    # Walked, not read off `tree.body`: a definition moved under a class or an
    # `if TYPE_CHECKING` is still a definition, and a top-level-only scan is the
    # cheapest way to keep one.
    defined = [
        node.name
        for node in ast.walk(tree)
        if isinstance(node, _FUNCTION_NODES) and node.name in {"_git", "_words"}
    ]
    assert defined == [], (
        f"land_ticket.py still defines {defined}: orphaned by this refactor means deleted "
        "in this change, since no configured ruff rule reports an unused private function"
    )
    called = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        )
        in {"_git", "_words"}
    ]
    assert called == [], f"land_ticket.py calls _git/_words at {called}, so they are not orphans"


@pytest.mark.parametrize("module", sorted(STRIPPED_MODULES))
def test_no_private_helper_this_refactor_orphaned_is_left_behind(module):
    """The criterion's "any other private helper" clause, derived rather than listed.

    Deleting the two helpers the criterion names by name passes the test above
    and leaves any other orphan standing — that is the mutation this kills. The
    scan found exactly `land_ticket._git` and `_words` across these six modules
    at 5ca2e100b, so a failure here is this change's own leftover and not a
    pre-existing one.
    """
    orphans = _orphaned_private_helpers(module)

    assert orphans == [], (
        f"{module} lost {STRIPPED_MODULES[module]} and left {orphans} behind, reached from "
        "nowhere in the package: delete them in this change"
    )


# --- criterion 11: the listing survives a concurrent `worktree add` ------------------------

#: What git says when it enumerates a worktree another `worktree add` is still
#: filling in (`git_subprocess.py`'s own ceiling comment; measured 2026-11-30 at
#: 1 in 240 adds, eight at a time). The listing now gates EVERY `refs/heads/*`
#: move at three writers and fails closed, so without an answer to this a race
#: in one ticket's worktree refuses an unrelated ticket's move.
COMMONDIR_RACE = (
    "fatal: failed to read '/repo/.git/worktrees/ticket-other-1/commondir': "
    "No such file or directory\n"
)


def _listing_that_fails(times: int, attempts: list[str]):
    """A `run_git` that answers `COMMONDIR_RACE` to the first ``times`` listings.

    Every other git call, and every listing after that, goes to the real one:
    a stub that answered the whole module would test the stub. Patched onto
    `git_checkouts.run_git` — the module imports it by name, and a listing moved
    under `worktree_admin_lock` still goes through it.
    """
    real = git_subprocess.run_git

    def stub(args, **kwargs):
        if list(args[:2]) == ["worktree", "list"]:
            attempts.append(" ".join(args))
            if len(attempts) <= times:
                return subprocess.CompletedProcess(list(args), 128, "", COMMONDIR_RACE)
        return real(args, **kwargs)

    return stub


def test_a_commondir_race_on_the_listing_does_not_refuse_an_unrelated_move(
    session, workspace, repo, tree, tmp_path, monkeypatch
):
    """One losing listing must not become a refused move (criterion 11a).

    This pins the RETRY arm, which is the narrower of the two the criterion
    permits: putting `list` under `worktree_admin_lock` serializes loregarden's
    own adds and leaves the racer the ceiling comment itself names — a person's
    shell, or a git that only enumerates worktrees — so under the lock alone
    this scenario still refuses. Taking the lock as well is free; dropping the
    retry is not.
    """
    expected, merged, _scratch = _a_merge_commit(repo, tmp_path, BRANCH)
    attempts: list[str] = []
    monkeypatch.setattr(git_checkouts, "run_git", _listing_that_fails(1, attempts))

    row = move_integration_branch(
        session, workspace, BRANCH, merged, "merge", writer="t.move", expected=expected
    )

    assert row is not None, "a race in another ticket's worktree refused this ticket's move"
    assert _sha(repo, f"refs/heads/{BRANCH}") == merged
    assert _index_is_at(tree, merged), "the retry answered, and then nothing followed the ref"
    assert _clean(tree) == "", _clean(tree)
    assert len(attempts) == 2, (
        f"the listing was attempted {len(attempts)} times: once is the defect, and more than "
        "twice is a retry loop around a repository that is genuinely unreadable"
    )


def test_the_leaf_itself_is_what_retries_the_losing_listing(repo, tree, monkeypatch):
    """The retry belongs to `checkouts_holding`, not to one writer (criterion 11).

    The mutation this kills: a retry written into `move_integration_branch`
    alone. The move above would pass and the other two writers — the bare
    `update-ref` arm and `branch_takes_target._move`, neither of which is a
    caller of the owner — would each keep refusing an unrelated move on a race
    they never answer for. The enumeration is the leaf's, so the retry is too.
    """
    attempts: list[str] = []
    monkeypatch.setattr(git_checkouts, "run_git", _listing_that_fails(1, attempts))

    held = git_checkouts.checkouts_holding(repo, BRANCH)

    assert [Path(path).resolve() for path in held] == [tree.resolve()]
    assert len(attempts) == 2, f"{len(attempts)} listing attempts: the retry is once"


def test_a_listing_that_keeps_failing_still_refuses_the_move(
    session, workspace, repo, tree, tmp_path, monkeypatch
):
    """The retry must not turn "unknown" into "nobody" (criterion 11b).

    The cheap way to make the test above pass is to answer `()` on a failed
    listing, or to swallow the second failure too — either one moves the ref
    under a checkout nobody looked at, which is 1335 exactly. So a listing that
    never answers still raises `CheckoutLookupError`, and the move still stops
    with nothing written.
    """
    expected, merged, _scratch = _a_merge_commit(repo, tmp_path, BRANCH)
    attempts: list[str] = []
    monkeypatch.setattr(git_checkouts, "run_git", _listing_that_fails(99, attempts))

    with pytest.raises(CheckoutLookupError):
        git_checkouts.checkouts_holding(repo, BRANCH)
    attempts.clear()
    with pytest.raises(BranchMoveRefused) as refused:
        move_integration_branch(
            session, workspace, BRANCH, merged, "merge", writer="t.move", expected=expected
        )

    assert "commondir" in str(refused.value), "git's own words, so the operator can see the race"
    assert _sha(repo, f"refs/heads/{BRANCH}") == expected, "the ref moved on an unknown answer"
    assert _moves(session, workspace) == []
    assert 1 <= len(attempts) <= 2, (
        f"{len(attempts)} listing attempts for one move: the retry is once, not a loop"
    )


def test_the_commondir_ceiling_comment_no_longer_offers_an_untaken_upgrade():
    """Criterion 11c: the next reader must not be told this upgrade is still pending.

    `git_subprocess.py`'s ceiling comment names the upgrade this criterion takes
    ("retry on commondir read failure … once one is seen"). One has now been
    seen, so either the comment says so and stops advertising the upgrade, or it
    is gone because `list` moved under the lock — and a ceiling marker that
    keeps its `upgrade:` clause is, by the marker's own grammar
    (`py_ceiling_marker_check.py`), a shortcut nobody has taken.
    """
    source = Path(git_subprocess.__file__).read_text()
    comments = [
        token.string
        for token in tokenize.generate_tokens(StringIO(source).readline)
        if token.type == tokenize.COMMENT
    ]
    about_the_race = [text for text in comments if "commondir" in text]

    pending = [text for text in about_the_race if "upgrade:" in text]
    assert pending == [], (
        f"the commondir ceiling still offers its upgrade as untaken: {pending}. It has been "
        "taken — say so, or remove the marker if `list` moved under worktree_admin_lock"
    )
    if not about_the_race:
        assert "list" in git_subprocess.WORKTREE_ADMIN_SUBCOMMANDS, (
            "the ceiling comment is gone and `list` is not under the worktree-admin lock, so "
            "nothing records how the race the comment named is answered"
        )
