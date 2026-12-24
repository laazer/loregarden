"""AC4's verdict run, as a test rather than a command someone types.

`lg-carry-product-3300` was filed by an audit whose whole point was that a gate
which exits 0 after examining nothing is indistinguishable from one that passed:
the shared scope helper read `worktree` as `git diff HEAD` and selected nothing
at every stage transition. AC4 as filed repeated that mistake — `--scope branch
--base main` on a clean tree selects no files and exits 0 having examined none —
so it was amended to the audit's own `--all` form over three named paths.

Two things make this run checkable where a pass line alone is not:

* the three paths are **positional**, which takes `filesToCheck`'s explicit-file
  branch, so the run does not depend on what the branch happens to touch;
* `--all` sets `added = null` ("every line counts"), so it does not depend on a
  fix having edited the flagged opening tags — all three sit a few lines above
  the attributes a fix naturally edits (`draggable` at :492 under the :487
  finding, `onClick` at :837 under the :833 one).

The gate prints no examined-file count, so naming the paths is what makes the
scope legible. It also emits no machine-readable rule ids — AC4's
`widget_state_not_exposed` / `keyboard_unreachable_or_pointer_only` are the
audit's own names for rules 6 and 7, and appear nowhere in the tree — so the
assertions below are written against the gate's actual message text for those
two rules, plus the three `file:line` anchors.

Read against ``OWN_CHECKOUT_ROOT`` rather than ``REPO_ROOT``: the three files
belong to *this branch*, and following ``LOREGARDEN_REPO_ROOT`` would grade a
different checkout's copies.
"""

import os
import subprocess
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.toolchain import NPM_CI, require_commands, require_path

_ROOT = OWN_CHECKOUT_ROOT
_GATE = _ROOT / ".lefthook" / "scripts" / "ts_ux_states_check.cjs"
_ESTREE = _ROOT / "client" / "node_modules" / "@typescript-eslint" / "typescript-estree"

# The three surfaces the ticket names, in the order AC4 names them.
NAMED_PATHS = (
    "client/src/components/InlineCodeDiffReview.tsx",
    "client/src/components/ParallelQueueVisualization.tsx",
    "client/src/components/studio/StudioChat.tsx",
)

# What rules 6 and 7 say when they fire. Substrings of the gate's own wording,
# short enough to survive a reword of the advice that follows them.
RULE_6 = "exposes none of aria-pressed, aria-expanded, aria-checked, aria-selected"
RULE_7_DRAG = "can be dragged but has no key handler"
RULE_7_DROP = "takes dropped data, and nothing in this file takes the same input another way"

# The tree the audit graded: the commit before #1393 carried the fix to all three
# files. A sha rather than a ref because the control is about a tree that no longer
# moves; CI checks out with `fetch-depth: 0`, so it is in the clone.
FILED_TREE = "5f1500c5b4248a7cb3ee1c382fca95c99e2a7a33"


@pytest.fixture(autouse=True)
def _toolchain() -> None:
    require_commands("node")
    require_path(_ESTREE, NPM_CI)


def _run() -> subprocess.CompletedProcess:
    # GIT_DIR/GIT_WORK_TREE beat cwd, and a run nested in a worktree's hook
    # inherits them pointing at the primary checkout.
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    return subprocess.run(
        ["node", str(_GATE), "--repo", str(_ROOT), "--all", *NAMED_PATHS],
        # Positional paths are resolved against cwd, not `--repo`: AC4's command
        # is written with `--repo "$PWD"` from the checkout root, and a run from
        # anywhere else refuses with "path(s) do not exist" rather than passing
        # vacuously. Pinned by running it the way the criterion states it.
        cwd=_ROOT,
        capture_output=True,
        text=True,
        env=env,
    )


def test_the_three_named_paths_exist() -> None:
    """A path typo would make the run examine nothing and exit 0 — a vacuous pass.

    Asserted separately so a renamed file is a failure of its own rather than
    silently turning the verdict below into the thing this ticket is about.
    """
    missing = [p for p in NAMED_PATHS if not (_ROOT / Path(p)).is_file()]
    assert missing == [], f"AC4 names paths that are not in the tree: {missing}"


def test_the_named_surfaces_report_no_state_or_keyboard_finding() -> None:
    """AC4: exit 0, with neither rule 6 nor rule 7 firing on the three files.

    Fails until the fix lands. The control that shows this command *can* fail is
    the same command at `main`, which exits 1 with exactly the three findings at
    :833, :487 and :654 — recorded by the test below.
    """
    result = _run()
    output = result.stderr + result.stdout

    assert RULE_6 not in output, output
    assert RULE_7_DRAG not in output, output
    assert RULE_7_DROP not in output, output
    assert result.returncode == 0, output


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env
    )


def test_the_same_command_at_the_filed_tree_exits_1_with_the_three_findings(
    tmp_path: Path,
) -> None:
    """AC4's named control: proof the command can fail.

    Without it, the verdict above is a pass line that cannot be told apart from
    a run that examined nothing — the exact failure the audit that filed this
    ticket was about. The three files as the audit found them are checked out
    into a throwaway repo (never into this tree, which the orchestrator commits
    whole) and graded by the same `--all` invocation.

    Pinned to ``FILED_TREE``, not to whatever the base ref holds now. Read
    against the base, this control asserted that *main still carried the bug*,
    so it passed only until the fix landed and then failed on every commit
    after it — which is what happened at ``c4b1bef747`` (#1393), the merge that
    carried the fix to all three files. A control is about a tree that is
    settled, and the filed tree is the only one that stays settled.
    """
    require_commands("git")
    repo = tmp_path / "at-main"
    (repo / "client" / "src").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main", ".")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")

    for relative in NAMED_PATHS:
        blob = subprocess.run(
            ["git", "show", f"{FILED_TREE}:{relative}"],
            cwd=_ROOT,
            capture_output=True,
            text=True,
            env={k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")},
        )
        assert blob.returncode == 0, blob.stderr
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(blob.stdout)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "main's copies of the three named surfaces")

    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    result = subprocess.run(
        ["node", str(_GATE), "--repo", str(repo), "--all", *NAMED_PATHS],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
    )
    output = result.stderr + result.stdout

    assert result.returncode == 1, output
    # One finding per named surface. By file and rule, never by line number: the copies
    # graded here come from whatever the base ref holds now, and a pinned line is a test
    # that fails on the next commit to main touching the file above the finding.
    for relative in NAMED_PATHS:
        assert f"{Path(relative).name}:" in output, output
    assert RULE_6 in output, output
    assert RULE_7_DRAG in output, output
    assert RULE_7_DROP in output, output
