"""CI runs the hook jobs, not a second copy of them.

`ci.yml` used to be a second job list: `server-lint` re-ran ruff by hand, the
`client` job re-ran lint and `tsc -b`, and `gates` called `workspace-gates.sh`
directly. Two lists answering one question drift, and the drift is invisible
until a gate stops running somewhere.

So the diff-scoped surface has one list — the hook jobs — and CI invokes it
(C7). The whole-tree checks are *not* that surface and deliberately stay as
their own steps; each has to say which whole-tree question it answers, because
`ci.yml:337-341` records what diff-only grading cost on main: #595 grew
`enums.py` past the cap because a diff-scoped gate was the only thing watching
(C8).

What makes this provable rather than claimed: `--fail-on-changes` means the run
*observes* that CI's working tree is unmodified instead of asserting it.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml
from loregarden.testing.lefthook_config import hook_jobs
from tests.repo_paths import REPO_ROOT

# A registry check: runs on pre-commit (.lefthook/scripts/registry-checks.sh).
pytestmark = pytest.mark.registry


CI = REPO_ROOT / ".github" / "workflows" / "ci.yml"
LEFTHOOK = REPO_ROOT / "lefthook.yml"
SCRIPTS = REPO_ROOT / ".lefthook" / "scripts"

#: Every flag the criterion names, each for its own reason:
#: `--files-from-stdin` feeds the PR's diff, `--no-auto-install` keeps the run
#: from writing .git/hooks on the runner, `--no-stage-fixed` keeps a fix-capable
#: job from staging into CI's tree, and `--fail-on-changes` turns "CI's tree is
#: unmodified" from an assertion into an observation.
REQUIRED_FLAGS = (
    "--files-from-stdin",
    "--no-auto-install",
    "--no-stage-fixed",
    "--fail-on-changes",
)

#: The whole-tree steps that stay, and the question each answers (C8). A
#: diff-scoped run cannot answer any of them: the breakage is in a file the pull
#: request did not touch.
WHOLE_TREE_STEPS = (
    "ruff check .",
    "ruff format --check .",
    "npm run lint",
    "npx tsc -b",
    "ts_unreachable_check.cjs",
)


def _steps() -> list[dict]:
    config = yaml.safe_load(CI.read_text(encoding="utf-8"))
    return [step for job in config["jobs"].values() for step in (job.get("steps") or [])]


def _step_text(step: dict) -> str:
    return str(step.get("run", ""))


def _lefthook_steps() -> list[dict]:
    return [step for step in _steps() if "lefthook run" in _step_text(step)]


def _gate_scripts() -> list[str]:
    listed = subprocess.run(
        ["bash", str(SCRIPTS / "workspace-gates.sh"), "--list"],
        capture_output=True,
        text=True,
        check=True,
    )
    return listed.stdout.split()


def _ci_only_hook() -> str:
    config = yaml.safe_load(LEFTHOOK.read_text(encoding="utf-8"))
    git_hooks = {
        "pre-commit",
        "pre-push",
        "commit-msg",
        "post-merge",
        "post-checkout",
        "post-rewrite",
    }
    hooks = [
        name
        for name, section in config.items()
        if isinstance(section, dict)
        and ("commands" in section or "jobs" in section)
        and name not in git_hooks
    ]
    assert len(hooks) == 1, hooks
    return hooks[0]


def _comment_above(needle: str, path: Path = CI) -> str:
    """The comment block above the step whose `run:` holds ``needle``."""
    lines = path.read_text(encoding="utf-8").splitlines()
    index = next(i for i, line in enumerate(lines) if needle in line)
    while index > 0 and not lines[index].lstrip().startswith("- "):
        index -= 1
    comment = []
    for line in reversed(lines[:index]):
        if not line.strip().startswith("#"):
            break
        comment.append(line)
    return "\n".join(reversed(comment))


# --------------------------------------------------------------------------- #
# C7a — CI invokes the hook, and proves its own tree is unmodified
# --------------------------------------------------------------------------- #


def test_exactly_one_ci_step_invokes_the_hook():
    """C7a. Two invocations would be the second job list under another name."""
    assert len(_lefthook_steps()) == 1, [_step_text(step) for step in _lefthook_steps()]


def test_the_step_invokes_the_ci_only_hook_by_name():
    """C7a. Cross-checked against lefthook.yml, not against a hardcoded name."""
    (step,) = _lefthook_steps()

    assert f"lefthook run {_ci_only_hook()}" in _step_text(step), _step_text(step)


@pytest.mark.parametrize("flag", REQUIRED_FLAGS)
def test_the_invocation_carries_every_flag_the_run_depends_on(flag):
    """C7a. Each flag separately: one missing is a different silent failure."""
    (step,) = _lefthook_steps()

    assert flag in _step_text(step), _step_text(step)


def test_the_run_is_in_check_only_mode():
    """C7a. Without it a fix-capable job rewrites files on the runner."""
    (step,) = _lefthook_steps()
    env = {str(k): str(v) for k, v in (step.get("env") or {}).items()}

    assert env.get("LEFTHOOK_CHECK_ONLY") == "1" or "LEFTHOOK_CHECK_ONLY=1" in _step_text(step)


def test_the_run_is_fed_the_pull_requests_own_changed_files():
    """C7a. `--files-from-stdin` with nothing piped in grades nothing and exits 0.

    The whole hazard of a stdin-fed run: an empty stdin is a green run over zero
    files, which reads exactly like a passing gate.
    """
    (step,) = _lefthook_steps()
    text = _step_text(step)
    env = {str(k): str(v) for k, v in (step.get("env") or {}).items()}

    assert "diff" in text and "--name-only" in text, text
    assert "|" in text, f"nothing is piped into --files-from-stdin: {text}"
    # Against the pull request's own base, not against main or HEAD~1.
    assert "github.base_ref" in text or "github.base_ref" in " ".join(env.values()), text


def test_the_pull_requests_files_are_fed_nul_separated():
    """C7a. Observed: lefthook does not strip a trailing newline.

    Fed line-separated paths, `--files-from-stdin` handed the gates
    `"<path>\n"`, which matches no gate's language filter, so every gate
    examined nothing and the job was green over the whole pull request in 0.05s.
    `git diff -z` is what makes the run grade anything at all.
    """
    (step,) = _lefthook_steps()
    text = _step_text(step)
    diff = next(line for line in text.splitlines() if "--name-only" in line)

    assert " -z" in diff, diff


def test_the_hook_job_grades_the_branchs_lines_and_ci_names_the_base():
    """C7a. The other way this run is green over nothing.

    A gate grades the *changed lines* of the files it is handed, and on a runner
    `actions/checkout` leaves the index matching HEAD — so the default (staged)
    scope resolves to zero lines and every gate passes. The hook job has to name
    the scope, and the step has to supply the base it is measured from.
    """
    (job,) = hook_jobs(LEFTHOOK, _ci_only_hook()).values()
    (step,) = _lefthook_steps()
    env = {str(k): str(v) for k, v in (step.get("env") or {}).items()}

    assert "--scope branch" in job["run"], job["run"]
    named = re.findall(r'--base "\$(\w+)"', job["run"])
    assert named, job["run"]
    assert "github.base_ref" in env.get(named[0], ""), (named, env)


# --------------------------------------------------------------------------- #
# C7b — the duplicated steps are gone
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("gate", _gate_scripts())
def test_no_gate_is_run_by_both_ci_and_a_hook_for_the_same_question(gate):
    """C7b. CI reaches the diff-scoped gates through the hook, or not at all.

    Read from what the steps *run*, not from the file's text: ci.yml:114 names
    `ts_organization_check.cjs` in a comment about which server test drives it,
    and a comment is not a second answer to the same question.
    """
    running = [_step_text(step) for step in _steps() if gate in _step_text(step)]

    assert running == [], (
        f"{gate} is run by a ci.yml step as well as by a hook job; the hook is the one list"
    )


def test_ci_no_longer_calls_the_dispatcher_itself():
    """C7b. The duplicated diff-scoped step the hook replaces is deleted."""
    direct = [
        _step_text(step)
        for step in _steps()
        if "workspace-gates.sh" in _step_text(step) and "lefthook run" not in _step_text(step)
    ]

    assert direct == [], direct


def test_the_gate_list_is_not_empty():
    """C7b. The parametrized check above says nothing if the list is empty."""
    assert len(_gate_scripts()) >= 7


# --------------------------------------------------------------------------- #
# C8 — the whole-tree steps say why they are not diff-scoped
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("command", WHOLE_TREE_STEPS)
def test_every_whole_tree_step_names_the_question_it_answers(command):
    """C8. A deliberate departure from AC4's literal wording, labelled as one.

    Each must say it grades the whole tree and cite #595 — the regression that
    is the reason these steps are not folded into the diff-scoped hook run.
    """
    comment = _comment_above(command)

    assert comment, f"{command} carries no comment saying why it is not diff-scoped"
    assert "whole tree" in comment or "whole-tree" in comment, comment
    assert "#595" in comment, comment


@pytest.mark.parametrize("command", WHOLE_TREE_STEPS)
def test_every_whole_tree_step_is_still_there(command):
    """C8. A criterion met by deleting the coverage would be met falsely."""
    assert command in CI.read_text(encoding="utf-8")


def test_the_unreachable_check_still_grades_the_branch():
    """C8. What strands a module is usually an import removed somewhere else."""
    text = CI.read_text(encoding="utf-8")
    line = next(line for line in text.splitlines() if "ts_unreachable_check.cjs" in line)

    assert "--scope branch" in line, line
