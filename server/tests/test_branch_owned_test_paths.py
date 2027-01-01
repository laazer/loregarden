"""A test must read the files its own branch changed, not another checkout's.

`tests.repo_paths.REPO_ROOT` honours `LOREGARDEN_REPO_ROOT`, and the check that
settles acceptance criteria before the gate runs with that variable naming the
PRIMARY checkout while `cwd` is the ticket's worktree. A test module that
resolves a file THIS BRANCH changed through `REPO_ROOT` therefore exercises
main's copy of it: the branch's behaviour is invisible, and the module either
fails for a reason that cannot be reproduced in the worktree or — worse —
passes while reading code that does not contain the change.

`repo_paths.OWN_CHECKOUT_ROOT` is the same walk with the override ignored, and
is what a branch-owned file must come from.

Exercised by running the suite under test as a subprocess against a checkout
that is identical to this one except for the single script those tests drive.
A module that reads its own branch's files cannot notice the difference; one
that follows the override reads the wrong script and goes red.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT, existing_base_ref

#: The suite whose subject is a script this branch changed, so its result must
#: not depend on which checkout `LOREGARDEN_REPO_ROOT` happens to name.
SUITE_OVER_A_BRANCH_OWNED_FILE = "tests/test_sandbox_script.py"

#: The script those suites copy into their fake checkouts. Replaced by a stub in
#: the decoy checkout, so following the override is observable.
DIVERGING_SCRIPT = Path("scripts") / "sandbox.sh"

#: The suites whose subject is a source file or a test module THIS branch added,
#: asserted on by reading the tree (a source read as text, a `prevented_by`
#: pointer, an rglob census). lg-carry-product-2951 added the slug validator and
#: its test module, and both suites read them through the tree.
SUITES_OVER_BRANCH_OWNED_SOURCE = (
    "tests/test_workspace_create_slug.py"
    "::test_the_boundary_asks_the_one_existing_rule_rather_than_a_second_pattern",
    "tests/test_workspace_create_slug.py"
    "::test_the_operation_is_the_only_caller_of_the_one_workspace_row_writer",
    "tests/test_invariants.py::test_every_defect_invariant_points_at_a_prevention_test_that_exists",
)

#: The boundary whose validator this branch added, as a checkout that predates
#: it would hold it: the operation still exists, so the module still imports and
#: `.create_workspace(` is still called — only the slug rule is missing. A stub
#: that dropped the whole module would fail those suites for the wrong reason.
STUB_BOUNDARY = '''"""Another checkout's copy, predating this branch's slug validator."""


class WorkspaceCreateRequest:
    slug: str


def _create(session, request, _caller):
    return WorkflowService(session).create_workspace(slug=request.slug)
'''

STUB_SCRIPT = (
    "#!/usr/bin/env bash\n# another checkout's sandbox.sh, without this branch's change\nexit 0\n"
)


def _decoy_checkout(tmp_path: Path, diverging: dict[Path, str | None] | None = None) -> Path:
    """A checkout mirroring this one, diverging only at the given paths.

    Built from symlinks so nothing is copied: it has to satisfy everything the
    suites' own conftest reads (`.lefthook/scripts/`, `server/`, `client/`) and
    be accepted by `find_repo_root`, which requires a `lefthook.yml`.

    `diverging` maps a repo-relative path to the content it holds here instead,
    or to `None` to leave it out altogether — which is how a checkout that
    PREDATES a file this branch added is modelled. Every directory on the way
    to such a path is materialised as a real directory of symlinks to its own
    siblings, so the divergence is the only observable difference.
    """
    diverging = diverging or {DIVERGING_SCRIPT: STUB_SCRIPT}
    root = tmp_path / "other-checkout"

    #: Every directory that must be real rather than a symlink: each diverging
    #: path's ancestors, so a write inside one cannot reach back into this tree.
    materialise = {Path()}
    for path in diverging:
        materialise.update(path.parents)

    for directory in sorted(materialise, key=lambda item: len(item.parts)):
        (root / directory).mkdir(parents=True, exist_ok=True)
        for entry in (OWN_CHECKOUT_ROOT / directory).iterdir():
            relative = directory / entry.name
            if relative in materialise or relative in diverging:
                continue
            (root / relative).symlink_to(entry)

    for path, content in diverging.items():
        if content is None:
            continue
        target = root / path
        target.write_text(content)
        if path.suffix == ".sh":
            target.chmod(0o755)

    assert (root / "lefthook.yml").is_file(), "the decoy must be accepted as a checkout"
    for path, content in diverging.items():
        if content is None:
            assert not (root / path).exists(), f"{path} must be absent from the decoy"
        else:
            assert (root / path).read_text() == content, f"{path} must hold the decoy's copy"
    return root


@pytest.mark.slow(
    reason="it runs the 13-test suite under test as a nested pytest session; "
    "the cost is that suite's, and sampling fewer of its tests would leave the "
    "override unchecked for the rest"
)
def test_the_sandbox_suite_ignores_the_repo_root_override(tmp_path: Path) -> None:
    """The defect: these suites read `scripts/sandbox.sh` through `REPO_ROOT`.

    With the override naming the decoy they drive its stub instead of this
    branch's script, and every assertion about the node refusal reads an empty
    stderr. That is exactly what the pre-gate criteria check reported for
    lg-carry-product-1383 twice, against a suite that is green in the worktree.
    """
    env = dict(os.environ)
    env["LOREGARDEN_REPO_ROOT"] = str(_decoy_checkout(tmp_path))

    suite = SUITE_OVER_A_BRANCH_OWNED_FILE
    result = subprocess.run(
        [sys.executable, "-m", "pytest", suite, "-q", "-p", "no:randomly"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(OWN_CHECKOUT_ROOT / "server"),
        timeout=900,
    )

    assert result.returncode == 0, (
        f"{suite} changes its answer when LOREGARDEN_REPO_ROOT names another checkout, "
        "so it reads that checkout's files instead of the ones this branch changed. "
        "Resolve the branch's own files from tests.repo_paths.OWN_CHECKOUT_ROOT.\n"
        f"{result.stdout[-4000:]}\n{result.stderr[-2000:]}"
    )


@pytest.mark.slow(
    reason="it runs three tests under a nested pytest session; the cost is theirs, "
    "and each covers a different way of reading the tree (text, pointer, census)"
)
def test_the_slug_suites_ignore_the_repo_root_override(tmp_path: Path) -> None:
    """The same defect, on the files lg-carry-product-2951 added.

    Three ways of reading the tree, one rule:

    - `test_workspace_create_slug.py:157` reads the boundary's source as TEXT to
      assert it calls `require_bare_segment` rather than re-deriving a pattern.
    - `test_invariants.py:119` resolves the new invariant's `prevented_by` and
      asserts the test module EXISTS.
    - `test_workspace_create_slug.py:176` rglobs the package for a writer
      CENSUS, to show one guard covers the class.

    With the override naming a checkout that predates this branch, all three ask
    their question of the wrong tree: the source has no validator, the test
    module is absent, and the census is taken over code the branch never
    changed. The third passes today only because that other checkout happens to
    carry the same single caller, which is not a property of this branch.
    """
    env = dict(os.environ)
    env["LOREGARDEN_REPO_ROOT"] = str(
        _decoy_checkout(
            tmp_path,
            {
                Path("server/loregarden/services/operations/workspace_operations.py"): (
                    STUB_BOUNDARY
                ),
                Path("server/tests/test_workspace_create_slug.py"): None,
            },
        )
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            *SUITES_OVER_BRANCH_OWNED_SOURCE,
            "-q",
            "-p",
            "no:randomly",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(OWN_CHECKOUT_ROOT / "server"),
        timeout=900,
    )

    assert result.returncode == 0, (
        "these tests change their answer when LOREGARDEN_REPO_ROOT names another "
        "checkout, so they assert about that checkout's files instead of the ones "
        "this branch added. The pre-gate criteria check runs with that variable "
        "naming the PRIMARY checkout, which is where it reported them failing. "
        "Resolve a branch-owned path from tests.repo_paths.OWN_CHECKOUT_ROOT.\n"
        f"{result.stdout[-4000:]}\n{result.stderr[-2000:]}"
    )


def _git_names(args: list[str], root: Path) -> list[str]:
    """`git diff --name-only` under `root`, or skip saying why."""
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    proc = subprocess.run(
        ["git", "diff", "--name-only", *args, "--", "server/tests"],
        cwd=str(root),
        capture_output=True,
        text=True,
        env=env,
    )
    if proc.returncode != 0:
        pytest.skip(f"cannot read this branch's changed tests: {proc.stderr.strip()}")
    return [line for line in proc.stdout.split() if line.endswith(".py")]


def _changed_test_modules(root: Path = OWN_CHECKOUT_ROOT) -> list[str]:
    """The test modules this branch changed, repo-relative.

    Committed and not yet committed both count. This test is a registry check, so it
    runs at pre-commit, where the module that breaks the rule is staged rather than
    committed; grading only `base...HEAD` there would pass the commit and leave the
    failure for CI's full suite nine minutes later, which is how the same assertion
    went red four times (lg-workflow-integrity-3552).
    """
    base = existing_base_ref(root)
    # branch-rule: a test module a branch adds must read the branch's own checkout, so the
    # modules a branch changed are the ones this rule grades; it holds for every branch.
    changed = _git_names([f"{base}...HEAD"], root) + _git_names(["HEAD"], root)
    return sorted(set(changed))


@pytest.fixture
def checkout_with_a_staged_test(tmp_path: Path) -> Path:
    """A checkout whose only change to `server/tests` is staged, never committed."""
    root = tmp_path / "checkout"
    (root / "server" / "tests").mkdir(parents=True)
    env = {
        **{k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")},
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, env=env)

    git("init", "--initial-branch", "main")
    (root / "server" / "tests" / "test_already_here.py").write_text("", encoding="utf-8")
    git("add", "-A")
    git("commit", "-m", "base", "--no-gpg-sign")
    (root / "server" / "tests" / "test_staged_only.py").write_text("", encoding="utf-8")
    git("add", "server/tests/test_staged_only.py")
    return root


def test_the_rule_grades_a_test_module_that_is_staged_but_not_yet_committed(
    checkout_with_a_staged_test: Path,
) -> None:
    """At pre-commit the module breaking this rule is in the index, not in a commit.

    This test runs as a registry check, so the offender it has to catch has just been
    staged — `base...HEAD` cannot see it. Grading the committed diff alone is why the
    same assertion went red in CI four times (lg-workflow-integrity-3552) on changes
    whose pre-commit run had passed.
    """
    graded = _changed_test_modules(checkout_with_a_staged_test)

    assert "server/tests/test_staged_only.py" in graded, graded


@pytest.mark.registry
def test_a_changed_test_module_resolves_its_own_checkout_not_the_override() -> None:
    """A test module this branch touched must not reach the tree through REPO_ROOT.

    `REPO_ROOT` follows `LOREGARDEN_REPO_ROOT`, and both the pre-gate criteria check
    and `stage_test_budget.py` (whose `scrubbed_git_env` drops only git's own
    variables) hand that override through to pytest naming the PRIMARY checkout
    while `cwd` is the ticket's worktree. A module this branch changed is asserting
    about something this branch changed, which exists only in this branch's tree, so
    following the override grades main's copy and the module goes red for a reason
    that cannot be reproduced in the worktree.
    """
    offenders: list[str] = []
    for rel in _changed_test_modules():
        path = OWN_CHECKOUT_ROOT / rel
        if not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        if re.search(r"\bREPO_ROOT\b", source) and "OWN_CHECKOUT_ROOT" not in source:
            offenders.append(rel)

    assert not offenders, (
        "test module(s) this branch changed resolve the tree through "
        "tests.repo_paths.REPO_ROOT, which honours LOREGARDEN_REPO_ROOT and so reads "
        "whichever checkout the gate names rather than the one holding this branch's "
        "change. Import OWN_CHECKOUT_ROOT and resolve branch-owned paths from it:\n  "
        + "\n  ".join(offenders)
    )
