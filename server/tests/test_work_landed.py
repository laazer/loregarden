"""Is a branch's work on a ref? One answer, for every shape of history.

Publishing a tree squashes it onto the base (#621), so afterwards no commit on
the base is a commit on the branch, and every surface that asked "is this
branch's work there?" had to learn squash on its own. Six fixes taught six
surfaces (#609, #627, #631, #654, #655, #659), with four different checks
between them, and they disagreed: `adds_nothing` compared against the tip
only, so a squash the base later edited read as unlanded while
`superseding_commit` read it as landed.

So the question has one owner, `work_landed.landing_commit`, and this module
holds both halves of keeping it that way: every history shape built for real,
with the answer it must get, and a boundary test that no surface asks the
question any other way.
"""

from __future__ import annotations

import ast
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

import pytest
from loregarden.services import work_landed
from loregarden.services.git import git_merge_noco
from loregarden.services.work_landed import landing_commit
from tests.source_ast import parse_path

SERVICES = Path(__file__).resolve().parents[1] / "loregarden"


class _Repo:
    def __init__(self, root: Path) -> None:
        self.root = root

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", *args], cwd=self.root, check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    def commit(self, message: str, **files: str | None) -> str:
        for name, body in files.items():
            path = self.root / name
            if body is None:
                path.unlink()
            else:
                path.write_text(body)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def squash_onto_main(self, branch: str) -> str:
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--squash", branch)
        return self.commit(f"squash {branch}")

    def tip(self, ref: str) -> str:
        return self.git("rev-parse", f"refs/heads/{ref}")


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> _Repo:
    repo = _Repo(tmp_path / "repo")
    repo.root.mkdir()
    repo.git("init", "-q", "-b", "main")
    repo.git("config", "user.email", "t@example.com")
    repo.git("config", "user.name", "Test")
    repo.git("config", "commit.gpgsign", "false")
    repo.commit("seed", **{"seed.txt": "seed\n", "shared.txt": "one\ntwo\nthree\n"})
    repo.git("checkout", "-q", "-b", "feature")
    return repo


# ---- the shapes ------------------------------------------------------------


def _unlanded(repo: _Repo) -> None:
    repo.commit("work", **{"a.txt": "a\n"})


def _merged(repo: _Repo) -> None:
    repo.commit("work", **{"a.txt": "a\n"})
    repo.git("checkout", "-q", "main")
    repo.git("merge", "-q", "--no-ff", "-m", "merge feature", "feature")


def _fast_forwarded(repo: _Repo) -> None:
    repo.commit("work", **{"a.txt": "a\n"})
    repo.git("checkout", "-q", "main")
    repo.git("merge", "-q", "--ff-only", "feature")


def _squashed(repo: _Repo) -> None:
    repo.commit("work", **{"a.txt": "a\n"})
    repo.commit("more", **{"shared.txt": "one\nTWO\nthree\n"})
    repo.squash_onto_main("feature")


def _squashed_then_edited(repo: _Repo) -> None:
    """#570's shape: the base rewrote the very line the squash brought in, so
    merging the branch into the tip conflicts, though its work did land."""
    _squashed(repo)
    repo.commit("later edit", **{"shared.txt": "one\nTWO, revised\nthree\n"})


def _squashed_then_unrelated(repo: _Repo) -> None:
    _squashed(repo)
    repo.commit("unrelated", **{"seed.txt": "seed\nmore\n"})


def _squashed_then_reverted(repo: _Repo) -> None:
    """Landing is a fact about history: the revert is the base's own later change."""
    _squashed(repo)
    repo.git("revert", "--no-edit", "HEAD")


def _partly_squashed(repo: _Repo) -> None:
    """Only the first of two commits reached the base."""
    repo.commit("first", **{"a.txt": "a\n"})
    repo.git("checkout", "-q", "-b", "first-only")
    repo.squash_onto_main("first-only")
    repo.git("checkout", "-q", "feature")
    repo.commit("second", **{"b.txt": "b\n"})


def _moved_on_after_squash(repo: _Repo) -> None:
    _squashed(repo)
    repo.git("checkout", "-q", "feature")
    repo.commit("after", **{"c.txt": "c\n"})


def _empty_branch(repo: _Repo) -> None:
    """Nothing to deliver, so nothing is missing: the same answer `land_ticket`
    has always given a branch the target already contains."""


def _nets_to_nothing(repo: _Repo) -> None:
    """Commits that cancel out add nothing, though no commit is shared."""
    repo.commit("add", **{"a.txt": "a\n"})
    repo.commit("remove", **{"a.txt": None})


def _base_has_the_same_change(repo: _Repo) -> None:
    """The same edit made independently on the base, as a cherry-pick is."""
    work = repo.commit("work", **{"a.txt": "a\n"})
    repo.git("checkout", "-q", "main")
    repo.commit("unrelated first", **{"seed.txt": "seed\nmore\n"})
    repo.git("cherry-pick", work)


@dataclass(frozen=True)
class Shape:
    build: Callable[[_Repo], None]
    landed: bool


SHAPES: dict[str, Shape] = {
    "unlanded": Shape(_unlanded, landed=False),
    "merged": Shape(_merged, landed=True),
    "fast-forwarded": Shape(_fast_forwarded, landed=True),
    "squashed": Shape(_squashed, landed=True),
    "squashed, then the base edited the same file": Shape(_squashed_then_edited, landed=True),
    "squashed, then the base moved on": Shape(_squashed_then_unrelated, landed=True),
    "squashed, then reverted on the base": Shape(_squashed_then_reverted, landed=True),
    "only the first commit squashed": Shape(_partly_squashed, landed=False),
    "squashed, then the branch moved on": Shape(_moved_on_after_squash, landed=False),
    "an empty branch": Shape(_empty_branch, landed=True),
    "commits that net to nothing": Shape(_nets_to_nothing, landed=True),
    "the same change cherry-picked": Shape(_base_has_the_same_change, landed=True),
}


@pytest.mark.parametrize("shape", SHAPES.values(), ids=SHAPES.keys())
def test_every_shape_of_history_gets_its_answer(repo: _Repo, shape: Shape):
    shape.build(repo)
    holder = landing_commit(repo.root, repo.tip("feature"), repo.tip("main"))

    assert bool(holder) is shape.landed
    if holder:
        # The holder is on the base, and holds everything the branch adds.
        repo.git("merge-base", "--is-ancestor", holder, repo.tip("main"))


def test_a_squash_followed_by_more_base_commits_than_the_scan_limit_is_landed(repo: _Repo):
    """The squash is the oldest base commit after the fork, so a scan capped at
    the newest N never reached it once the base had N more commits on the
    branch's paths: lg-external-harness-463's tree read as unlanded behind 204,
    and its conflict card could never close. Scaled down by patching the limit."""
    _squashed(repo)
    squash = repo.tip("main")
    for n in range(3):
        repo.commit(f"later edit {n}", **{"shared.txt": f"one\nTWO, revision {n}\nthree\n"})
    work_landed._landing_commit.cache_clear()
    with mock.patch.object(git_merge_noco, "SUPERSEDE_SCAN_LIMIT", 2):
        holder = landing_commit(repo.root, repo.tip("feature"), repo.tip("main"))

    assert holder == squash


def _ancestry_check_fails(real_git: Callable[..., subprocess.CompletedProcess[str]]):
    """`git merge-base --is-ancestor` exiting 128, as it does when git cannot tell."""

    def git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
        if args[:2] == ("merge-base", "--is-ancestor"):
            return subprocess.CompletedProcess(list(args), 128, "", "fatal: simulated")
        return real_git(repo_root, *args)

    return git


@pytest.mark.parametrize("shape", SHAPES.values(), ids=SHAPES.keys())
def test_a_failing_ancestry_check_never_reads_as_not_landed(repo: _Repo, shape: Shape):
    """`is_ancestor` answers False when git fails, not only when the answer is no.

    The answer is remembered for the life of the process, so a failure read as
    "no" would pin a landed branch as unlanded until a restart. It cannot today:
    every route past a False ancestry check either proves the answer with git
    calls that raise on failure, or raises itself. This holds that in place for
    every shape, so a change to the fallbacks that broke it fails here.
    """
    shape.build(repo)
    work_landed._landing_commit.cache_clear()
    with mock.patch.object(
        git_merge_noco, "_git", side_effect=_ancestry_check_fails(git_merge_noco._git)
    ):
        holder = landing_commit(repo.root, repo.tip("feature"), repo.tip("main"))

    assert bool(holder) is shape.landed


# ---- one owner -------------------------------------------------------------

#: The building blocks the question used to be answered with, ad hoc.
_BUILDING_BLOCKS = frozenset({"superseding_commit", "adds_nothing"})

#: Where they may still be used: their definition, and the one owner.
_OWNERS = frozenset({"services/git/git_merge_noco.py", "services/work_landed.py"})


@pytest.mark.usefixtures("package_trees")
def test_no_surface_asks_the_question_any_other_way():
    """Every surface goes through `landing_commit`, so none can learn squash on
    its own again. A new surface that reaches for a building block instead
    fails here, not as the seventh fix."""
    offenders: list[str] = []
    for path in sorted(SERVICES.rglob("*.py")):
        relative = path.relative_to(SERVICES).as_posix()
        if relative in _OWNERS:
            continue
        tree = parse_path(path)
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.ImportFrom):  # py-org: allow-isinstance
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.Attribute):  # py-org: allow-isinstance
                names = [node.attr]
            offenders += [f"{relative}: {name}" for name in names if name in _BUILDING_BLOCKS]
    assert not offenders, (
        "Ask whether a branch's work is on a ref with work_landed.landing_commit: "
        f"{sorted(set(offenders))}"
    )


def test_the_answer_for_a_commit_pair_is_remembered(tmp_path):
    """Commits are immutable, so a pair's answer never changes; the ticket page
    asked it for every prerequisite on every poll, at up to four git calls."""
    work_landed._landing_commit.cache_clear()
    with mock.patch.object(work_landed, "is_ancestor", return_value=True) as asked:
        first = work_landed.landing_commit(tmp_path, "a" * 40, "b" * 40)
        second = work_landed.landing_commit(tmp_path, "a" * 40, "b" * 40)

    assert first == second == "a" * 40
    assert asked.call_count == 1


def test_git_failing_to_answer_is_not_remembered(tmp_path):
    """A commit git does not have yet raises; once fetched, it must be asked again."""
    work_landed._landing_commit.cache_clear()
    with (
        mock.patch.object(work_landed, "is_ancestor", return_value=False),
        mock.patch.object(work_landed, "merge_base", return_value="f" * 40),
        mock.patch.object(
            work_landed, "superseding_commit", side_effect=[RuntimeError("bad object"), "c" * 40]
        ),
    ):
        with pytest.raises(RuntimeError):
            work_landed.landing_commit(tmp_path, "a" * 40, "b" * 40)
        assert work_landed.landing_commit(tmp_path, "a" * 40, "b" * 40) == "c" * 40
