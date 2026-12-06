"""The PreToolUse hook that runs the PR UX check before `gh pr create`.

Each test builds a real repository with the real check script and a branch
that touches a surface (or not), then feeds the hook the JSON Claude Code sends.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
from loregarden.services.git_subprocess import scrubbed_git_env
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.repo_templates import from_template

_ROOT = OWN_CHECKOUT_ROOT
_HOOK = _ROOT / ".claude" / "hooks" / "pr_ux_section_precheck.py"
_spec = importlib.util.spec_from_file_location("pr_ux_section_precheck", _HOOK)
hook = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hook)

FILLED = """## Summary
x

## User-facing surfaces
- **Question:** which tickets need me right now, and why?
- **Action:** each ticket links to its detail pane
- **Real data:** 138 findings on the sandbox; 53 on live tickets

## Verification
"""
BARE = "## Summary\nx\n"


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=scrubbed_git_env())


def _repo(tmp_path: Path, touched: str) -> Path:
    return from_template(
        tmp_path / "repo",
        "pr_ux_precheck-" + touched.replace("/", "_"),
        lambda repo: _build_repo(repo, touched),
    )


def _build_repo(repo: Path, touched: str) -> None:
    (repo / ".github" / "scripts").mkdir(parents=True)
    shutil.copy(
        _ROOT / ".github" / "scripts" / "pr_ux_section_check.py", repo / ".github" / "scripts"
    )
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.email", "t@example.com"], repo)
    _git(["config", "user.name", "T"], repo)
    _git(["add", "."], repo)
    _git(["commit", "-m", "init"], repo)
    _git(["switch", "-c", "feature"], repo)
    path = repo / touched
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n")
    _git(["add", "."], repo)
    _git(["commit", "-m", "change"], repo)


@pytest.fixture(name="ui_repo")
def ui_repo_fixture(tmp_path: Path) -> Path:
    return _repo(tmp_path, "client/src/pages/MemoryPage.tsx")


def _decide(command: str, cwd: Path):
    return hook.decide({"tool_input": {"command": command}, "cwd": str(cwd)})


def test_a_create_without_the_section_is_denied_with_the_checks_reason(ui_repo):
    decision, reason = _decide(f"gh pr create --title t --body '{BARE}'", ui_repo)
    assert decision == "deny"
    assert "no '## User-facing surfaces' section" in reason
    assert "client/src/pages/MemoryPage.tsx" in reason


def test_a_create_with_the_section_runs(ui_repo):
    (ui_repo / "body.md").write_text(FILLED)
    assert _decide("gh pr create --title t --body-file body.md", ui_repo) is None


def test_a_heredoc_body_is_read(ui_repo):
    command = f"gh pr create --title t --body-file - <<'EOF'\n{BARE}It's fine\nEOF"
    decision, _ = _decide(command, ui_repo)
    assert decision == "deny"
    assert _decide(f"gh pr create --title t --body-file - <<'EOF'\n{FILLED}\nEOF", ui_repo) is None


def test_a_cd_before_gh_decides_which_repository_is_checked(ui_repo, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    decision, _ = _decide(f"cd {ui_repo} && GH_TOKEN=x gh pr create --body '{BARE}'", elsewhere)
    assert decision == "deny"


def test_a_branch_with_no_surface_needs_no_section(tmp_path):
    repo = _repo(tmp_path, "server/loregarden/x.py")
    assert _decide(f"gh pr create --body '{BARE}'", repo) is None


def test_an_edit_that_sets_a_body_is_checked_and_one_that_does_not_is_left_alone(ui_repo):
    decision, _ = _decide(f"gh pr edit 506 --body '{BARE}'", ui_repo)
    assert decision == "deny"
    assert _decide("gh pr edit 506 --title 'New title'", ui_repo) is None


def test_an_unreadable_body_is_not_blocked_but_the_agent_is_told(ui_repo):
    for command in (
        "gh pr create --fill",
        'gh pr create --body "$(cat notes.md)"',
        "gh pr create --body-file missing.md",
    ):
        decision, message = _decide(command, ui_repo)
        assert decision is None, command
        assert "precheck did not run" in message


@pytest.mark.parametrize(
    "command",
    [
        "B={dir}/body.md; gh pr create --body-file $B",
        'B="{dir}/body.md" && gh pr create --body-file "$B"',
        "B='{dir}/body.md'\ngh pr create --body-file \"${{B}}\"",
        "D={dir}; B=$D/body.md; gh pr create -F $B",
        'D={dir}; gh pr create --body-file "$D/body.md"',
        "export B={dir}/body.md; gh pr create --body-file=$B",
        "gh pr create --body-file $PRECHECK_BODY",
    ],
)
def test_a_body_file_in_a_variable_is_read(ui_repo, tmp_path, command):
    body = tmp_path / "body.md"
    body.write_text(BARE)
    command = command.format(dir=tmp_path)
    with mock.patch.dict(os.environ, {"PRECHECK_BODY": str(body)}):
        decision, reason = _decide(command, ui_repo)
        assert decision == "deny"
        assert "would fail on this description" in reason
        body.write_text(FILLED)
        assert _decide(command, ui_repo) is None


@pytest.mark.parametrize(
    "command",
    [
        "gh pr create --body-file $NOT_SET_ANYWHERE",
        "B=$(mktemp); gh pr create --body-file $B",
        "B=`mktemp`; gh pr create --body-file $B",
        "B={dir}/body.md; B={dir}/other.md; gh pr create --body-file $B",
        "D=$(pwd); B=$D/body.md; gh pr create --body-file $B",
        'gh pr create --body-file "$(mktemp)"',
        "PRECHECK_BODY=$(mktemp); gh pr create --body-file $PRECHECK_BODY",
        "gh pr create --body-file $B; B={dir}/body.md",
        "gh pr edit 5 --body-file $NOT_SET_ANYWHERE",
    ],
)
def test_a_body_file_only_the_shell_can_name_is_refused(ui_repo, tmp_path, command):
    """It used to look for a file named `$B`, find none, and let the PR open unchecked."""
    (tmp_path / "body.md").write_text(FILLED)
    environment = {"PRECHECK_BODY": str(tmp_path / "body.md")}
    with mock.patch.dict(os.environ, environment):
        os.environ.pop("B", None)
        decision, reason = _decide(command.format(dir=tmp_path), ui_repo)
    assert decision == "deny"
    assert "literal path" in reason


def test_a_repository_without_the_check_is_not_refused_for_a_variable(tmp_path):
    repo = tmp_path / "other"
    repo.mkdir()
    _git(["init", "-b", "main"], repo)
    assert _decide("gh pr create --body-file $NOT_SET_ANYWHERE", repo) is None


def test_a_repository_without_the_check_is_ignored(tmp_path):
    repo = tmp_path / "other"
    repo.mkdir()
    _git(["init", "-b", "main"], repo)
    assert _decide(f"gh pr create --body '{BARE}'", repo) is None


def test_a_repository_without_the_check_gets_no_note_even_when_the_body_is_unreadable(tmp_path):
    """The plugin runs this hook in every repository; only one carrying the check hears from it."""
    repo = tmp_path / "other"
    repo.mkdir()
    _git(["init", "-b", "main"], repo)
    assert _decide("gh pr create --fill", repo) is None


def test_other_commands_are_ignored(ui_repo):
    assert _decide("gh pr view 506", ui_repo) is None
    assert _decide("git status", ui_repo) is None


def test_the_script_speaks_the_hook_protocol(ui_repo):
    """End to end, under the interpreter hooks actually get."""
    payload = json.dumps(
        {"tool_input": {"command": f"gh pr create --body '{BARE}'"}, "cwd": str(ui_repo)}
    )
    python = shutil.which("python3") or sys.executable
    out = subprocess.run(
        [python, str(_HOOK)], input=payload, capture_output=True, text=True, check=True
    )
    decision = json.loads(out.stdout)["hookSpecificOutput"]
    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"


# ---- the fix coverage check, run by the same hook ---------------------------

FIX_FILLED = """## Summary
x

## Fix coverage
- **Existing:** 0 rows: `select count(*) from tickets where block_kind is null` on live
- **Re-entry:** `every_block_is_settled` reports any block written around settle_block
- **Prevention:** server/tests/test_x.py::test_no_writer_skips_the_guard
- **Learning:** a block written outside settle_block is indistinguishable from a handled one
"""


#: A client Prevention, and the test file in the synthetic repo that it names.
FIX_JEST_FILE = "client/src/lib/__tests__/guard.test.ts"
FIX_JEST_TEST = f'{FIX_JEST_FILE}::"refuses a write with no owner"'


@pytest.fixture(name="fix_repo")
def fix_repo_fixture(tmp_path: Path) -> Path:
    repo = _repo(tmp_path, "server/tests/test_x.py")
    (repo / "server" / "tests" / "test_x.py").write_text(
        "def test_no_writer_skips_the_guard():\n    pass\n"
    )
    jest = repo / FIX_JEST_FILE
    jest.parent.mkdir(parents=True)
    jest.write_text('it("refuses a write with no owner", () => {});\n')
    # lg-carry-product-1384 AC12: the check script now imports a sibling, so the
    # sibling travels with it into the synthetic repository. The script resolves it
    # from its own `__file__`, never from `--root`, which the jest fixtures in
    # test_pr_fix_coverage_check.py pass as a tmp_path holding no scripts at all.
    for script in ("pr_fix_coverage_check.py", "fix_coverage_refs.py"):
        shutil.copy(_ROOT / ".github" / "scripts" / script, repo / ".github" / "scripts")
    registry = repo / "server" / "loregarden" / "services" / "invariant_registry.py"
    registry.parent.mkdir(parents=True)
    registry.write_text('X = Invariant(name="every_block_is_settled")\n')
    _git(["add", "."], repo)
    _git(["commit", "-m", "fix check"], repo)
    return repo


def test_a_fix_titled_create_without_fix_coverage_is_denied(fix_repo):
    decision, reason = _decide(f"gh pr create --title 'fix(x): y' --body '{BARE}'", fix_repo)
    assert decision == "deny"
    assert "'PR fix coverage'" in reason
    assert "no '## Fix coverage' section" in reason


def test_a_fix_titled_create_with_fix_coverage_runs(fix_repo):
    (fix_repo / "body.md").write_text(FIX_FILLED)
    assert _decide("gh pr create --title 'fix(x): y' --body-file body.md", fix_repo) is None


def test_a_feature_title_needs_no_fix_coverage(fix_repo):
    assert _decide(f"gh pr create --title 'feat: y' --body '{BARE}'", fix_repo) is None


def test_a_jest_prevention_present_in_the_repo_is_not_denied(fix_repo):
    """AC12 (lg-carry-product-1384): the hook still runs after the shared parser is
    extracted, and it accepts the client spelling the PR check already accepted."""
    (fix_repo / "body.md").write_text(
        FIX_FILLED.replace("server/tests/test_x.py::test_no_writer_skips_the_guard", FIX_JEST_TEST)
    )

    assert _decide("gh pr create --title 'fix(x): y' --body-file body.md", fix_repo) is None


def test_the_deny_message_names_both_accepted_prevention_spellings(fix_repo):
    """AC10: the hint read ``**Prevention:** (`path::test_name`)``, teaching only the
    python spelling, so an agent fixing a client bug was pointed at a value the PR
    check refuses."""
    (fix_repo / "body.md").write_text(
        FIX_FILLED.replace(
            "- **Prevention:** server/tests/test_x.py::test_no_writer_skips_the_guard\n", ""
        )
    )

    decision, reason = _decide("gh pr create --title 'fix(x): y' --body-file body.md", fix_repo)

    assert decision == "deny"
    assert "'PR fix coverage'" in reason
    assert ".py::" in reason, reason
    assert ".test.ts::" in reason, reason


# ---- a check module from a different checkout (AC13) ------------------------
#
# The hook is plugin-dispatched (`claude-plugin/hooks/hooks.json`), so the hook
# file and the repository's `.github/scripts/` are versioned independently. This
# ticket's own commit added two couplings to the check module: a sibling import and
# a `PREVENTION_SHAPE` attribute. Neither travels with the hook, and `main()` calls
# `decide()` unwrapped, so a skew took the whole precheck down -- the 'PR UX section'
# half included -- and let the command through unchecked.

#: The check as it shipped before the shared parser existed, i.e.
#: `870a70580^:.github/scripts/pr_fix_coverage_check.py`. Committed as a fixture
#: rather than resurrected with `git show` at test time: that commit stops being
#: reachable once this branch is squash-merged onto main and its objects are
#: collected, and a test that needs this branch's history starts erroring for a
#: reason that has nothing to do with the hook. What the skew needs is preserved
#: exactly -- it loads, its `problems(title, body, root)` signature still matches,
#: and it has no `PREVENTION_SHAPE`.
_CHECK_BEFORE_SHARING = Path(__file__).parent / "fixtures" / "pr_fix_coverage_check_pre_1384.py.txt"

#: A rendered surface, so the 'PR UX section' half has a finding of its own to
#: report. AC13's requirement is that it survives the fix-coverage half's failure,
#: which is unobservable on a branch where it found nothing.
_SKEW_SURFACE = "client/src/pages/SkewPage.tsx"

_TODAYS_CHECK = (_ROOT / ".github" / "scripts" / "pr_fix_coverage_check.py").read_text()

#: A check that fails in some way other than a missing sibling. It carries a
#: `PREVENTION_SHAPE` so the failure is reached whichever order the hook reads the
#: shape and calls `problems()` in.
_RAISING_CHECK = (
    'PREVENTION_SHAPE = "as `path/to/test_file.py` and its test"\n'
    "\n\n"
    "def problems(title, body, root):\n"
    '    raise RuntimeError("the check itself broke")\n'
)


@pytest.fixture(name="sibling_unreachable")
def sibling_unreachable_fixture(monkeypatch):
    """Close every route by which a skewed check could still reach the real sibling.

    There are two, and either one is enough for the missing-sibling skew to import
    cleanly, in which case there is no skew left to degrade from:

    - `services/fix_coverage.py` registers the real module under exactly the bare
      name `fix_coverage_refs`, and inside pytest that entry is already there;
    - `pr_fix_coverage_check.py` puts its own directory on `sys.path` when it loads,
      so any other test that loaded the real script leaves the real
      `.github/scripts/` importable for the rest of the process.

    Measured both ways: with neither route closed the check runs normally and the
    skew tests fail on the absent note rather than passing silently, so the harm is
    a confusing red rather than a false green. The two asserts below are still the
    cheaper report — they name the route that is open.
    """
    monkeypatch.delitem(sys.modules, "fix_coverage_refs", raising=False)
    scripts = os.path.join(".github", "scripts")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if not str(p).endswith(scripts)])
    assert "fix_coverage_refs" not in sys.modules
    assert not any(str(p).endswith(scripts) for p in sys.path)


def _skew_repo(tmp_path: Path, touched: str, check_source: str, *, sibling: bool = False) -> Path:
    repo = _repo(tmp_path, touched)
    scripts = repo / ".github" / "scripts"
    (scripts / "pr_fix_coverage_check.py").write_text(check_source)
    if sibling:
        shutil.copy(_ROOT / ".github" / "scripts" / "fix_coverage_refs.py", scripts)
    registry = repo / "server" / "loregarden" / "services" / "invariant_registry.py"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text('X = Invariant(name="every_block_is_settled")\n')
    _git(["add", "."], repo)
    _git(["commit", "-m", "skewed check"], repo)
    return repo


@pytest.fixture(name="repo_missing_the_sibling")
def repo_missing_the_sibling_fixture(tmp_path: Path, sibling_unreachable) -> Path:
    """Skew (a): today's check script with no `fix_coverage_refs.py` beside it.

    Its `from fix_coverage_refs import ...` then raises `ImportError`. Built in a
    fixture rather than in the test body so a broken build is an ERROR rather than a
    test that quietly proves nothing.
    """
    repo = _skew_repo(tmp_path, _SKEW_SURFACE, _TODAYS_CHECK)
    assert not (repo / ".github" / "scripts" / "fix_coverage_refs.py").exists()
    return repo


@pytest.fixture(name="repo_with_the_old_check")
def repo_with_the_old_check_fixture(tmp_path: Path, sibling_unreachable) -> Path:
    """Skew (b): the check as it shipped before this ticket.

    It loads, and its `problems(title, body, root)` signature still matches, so
    nothing raises on its own; it simply has no `PREVENTION_SHAPE`, which makes
    `vars(check).get(...)` `None`. Left implicit, that `None` reaches the deny
    message as the word `None`.
    """
    source = _CHECK_BEFORE_SHARING.read_text()
    assert "PREVENTION_SHAPE" not in source
    assert "def problems(title: str, body: str, root: Path)" in source
    return _skew_repo(tmp_path, _SKEW_SURFACE, source)


@pytest.fixture(name="repo_missing_the_sibling_with_no_surface")
def repo_missing_the_sibling_with_no_surface_fixture(tmp_path: Path, sibling_unreachable) -> Path:
    """Skew (a) on a branch the 'PR UX section' half has nothing to say about."""
    return _skew_repo(tmp_path, "server/loregarden/x.py", _TODAYS_CHECK)


#: A check whose module body fails, with something that is not an `ImportError`. The
#: guard is narrow by criterion, and only a failure at load time distinguishes a
#: narrow guard from `except Exception` around the same load.
_CHECK_BROKEN_ON_IMPORT = (
    'PREVENTION_SHAPE = "as `path/to/test_file.py` and its test"\n'
    'raise RuntimeError("the check script is broken")\n'
)


@pytest.fixture(name="repo_with_a_check_that_fails_on_import")
def repo_with_a_check_that_fails_on_import_fixture(tmp_path: Path, sibling_unreachable) -> Path:
    """A check that fails at load time in a way the criterion does not ask the hook
    to absorb."""
    return _skew_repo(tmp_path, _SKEW_SURFACE, _CHECK_BROKEN_ON_IMPORT)


@pytest.fixture(name="repo_with_a_raising_check")
def repo_with_a_raising_check_fixture(tmp_path: Path, sibling_unreachable) -> Path:
    """A check that fails in a way the criterion does not ask the hook to absorb."""
    return _skew_repo(tmp_path, _SKEW_SURFACE, _RAISING_CHECK)


def test_a_check_with_no_sibling_notes_it_and_the_ux_half_still_reports(repo_missing_the_sibling):
    """AC13 skew (a): the `ImportError` used to leave `decide()` uncaught, so the
    command ran with neither half checked."""
    command = f"gh pr create --title 'fix(x): y' --body '{BARE}'"

    decision, reason = _decide(command, repo_missing_the_sibling)

    assert decision == "deny"
    assert "precheck did not run" in reason, reason
    assert "fix_coverage_refs" in reason, reason
    assert "no '## User-facing surfaces' section" in reason, reason
    assert _SKEW_SURFACE in reason, reason


def test_a_check_with_no_prevention_shape_notes_the_attribute_and_the_ux_half_reports(
    repo_with_the_old_check,
):
    """AC13 skew (b): `check.PREVENTION_SHAPE` raised `AttributeError`, which no
    handler caught, so the whole precheck stopped on a check that loaded fine."""
    command = f"gh pr create --title 'fix(x): y' --body '{BARE}'"

    decision, reason = _decide(command, repo_with_the_old_check)

    assert decision == "deny"
    assert "precheck did not run" in reason, reason
    assert "PREVENTION_SHAPE" in reason, reason
    assert "pr_fix_coverage_check" in reason, reason
    assert "no '## User-facing surfaces' section" in reason, reason
    assert _SKEW_SURFACE in reason, reason


def test_a_skewed_check_still_leaves_a_note_when_there_is_nothing_to_deny(
    repo_missing_the_sibling_with_no_surface,
):
    """AC13: it degrades to a note, so the note is what is left when the UX half is
    silent. Swallowing the `ImportError` into an empty finding list would pass both
    tests above and tell nobody the check never ran."""
    command = f"gh pr create --title 'fix(x): y' --body '{BARE}'"

    decision, reason = _decide(command, repo_missing_the_sibling_with_no_surface)

    assert decision is None
    assert "precheck did not run" in reason, reason
    assert "fix_coverage_refs" in reason, reason


def test_a_check_that_fails_some_other_way_is_not_swallowed(repo_with_a_raising_check):
    """AC13 pins the guard at `ImportError` and nothing broader. `except Exception`
    around it would pass every test above while hiding every other way the check can
    fail -- which is the shape of defect this criterion exists to remove, not to add
    one level up."""
    command = f"gh pr create --title 'fix(x): y' --body '{BARE}'"

    with pytest.raises(RuntimeError, match="the check itself broke"):
        _decide(command, repo_with_a_raising_check)


def test_a_check_that_fails_on_import_for_another_reason_is_not_swallowed(
    repo_with_a_check_that_fails_on_import,
):
    """AC13 pins the guard at `ImportError` and nothing broader, and this is the only
    case that can tell the two apart: `except Exception` around the same load passes
    every other test in this section while turning any broken check script -- a
    syntax error, a failed module body, a missing third-party import -- into the same
    note that says a version skew. A hook that reports every failure as a skew
    reports none of them."""
    command = f"gh pr create --title 'fix(x): y' --body '{BARE}'"

    with pytest.raises(RuntimeError, match="the check script is broken"):
        _decide(command, repo_with_a_check_that_fails_on_import)


def test_a_sibling_the_repository_does_carry_is_still_used(tmp_path, sibling_unreachable):
    """The control for the three skews: with the sibling present and no other route to
    it, the fix-coverage half runs normally. Without this, a hook that noted a skew
    unconditionally would pass every test above."""
    repo = _skew_repo(tmp_path, "server/loregarden/x.py", _TODAYS_CHECK, sibling=True)

    decision, reason = _decide(f"gh pr create --title 'fix(x): y' --body '{BARE}'", repo)

    assert decision == "deny"
    assert "precheck did not run" not in reason, reason
    assert "no '## Fix coverage' section" in reason, reason


def test_the_hook_words_no_prevention_spelling_of_its_own():
    """AC13: three places each wording the accepted spellings is the defect this
    ticket exists to fix, so the hook carries no copy of them to fall back on -- not
    even for the skew where it cannot read the check's."""
    source = _HOOK.read_text()

    assert ".test.ts::" not in source
    assert ".py::" not in source


def test_the_hook_does_not_read_the_shape_as_a_bare_attribute():
    """AC13: a bare `check.PREVENTION_SHAPE` is the `AttributeError` that stopped the
    precheck, and `getattr` is refused by the `py-organization` gate outside tests."""
    source = _HOOK.read_text()

    assert ".PREVENTION_SHAPE" not in source
    assert "getattr(" not in source
