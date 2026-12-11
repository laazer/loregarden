"""Reading a threshold's live value out of the code, textually (AC7).

Four locator kinds, none importing. The resolver's whole job is to answer "what
does the code say right now", so every test here reads a real file: either one
written into `tmp_path` for the failure shapes, or this worktree for the four
kinds AC7 names.

A resolver that raises is worse than one that answers NO_CONSTANT, because a
raise on one row takes the whole audit with it and the audit's own failure mode
is reporting a zero that means "the scan died".
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.models.domain.threshold_enums import ResolutionOutcome
from loregarden.services.thresholds.resolve import resolve_locator, resolve_row
from tests.repo_paths import REPO_ROOT
from tests.threshold_fixtures import python_const, spec, write

REPO = Path(REPO_ROOT)


# --------------------------------------------------------------------------
# AC7 — one locator of each kind, against the live tree
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("locator", "expected"),
    [
        ("python:server/loregarden/skills/registry.py:SKILL_PROMPT_CAP", 3000),
        ("ts:.lefthook/scripts/ts_organization_check.cjs:MAX_FILE_LINES", 1200),
        ("sh:.lefthook/scripts/push-base.sh:LOREGARDEN_PUSH_TEST_FILES", 40),
        ("ts:client/src/index.css:--fs-micro", 11),
    ],
)
def test_one_locator_of_each_kind(locator: str, expected: int):
    resolved = resolve_locator(REPO, locator)
    assert resolved.outcome is ResolutionOutcome.RESOLVED, resolved.reason
    assert resolved.value == expected


def test_arithmetic_rhs_resolves():
    """`MAX_CAPTURE_BYTES = 10 * 1024 * 1024` must resolve.

    `ast.literal_eval` alone does not evaluate it, so a resolver written on
    `literal_eval` reports NO_CONSTANT here and the row looks like a drift
    finding on a tree that has not drifted.
    """
    resolved = resolve_locator(
        REPO, "python:server/loregarden/services/review_kit.py:MAX_CAPTURE_BYTES"
    )
    assert resolved.outcome is ResolutionOutcome.RESOLVED, resolved.reason
    assert resolved.value == 10 * 1024 * 1024


def test_function_local_ts_const_resolves():
    """AC7: a FUNCTION-LOCAL const, resolved textually where it is.

    `REPEATED` is declared inside `findUsabilityProblems`. Hoisting it is a
    `client/**` edit and out of scope, so the resolver must read it in place.
    """
    resolved = resolve_locator(REPO, "ts:client/src/lib/usabilityCheck.ts:REPEATED")
    assert resolved.outcome is ResolutionOutcome.RESOLVED, resolved.reason
    assert resolved.value == 12


def test_sh_resolves_both_the_default_and_the_assignment_form():
    """AC7 names both forms and both exist in `.lefthook/scripts/`."""
    default_form = resolve_locator(
        REPO, "sh:.lefthook/scripts/server-tests.sh:LOREGARDEN_PUSH_BUDGET_SECONDS"
    )
    assert default_form.outcome is ResolutionOutcome.RESOLVED, default_form.reason
    assert default_form.value == 300

    assignment_form = resolve_locator(
        REPO, "sh:.lefthook/scripts/capacity-run.sh:EXIT_QUEUE_STALLED"
    )
    assert assignment_form.outcome is ResolutionOutcome.RESOLVED, assignment_form.reason
    assert assignment_form.value == 75


def test_a_none_locator_is_unenforced_not_resolved():
    resolved = resolve_locator(REPO, "none:the Bash tool's ceiling is not ours")
    assert resolved.outcome is ResolutionOutcome.UNENFORCED
    assert resolved.value is None
    assert "Bash tool" in resolved.reason


# --------------------------------------------------------------------------
# Failure shapes — answered, never raised
# --------------------------------------------------------------------------


def test_unresolvable_rhs_is_no_constant_with_a_reason(tmp_path):
    for rhs in ("other_name", "compute(3)", 'f"{x}"', "[1, 2]", "None"):
        locator = python_const(tmp_path, "mod.py", "CAP", rhs)
        resolved = resolve_locator(tmp_path, locator)
        assert resolved.outcome is ResolutionOutcome.NO_CONSTANT, rhs
        assert resolved.reason.strip(), rhs
        assert resolved.value is None, rhs


def test_a_renamed_symbol_is_no_constant_not_an_exception(tmp_path):
    """AC2/AC7: 'could not read it' and 'it is not there' must not collapse into
    a pass, and neither may take the audit down with a traceback."""
    python_const(tmp_path, "mod.py", "NEW_NAME", "7")
    resolved = resolve_locator(tmp_path, "python:mod.py:OLD_NAME")
    assert resolved.outcome is ResolutionOutcome.NO_CONSTANT
    assert "OLD_NAME" in resolved.reason


def test_a_missing_file_is_no_constant_not_a_raise(tmp_path):
    resolved = resolve_locator(tmp_path, "python:never/written.py:CAP")
    assert resolved.outcome is ResolutionOutcome.NO_CONSTANT
    assert "never/written.py" in resolved.reason


def test_an_unparseable_python_file_is_no_constant_not_a_raise(tmp_path):
    write(tmp_path, "broken.py", "CAP = = 3\n")
    resolved = resolve_locator(tmp_path, "python:broken.py:CAP")
    assert resolved.outcome is ResolutionOutcome.NO_CONSTANT
    assert resolved.reason.strip()


def test_an_unknown_locator_kind_is_no_constant_not_a_raise(tmp_path):
    resolved = resolve_locator(tmp_path, "yaml:conf.yaml:CAP")
    assert resolved.outcome is ResolutionOutcome.NO_CONSTANT
    assert "yaml" in resolved.reason


def test_a_malformed_locator_is_no_constant_not_a_raise(tmp_path):
    for locator in ("", "python:", "python:mod.py", ":::"):
        resolved = resolve_locator(tmp_path, locator)
        assert resolved.outcome is ResolutionOutcome.NO_CONSTANT, locator


# --------------------------------------------------------------------------
# Break pass — the implementations that would pass everything above
# --------------------------------------------------------------------------


def test_a_comment_mentioning_the_symbol_does_not_resolve(tmp_path):
    """Weakness the spec names: a textual resolver that matched a COMMENT
    resolves to the wrong number and reports RESOLVED, so prose and constant
    agree on a value the code never had."""
    write(tmp_path, "mod.py", "# CAP = 9999 was the old ceiling\nCAP = 10\n")
    resolved = resolve_locator(tmp_path, "python:mod.py:CAP")
    assert resolved.outcome is ResolutionOutcome.RESOLVED
    assert resolved.value == 10

    write(tmp_path, "only_comment.py", "# CAP = 9999\n")
    comment_only = resolve_locator(tmp_path, "python:only_comment.py:CAP")
    assert comment_only.outcome is ResolutionOutcome.NO_CONSTANT

    write(tmp_path, "commented.cjs", "// const CAP = 9999;\nconst CAP = 11;\n")
    ts_resolved = resolve_locator(tmp_path, "ts:commented.cjs:CAP")
    assert ts_resolved.outcome is ResolutionOutcome.RESOLVED
    assert ts_resolved.value == 11


def test_a_symbol_prefix_is_not_the_symbol(tmp_path):
    """Weakness: an unanchored `SYMBOL` search matches `REPEATED_ITEMS` first and
    silently resolves the wrong constant."""
    write(tmp_path, "mod.py", "CAP_LIMIT = 99\nCAP = 12\n")
    assert resolve_locator(tmp_path, "python:mod.py:CAP").value == 12

    write(tmp_path, "mod.ts", "const REPEATED_ITEMS = 99;\nconst REPEATED = 12;\n")
    assert resolve_locator(tmp_path, "ts:mod.ts:REPEATED").value == 12

    write(tmp_path, "run.sh", 'A="${CAP_LIMIT:-99}"\nB="${CAP:-12}"\n')
    assert resolve_locator(tmp_path, "sh:run.sh:CAP").value == 12


def test_a_class_attribute_is_not_a_module_level_constant(tmp_path):
    """Weakness: `ast.walk` instead of the module body resolves the first
    assignment anywhere in the file, including one inside a class."""
    write(tmp_path, "mod.py", "class Old:\n    CAP = 1\n\n\nCAP = 2\n")
    assert resolve_locator(tmp_path, "python:mod.py:CAP").value == 2


def test_the_resolver_never_imports_the_module(tmp_path):
    """AC7: four locator kinds, 'all textual, NONE IMPORTING'.

    Weakness: an `importlib` resolver passes every value assertion above and
    then executes arbitrary module top-level code — importing
    `agents/mcp_context.py` drags the ORM and the MCP client in for a test about
    a number. A module whose import raises still has a readable constant.
    """
    write(tmp_path, "explodes.py", "CAP = 5\nraise RuntimeError('imported')\n")
    resolved = resolve_locator(tmp_path, "python:explodes.py:CAP")
    assert resolved.outcome is ResolutionOutcome.RESOLVED
    assert resolved.value == 5


def test_arithmetic_is_bounded_not_evaluated(tmp_path):
    """AC7 permits 'a bounded product/sum of int literals' and nothing else.

    Weakness: `eval` on the RHS passes `test_arithmetic_rhs_resolves` and also
    runs whatever else is there. A power, a division and a huge product are all
    NO_CONSTANT rather than a number.
    """
    for rhs in ("10 ** 3", "10 / 2", "2 ** 64", "int('12')", "1 << 10"):
        locator = python_const(tmp_path, "mod.py", "CAP", rhs)
        resolved = resolve_locator(tmp_path, locator)
        assert resolved.outcome is ResolutionOutcome.NO_CONSTANT, rhs


@pytest.mark.parametrize(
    ("rhs", "expected"),
    [("10 * 1024 * 1024", 10485760), ("60 * 30", 1800), ("3600 - 600", 3000), ("40 + 2", 42)],
)
def test_bounded_products_and_sums_resolve(tmp_path, rhs: str, expected: int):
    locator = python_const(tmp_path, "mod.py", "CAP", rhs)
    resolved = resolve_locator(tmp_path, locator)
    assert resolved.outcome is ResolutionOutcome.RESOLVED, resolved.reason
    assert resolved.value == expected


def test_unit_conversion_is_declared_not_inferred(tmp_path):
    """AC7: `10 MB` quoted against `10485760` matches THROUGH THE ROW'S DECLARED
    UNIT, and a quote in an undeclared unit is MISMATCHED.

    Weakness: a resolver that guesses the magnitude (try bytes, then KB, then
    MB until one matches) passes the `10 MB` case and then also matches `10` and
    `10240`, which is the opposite of what a drift check is for.
    """
    locator = python_const(tmp_path, "mod.py", "MAX_CAPTURE_BYTES", "10 * 1024 * 1024")
    declared = spec("MAX_CAPTURE_BYTES", locator, unit="MB", value_display="10 MB")
    resolved = resolve_row(tmp_path, declared)
    assert resolved.outcome is ResolutionOutcome.RESOLVED, resolved.reason
    assert resolved.value_in_unit == 10

    undeclared = spec("MAX_CAPTURE_BYTES", locator, unit="", value_display="10")
    assert resolve_row(tmp_path, undeclared).outcome is ResolutionOutcome.MISMATCHED


def test_resolution_is_deterministic(tmp_path):
    """Same tree, same answer: nothing here may depend on walk order or a cache
    warmed by an earlier row."""
    locator = python_const(tmp_path, "mod.py", "CAP", "7")
    first = resolve_locator(tmp_path, locator)
    second = resolve_locator(tmp_path, locator)
    assert (first.outcome, first.value) == (second.outcome, second.value)
