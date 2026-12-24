"""The leaf that brings a checked-out branch's worktree along (lg-milestone-that-3250).

Criterion 1, and the two traps the relocation can fall into.

`services/git/git_checkouts.py` is the one copy of a job that was written three
times in CALLERS of the move (`land_ticket._align_worktrees`,
`branch_takes_target.bring_tree_along`, `root_integration_sync._checkout_holding`)
and missing from the writer the merge turn reaches. It is a leaf on purpose:
`branch_takes_target`'s paths may hold no `MergeTurnSeat`, so a helper with a
`Session` in it cannot be called where it is needed.

Two things these tests exist to stop, because both leave every landed test green:

1. **The one-tree shortcut.** `read-tree -m -u HEAD`, or a `--reset` fallback, is
   the cheapest way to make a newly refusing case "pass", and git's documented
   meaning for the one-tree form is "reset the index to this tree": a staged
   addition is in neither tree and is dropped from the index *and* the working
   tree at rc=0. That is lg-milestone-that-920's data loss;
   `test_land_worktree_alignment.py`'s docstring is the long version, and
   `test_align_keeps_a_staged_addition_the_one_tree_form_would_drop` below is
   the same oracle at the new leaf.
2. **"Unknown" reading as "nobody".** A failed `git worktree list` answering
   `()` is how a ref gets moved under a checkout that nobody knew was there.
   `root_integration_sync._checkout_holding` had this rule and the helper keeps it.

`git status --porcelain` is only empty in a tree with no loregarden-own files and
no untracked output, so every cleanliness assertion here is made on a bare
scratch repository cut by `make_repo` — not through `excluding_own_files`. The
one test that is about own files says so by name.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from loregarden.services.git.git_checkouts import (
    CheckoutLookupError,
    align,
    checkouts_holding,
    dirt_in,
    would_refuse,
)
from loregarden.services.reload_sentinel import RELOAD_SENTINEL
from tests.worktree_helpers import commit_on, git, make_repo

MODULE = (
    Path(__file__).resolve().parents[1] / "loregarden" / "services" / "git" / "git_checkouts.py"
)

#: What a leaf is allowed to reach for (criterion 1). `Path` and the standard
#: library are free; these are the only loregarden modules.
ALLOWED_IMPORTS = {
    "loregarden.services.git.git_subprocess",
    "loregarden.services.own_tree_files",
}


@pytest.fixture(name="repo")
def repo_fixture(tmp_path) -> Path:
    """A scratch repository on `main` with one commit, and a ticket branch on it."""
    repo = make_repo(tmp_path)
    git(repo, "branch", "loregarden/lg-1", "main")
    return repo


def _sha(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", ref).stdout.strip()


def _worktree_on(repo: Path, branch: str, path: Path) -> Path:
    """A worktree on `branch` at `path`. `--force`: git refuses a second one otherwise,
    and more than one checkout holding a branch is the state under test."""
    git(repo, "worktree", "add", "-q", "--force", str(path), branch)
    return path


def _index_is_at(tree: Path, sha: str) -> bool:
    """Whether `tree`'s index still holds `sha`'s tree — 1335's own measurement.

    A worktree's `HEAD` is symbolic to its branch, so once the ref has moved
    `rev-parse HEAD` already answers the NEW tip while the index and files sit
    at the old one. That gap IS the bug, so staleness is asserted on the index.
    """
    return git(tree, "diff", "--cached", "--name-only", sha).stdout.strip() == ""


def _moved(repo: Path, branch: str, filename: str, content: str) -> tuple[str, str]:
    """`branch`'s tip before and after one commit on it, as a move's two trees."""
    before = _sha(repo, branch)
    after = commit_on(repo, branch, filename, content)
    return before, after


# --- which checkouts hold the branch ------------------------------------------------------


def test_checkouts_holding_names_every_worktree_on_the_branch(repo, tmp_path):
    """Including the primary checkout, which is a worktree like any other.

    git is asked, not the `Worktree` table, because git also sees the checkouts
    the table has lost track of — 1335's tree was in both, but the rule is the
    one `land_ticket._align_worktrees` already had.
    """
    first = _worktree_on(repo, "loregarden/lg-1", tmp_path / "wt-one")
    git(repo, "branch", "loregarden/lg-2", "main")
    _worktree_on(repo, "loregarden/lg-2", tmp_path / "wt-other")
    second = _worktree_on(repo, "loregarden/lg-1", tmp_path / "wt-two")

    held = checkouts_holding(repo, "loregarden/lg-1")

    assert {Path(p).resolve() for p in held} == {first.resolve(), second.resolve()}
    assert all(isinstance(path, Path) for path in held), "paths, not strings"
    primary = Path(git(repo, "rev-parse", "--show-toplevel").stdout.strip()).resolve()
    assert [Path(p).resolve() for p in checkouts_holding(repo, "main")] == [primary], (
        "the primary checkout holds main and is a worktree like any other"
    )
    assert checkouts_holding(repo, "loregarden/no-such-branch") == ()


def test_a_failed_worktree_list_raises_rather_than_answering_no_checkouts(tmp_path):
    """ "Unknown" must not read as "nobody" (`root_integration_sync`'s rule).

    A caller that gets `()` from a failed listing moves the ref under a checkout
    it never looked at, which is exactly 1335. The weakness this kills: a bare
    `except`/`returncode != 0 -> return ()` in the lookup.
    """
    not_a_repo = tmp_path / "plain-directory"
    not_a_repo.mkdir()

    with pytest.raises(CheckoutLookupError):
        checkouts_holding(not_a_repo, "loregarden/lg-1")


def test_a_prunable_worktree_entry_is_skipped(repo, tmp_path):
    """git keeps listing a worktree whose directory is gone, with its branch.

    Running git in a directory that is not there raises before git is reached,
    so a move would be refused forever by a checkout nobody has. The leg a
    rewrite drops; `test_land_worktree_alignment.py` pins the same thing one
    level up.
    """
    tree = _worktree_on(repo, "loregarden/lg-1", tmp_path / "wt-gone")
    for child in sorted(tree.rglob("*"), reverse=True):
        child.unlink() if child.is_file() or child.is_symlink() else child.rmdir()
    tree.rmdir()
    assert "prunable" in git(repo, "worktree", "list", "--porcelain").stdout, (
        "git no longer reports the deleted worktree as prunable, so this asserts nothing"
    )

    assert checkouts_holding(repo, "loregarden/lg-1") == ()


def test_a_worktree_path_with_a_newline_in_it_cannot_forge_a_branch_line(repo, tmp_path):
    """`--porcelain` escapes nothing, so a path may spell its own `branch` line.

    Parsed `-z`, every attribute is one NUL-terminated field and the newline
    stays inside the path. Parsed by lines, the forged line decides which
    working tree gets written to — the `-z` record parser moving out of
    `land_ticket._worktrees` is the leg that must move with it.
    """
    forged = tmp_path / "wt\nbranch refs/heads/loregarden/victim"
    git(repo, "branch", "loregarden/victim", "main")
    _worktree_on(repo, "loregarden/lg-1", forged)

    assert checkouts_holding(repo, "loregarden/victim") == (), (
        "a path forged the branch line of a branch no worktree holds"
    )
    assert [Path(p).resolve() for p in checkouts_holding(repo, "loregarden/lg-1")] == [
        forged.resolve()
    ], "and the real holder is still found, as one record"


# --- what counts as the checkout's own work -----------------------------------------------


@pytest.mark.parametrize("staged", [True, False], ids=["index-vs-head", "worktree-vs-index"])
def test_dirt_in_reports_a_tracked_edit_on_either_side_of_the_index(repo, tmp_path, staged):
    """A2: any tracked dirt, not only what `read-tree` would find in the way.

    Both sides of the index count, because both are work the move would have to
    answer for: a `git diff --cached HEAD` only check misses an unstaged edit,
    and a `git diff` only check misses a staged one. 1335's tree had 930 paths
    on the staged side and none on the other.
    """
    tree = _worktree_on(repo, "loregarden/lg-1", tmp_path / "wt")
    (tree / "seed.txt").write_text("the checkout's own edit\n")
    if staged:
        git(tree, "add", "seed.txt")

    dirt = dirt_in(tree)

    assert any("seed.txt" in entry for entry in dirt), dirt


def test_dirt_in_is_empty_in_a_clean_checkout(repo, tmp_path):
    tree = _worktree_on(repo, "loregarden/lg-1", tmp_path / "wt")

    assert dirt_in(tree) == ()


def test_dirt_in_ignores_an_untracked_file(repo, tmp_path):
    """Untracked stays ignored, on `landing_uncommitted`'s own reasoning.

    It is mostly generated output, and the only untracked entry in 1335's tree
    was a `node_modules` symlink. Refusing every move over one stops more work
    than the defect does.
    """
    tree = _worktree_on(repo, "loregarden/lg-1", tmp_path / "wt")
    (tree / "baked_texture.png").write_bytes(b"\x89PNG")

    assert dirt_in(tree) == ()


def test_dirt_in_discounts_loregardens_own_files(repo, tmp_path):
    """The one assertion here made THROUGH `excluding_own_files`, as criterion 1 names it.

    A reload sentinel an agent touched is not the checkout's work, and a plain
    `git status --porcelain` would refuse every move in a tree that has one
    (lmkr-execution-leaves-13). The weakness: a `dirt_in` that forgets
    `own_tree_files` reads as stricter and is simply wrong.

    STAGED on purpose. Left untracked it is discounted by the untracked rule
    above whether `excluding_own_files` is called or not, so the test passes
    against a `dirt_in` that never heard of own files — vacuous, and measured:
    dropping `excluding_own_files` from a stub left this green until the file
    was staged.
    """
    tree = _worktree_on(repo, "loregarden/lg-1", tmp_path / "wt")
    (tree / RELOAD_SENTINEL).parent.mkdir(parents=True, exist_ok=True)
    (tree / RELOAD_SENTINEL).write_text("touched\n")
    git(tree, "add", str(RELOAD_SENTINEL))
    assert git(tree, "status", "--porcelain").stdout.startswith("A "), (
        "the sentinel is not reported as tracked dirt here, so this asserts nothing"
    )

    assert dirt_in(tree) == ()


# --- the dry run --------------------------------------------------------------------------


def test_would_refuse_says_nothing_when_the_move_is_not_in_the_way(repo, tmp_path):
    tree = _worktree_on(repo, "loregarden/lg-1", tmp_path / "wt")
    before, after = _moved(repo, "loregarden/lg-1", "arrived.txt", "from the move\n")

    assert would_refuse(tree, before, after) == ""
    assert not (tree / "arrived.txt").exists(), "a dry run writes nothing"
    assert _index_is_at(tree, before), "and leaves the index where it was"


def test_would_refuse_answers_gits_own_words_and_writes_nothing(repo, tmp_path):
    """`read-tree -n -m -u <old> <new>`: 0 when nothing is in the way, 128 with
    `error: Entry '<p>' would be overwritten by merge. Cannot merge.` when it is.

    Verified on git 2.50.1. The refusal is the operator's sentence, so it is
    git's words and not a paraphrase — and nothing may be written, because this
    runs BEFORE the ref moves and a move that is then refused must leave the
    checkout exactly as it was.
    """
    tree = _worktree_on(repo, "loregarden/lg-1", tmp_path / "wt")
    (tree / "incoming.txt").write_text("the checkout got there first\n")
    before, after = _moved(repo, "loregarden/lg-1", "incoming.txt", "from the move\n")

    refused = would_refuse(tree, before, after)

    assert "incoming.txt" in refused, refused
    assert "merge" in refused.lower(), "git's own words"
    assert (tree / "incoming.txt").read_text() == "the checkout got there first\n"
    assert _index_is_at(tree, before), "nothing was written: the ref has not moved yet"


# --- the alignment ------------------------------------------------------------------------


def test_align_brings_a_clean_checkout_to_the_new_tree(repo, tmp_path):
    tree = _worktree_on(repo, "loregarden/lg-1", tmp_path / "wt")
    before, after = _moved(repo, "loregarden/lg-1", "arrived.txt", "from the move\n")

    assert align(tree, before, after) == ""

    assert (tree / "arrived.txt").read_text() == "from the move\n"
    assert git(tree, "status", "--porcelain").stdout.strip() == "", (
        "the checkout is left clean, not staged-dirty in reverse — this is 1335"
    )


def test_align_refuses_rather_than_writing_over_the_checkouts_edit(repo, tmp_path):
    """The same answer the untracked-collision leg already gives.

    There is no answer that both applies the move and keeps the edit, so git
    refuses and the words come back. What must NOT happen is rc=0 with the
    index reset to the new tip, which turns the edit into a revert of the
    change that just arrived.
    """
    tree = _worktree_on(repo, "loregarden/lg-1", tmp_path / "wt")
    (tree / "seed.txt").write_text("the operator's edit\n")
    before, after = _moved(repo, "loregarden/lg-1", "seed.txt", "from the move\n")

    refused = align(tree, before, after)

    assert "seed.txt" in refused, refused
    assert (tree / "seed.txt").read_text() == "the operator's edit\n", (
        "the edit was discarded — lg-milestone-that-920's failure on another path"
    )


def test_align_keeps_a_staged_addition_the_one_tree_form_would_drop(repo, tmp_path):
    """lg-milestone-that-920's own oracle, at the leaf that now owns the job.

    A file staged in the checkout is in NEITHER tree of the move. The two-tree
    `read-tree -m -u <before> <after>` leaves it alone (it is out of the move's
    way); the one-tree `read-tree -m -u HEAD` and `--reset` both drop it from
    the index and the working tree at rc=0 — no refusal, nothing returned,
    nothing blocked. That is the cheap way to make the refusing cases above
    pass, and this is what catches it.
    """
    tree = _worktree_on(repo, "loregarden/lg-1", tmp_path / "wt")
    (tree / "staged_only.txt").write_text("staged, in neither tree\n")
    git(tree, "add", "staged_only.txt")
    before, after = _moved(repo, "loregarden/lg-1", "elsewhere.txt", "from the move\n")

    assert align(tree, before, after) == ""

    assert (tree / "staged_only.txt").exists(), (
        "the staged addition was deleted from the working tree: a one-tree "
        "read-tree or a --reset, which re-opens lg-milestone-that-920"
    )
    assert "staged_only.txt" in git(tree, "diff", "--cached", "--name-only", "HEAD").stdout, (
        "and it is still staged"
    )
    assert (tree / "elsewhere.txt").read_text() == "from the move\n", "the move still arrived"


def test_align_in_a_directory_that_is_not_there_answers_rather_than_raising(repo, tmp_path):
    """Both answers are `str`; an `OSError` from a vanished directory is one of them.

    `land_ticket._align_worktrees` caught `OSError` around its `read-tree` for
    this. A leaf that lets it out turns a stale checkout into a crash in three
    writers at once.
    """
    before, after = _moved(repo, "loregarden/lg-1", "arrived.txt", "from the move\n")

    assert align(tmp_path / "never-existed", before, after) != ""


# --- the leaf's own shape -----------------------------------------------------------------


def test_the_helper_is_a_leaf_with_no_database_in_it():
    """Criterion 1's constraint, and the reason for it.

    `branch_takes_target._move`'s callers may hold no `MergeTurnSeat`, so there
    is no `Session` to pass; a helper that needs one cannot be called at the
    writer that needs it most, which is how "every writer" quietly becomes
    "every writer that had a session".
    """
    tree = ast.parse(MODULE.read_text())
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)

    reached = {name for name in modules if name.startswith("loregarden")}
    assert reached <= ALLOWED_IMPORTS, f"not a leaf any more: {sorted(reached - ALLOWED_IMPORTS)}"
    assert not {name for name in modules if name.startswith("sqlmodel")}, "no Session in a leaf"
    source = MODULE.read_text()
    assert "Session" not in source and "Workspace" not in source
