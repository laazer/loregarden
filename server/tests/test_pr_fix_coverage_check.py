"""The "PR fix coverage" check: a fix says how it covers the whole bad state."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

_ROOT = OWN_CHECKOUT_ROOT
_spec = importlib.util.spec_from_file_location(
    "pr_fix_coverage_check", _ROOT / ".github" / "scripts" / "pr_fix_coverage_check.py"
)
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

#: A test that exists in this checkout, and an invariant this checkout registers.
REAL_TEST = "server/tests/test_invariants.py::test_invariant_names_are_unique"
REAL_INVARIANT = "every_block_is_settled"


def _body(
    *,
    existing: str = "0 rows: `select count(*) from tickets where block_kind is null` on live",
    reentry: str = f"`{REAL_INVARIANT}` reports a block written around settle_block",
    prevention: str = REAL_TEST,
    learning: str = "a block written outside settle_block reads as handled when it was not",
) -> str:
    return (
        "## Summary\nx\n\n## Fix coverage\n"
        f"- **Existing:** {existing}\n- **Re-entry:** {reentry}\n"
        f"- **Prevention:** {prevention}\n- **Learning:** {learning}\n\n## Verification\n"
    )


def _problems(title: str, body: str) -> list[str]:
    return check.problems(title, body, _ROOT)


@pytest.mark.parametrize("title", ["fix: x", "fix(publish): x", "fix!: x", "Fix(db): x"])
def test_a_fix_title_needs_the_section(title):
    assert _problems(title, "## Summary\nx\n") != []


@pytest.mark.parametrize(
    "title", ["feat: x", "lg-x-1: a fix for y", "refactor: fix-ish", "fixup: x"]
)
def test_other_titles_need_no_section(title):
    assert _problems(title, "## Summary\nx\n") == []


def test_a_complete_section_passes():
    assert _problems("fix: x", _body()) == []


def test_a_present_section_is_checked_whatever_the_title():
    """Tree PRs are titled `<external_id>: <title>`; their section is still checked."""
    assert _problems("lg-x-1: y", _body(learning="<why>")) != []


def test_placeholders_fail():
    found = _problems("fix: x", _body(existing="<how>", learning="<why>"))
    assert len(found) == 2


def test_an_unregistered_invariant_fails():
    found = _problems("fix: x", _body(reentry="`no_such_invariant` catches it coming back"))
    assert any("not registered" in p for p in found)


def test_reentry_with_no_invariant_named_fails():
    found = _problems("fix: x", _body(reentry="the reconciler will notice it eventually"))
    assert any("names no invariant" in p for p in found)


def test_no_detector_with_a_reason_passes():
    reentry = "no detector: the state lives in git refs on the host, which nothing scans"
    assert _problems("fix: x", _body(reentry=reentry)) == []


def test_no_detector_without_a_reason_fails():
    assert _problems("fix: x", _body(reentry="no detector: n/a lol")) != []


def test_a_prevention_test_that_does_not_exist_fails():
    found = _problems("fix: x", _body(prevention="server/tests/test_invariants.py::test_nope"))
    assert any("does not exist" in p for p in found)


def test_prevention_that_names_no_test_fails():
    found = _problems("fix: x", _body(prevention="the new guard in run_completion covers it"))
    assert any("names no test" in p for p in found)


def test_the_waiver_passes_with_a_reason_and_fails_without():
    waived = "## Fix coverage\n- **Not a state bug:** a typo in a toast; nothing is persisted\n"
    assert _problems("fix: x", waived) == []
    assert _problems("fix: x", "## Fix coverage\n- **Not a state bug:** typo\n") != []


def test_a_tree_section_checks_each_ticket_block_alone():
    good = _body().split("## Fix coverage\n", 1)[1].split("\n\n## Verification", 1)[0]
    body = (
        "## Fix coverage\n\n#### lg-a-1: good\n" + good + "\n\n#### lg-b-2: bad\n"
        "- **Existing:** <how>\n"
    )
    found = _problems("lg-root-3: tree", body)
    assert found and all(p.startswith("lg-b-2: bad: ") for p in found)


def test_the_template_comment_is_not_an_answer():
    body = (
        "## Fix coverage\n<!-- - **Not a state bug:** a typo in a toast; nothing is persisted -->\n"
    )
    assert _problems("fix: x", body) != []


def test_the_registry_is_read_without_importing_it():
    assert REAL_INVARIANT in check.registered_invariants(_ROOT)


#: A jest test that exists in this checkout, named the way the check reads it.
REAL_JEST_TEST = (
    'client/src/lib/__tests__/usabilityCheck.test.ts::"passes a name with three short tags"'
)
_NO_DETECTOR = "no detector: the state lives in a browser store the server never sees"
_JEST_FILE = "client/src/__tests__/guard.test.ts"
_JEST_SOURCE = """
describe("guard", () => {
  it("refuses a write with no owner", () => {});
  test('keeps the "last" row', () => {});
  it(`holds a template name with no placeholders`, () => {});
  it.skip("is skipped for now", () => {});
  it.todo("is not written yet");
  it(`renders ${kind} rows`, () => {});
  it.each([1, 2])("handles %s", () => {});
});
"""


@pytest.fixture
def jest_root(tmp_path: Path) -> Path:
    file = tmp_path / _JEST_FILE
    file.parent.mkdir(parents=True)
    file.write_text(_JEST_SOURCE, encoding="utf-8")
    (file.parent / "plain.test.ts").write_text(
        'it("refuses a write", () => {});\n', encoding="utf-8"
    )
    (tmp_path / "client/src/lib").mkdir()
    (tmp_path / "client/src/lib/guard.test.ts").write_text(_JEST_SOURCE, encoding="utf-8")
    return tmp_path


def _jest_problems(root: Path, prevention: str) -> list[str]:
    return check.problems("fix: x", _body(reentry=_NO_DETECTOR, prevention=prevention), root)


def test_a_jest_test_in_this_checkout_passes():
    assert _problems("fix: x", _body(prevention=f"`{REAL_JEST_TEST}`")) == []


@pytest.mark.parametrize(
    "name",
    [
        "refuses a write with no owner",
        'keeps the \\"last\\" row',
        "holds a template name with no placeholders",
    ],
)
def test_a_literally_named_jest_test_passes(jest_root, name):
    assert _jest_problems(jest_root, f'{_JEST_FILE}::"{name}"') == []


def test_a_jest_file_with_no_such_test_fails(jest_root):
    found = _jest_problems(jest_root, 'client/src/__tests__/plain.test.ts::"refuses a writ"')
    assert any("does not exist" in p for p in found)


def test_a_jest_file_that_does_not_exist_fails(jest_root):
    found = _jest_problems(jest_root, 'client/src/__tests__/nope.test.ts::"refuses a write"')
    assert any("does not exist" in p for p in found)


@pytest.mark.parametrize("name", ["renders table rows", "renders ${kind} rows", "handles %s"])
def test_a_jest_test_named_at_runtime_cannot_be_verified(jest_root, name):
    found = _jest_problems(jest_root, f'{_JEST_FILE}::"{name}"')
    assert any("cannot be verified" in p for p in found)


def test_an_unverifiable_jest_test_fails_beside_one_that_exists(jest_root):
    prevention = f'{_JEST_FILE}::"refuses a write with no owner", {_JEST_FILE}::"handles %s"'
    assert any("cannot be verified" in p for p in _jest_problems(jest_root, prevention))


def test_a_jest_each_table_alone_cannot_be_verified(jest_root):
    file = jest_root / "client/src/__tests__/each.test.ts"
    file.write_text('it.each([1, 2])("handles %s", () => {});\n', encoding="utf-8")
    found = _jest_problems(jest_root, 'client/src/__tests__/each.test.ts::"handles 1"')
    assert any("cannot be verified" in p for p in found)


@pytest.mark.parametrize("name", ["is skipped for now", "is not written yet"])
def test_a_skipped_jest_test_fails(jest_root, name):
    assert any("skipped" in p for p in _jest_problems(jest_root, f'{_JEST_FILE}::"{name}"'))


def test_a_jest_file_jest_does_not_collect_fails(jest_root):
    reference = 'client/src/lib/guard.test.ts::"refuses a write with no owner"'
    found = _jest_problems(jest_root, reference)
    assert any("testMatch" in p for p in found)


def test_an_unquoted_jest_name_says_to_quote_it(jest_root):
    found = _jest_problems(jest_root, f"{_JEST_FILE}::refuses a write with no owner")
    assert any("without quoting" in p for p in found)


def test_a_jest_reference_does_not_need_the_test_prefix_or_a_def(jest_root):
    """The Python branch still wants a `def test_…`; a jest name is just its string."""
    found = _jest_problems(jest_root, "server/tests/test_invariants.py::refuses_a_write")
    assert any("names no test" in p for p in found)


def test_a_client_test_absent_from_this_checkout_is_rejected(tmp_path):
    """AC7/AC8 (lg-carry-product-1384): existence is the PR check's job alone.

    The record accepts this value, because at spec time the prevention test is planned
    and not yet written, so this case cannot go in `test_fix_coverage.py`'s `CASES` —
    that assertion is a record-rejects-iff-check-rejects biconditional a correct
    implementation would fail on it. It is asserted here, over the real checkout and
    over a root that is not it, so the rejection follows `--root` rather than cwd.
    """
    missing = 'client/src/lib/__tests__/no_such_file.test.ts::"no such test"'

    for root in (_ROOT, tmp_path):
        found = check.problems("fix: x", _body(reentry=_NO_DETECTOR, prevention=missing), root)
        assert any("does not exist in this checkout" in p for p in found), (root, found)
        assert any(missing.split("::")[0] in p for p in found), found


def test_a_label_written_with_a_period_is_the_same_field():
    """CLAUDE.md writes the four jobs as `**Existing.**`; the gate must read that spelling."""
    body = _body().replace(":**", ".**")
    assert ".**" in body
    assert _problems("fix: x", body) == []


# --------------------------------------------------------------------------------------
# lg-carry-product-3280: a field's value runs to the next field label, and every missing
# Prevention reference is reported.
#
# `_body()` interpolates its values, so a value beginning with "\n" writes a bare
# `- **Label:**` line with the answer in indented sub-bullets beneath it.
# --------------------------------------------------------------------------------------

#: Tests this checkout does not contain, for the false-green direction.
ABSENT_TEST = "server/tests/test_invariants.py::test_does_not_exist_at_all"
ALSO_ABSENT_TEST = "server/tests/test_invariants.py::test_also_absent"

#: The invariant PR #1340's second Re-entry bullet names, registered at
#: server/loregarden/services/landing_invariants.py:434 and imported by the registry.
REGISTERED_BY_PR_1340 = "deliveries_outside_the_pipeline_are_recorded"

#: PR #1340's Re-entry, verbatim: the answer is entirely in sub-bullets under a bare label.
#: The first bullet names an unregistered detector, the second a registered one, so the
#: field passes only when the parser reads past the first bullet.
PR_1340_REENTRY = """
  - Merge queue: no detector. The bad state was a question asked of GitHub, not a row; a held entry already surfaces through `merge_queue_stop_reasons`.
  - Deliveries: `deliveries_outside_the_pipeline_are_recorded` is registered in `invariant_registry` with `EXPECTED` re-entry, because work reaching the base without `land_ticket` is a normal path."""


def test_the_registry_still_holds_the_invariant_pr_1340_named():
    """Guards the fixture below: renaming it would make that test pass for the wrong reason."""
    assert REGISTERED_BY_PR_1340 in check.registered_invariants(_ROOT)


def test_a_sub_bulleted_reentry_is_read_from_every_bullet():
    """R1-AC1: PR #1340 was rejected on its first bullet; its answer was the second."""
    assert _problems("fix: x", _body(reentry=PR_1340_REENTRY)) == []


def test_length_only_fields_count_every_sub_bullet():
    """R1-AC2: `Existing` and `Learning` are length-checked, and the length is the whole value.

    Each first sub-bullet is under MIN_ANSWER on its own, so reading only the first line
    reports both fields as missing.
    """
    assert (
        _problems(
            "fix: x",
            _body(
                existing="\n  - none.\n  - zero rows on live: `select count(*) from blocks where kind is null`",
                learning="\n  - short.\n  - a block written outside settle_block reads as handled when it was not",
            ),
        )
        == []
    )


def test_a_value_is_not_truncated_at_a_bold_sub_bullet():
    """R1-AC3: the terminator is the closed set of field labels, not any bold label.

    A generic "stop at the next bold label" widening truncates this value at `**unit:**`,
    leaving it empty; stopping only at a real field label reads both bullets and reaches
    the absent test in the second.
    """
    prevention = f"\n  - **unit:** {REAL_TEST}\n  - **edge:** {ABSENT_TEST}"
    found = _problems("fix: x", _body(prevention=prevention))
    assert any("test_does_not_exist_at_all" in p for p in found), found


def test_the_waiver_terminates_the_field_before_it():
    """R1-AC4: `WAIVER` is in the terminator alternation, not only the four `FIELDS`.

    The waiver is the only reason this body passes — no other field is answered. If
    `Learning`'s value ran past it, the waiver would never be read as a field and the
    three remaining fields would be reported missing.
    """
    body = (
        "## Fix coverage\n"
        "- **Learning:** a label is not a row, so nothing is persisted\n"
        "- **not a state bug:** a typo in a toast; nothing is persisted\n"
    )
    assert _problems("fix: x", body) == []


def test_the_waiver_terminates_the_field_before_it_in_the_templates_own_case():
    """R1-AC4: the terminator alternation matches case-insensitively.

    `WAIVER` is spelled lower-case; the PR template writes `**Not a state bug:**`. Without
    IGNORECASE the template's own spelling is not a terminator and `Learning` swallows it.
    """
    body = (
        "## Fix coverage\n"
        "- **Learning:** a label is not a row, so nothing is persisted\n"
        "- **Not a state bug:** a typo in a toast; nothing is persisted\n"
    )
    assert _problems("fix: x", body) == []


def test_the_period_spelling_also_terminates_a_value():
    """Break: a terminator that accepts only `**Label:**` lets `**Existing.**` swallow the rest.

    CLAUDE.md writes the four jobs with periods, and `_FIELD` reads both spellings as a
    label; both must therefore also end the value before them.
    """
    body = _body(
        existing="\n  - none.\n  - zero rows on live: `select count(*) from blocks where kind is null`"
    ).replace(":**", ".**")
    assert ".**" in body
    assert _problems("fix: x", body) == []


def test_a_field_label_written_without_a_bullet_still_bounds_the_value():
    """Break: `_FIELD`'s bullet prefix is optional, so the terminator's must be too."""
    body = _body(
        existing="\n  - none.\n  - zero rows on live: `select count(*) from blocks where kind is null`"
    ).replace("- **", "**")
    assert _problems("fix: x", body) == []


def test_a_bold_field_name_inside_prose_does_not_terminate_the_value():
    """Break: the terminator must be anchored to a line start.

    An unanchored lookahead truncates this `Learning` at the `**Prevention:**` it mentions,
    leaving four characters and a spurious "missing or still the template placeholder".
    """
    learning = "the **Prevention:** field was read wrong, so this widens it"
    assert _problems("fix: x", _body(learning=learning)) == []


def test_an_indented_blank_field_does_not_swallow_the_next_field():
    """Break: the label marker's inter-token whitespace must be `[ \\t]`, never `\\s`.

    With `\\s` the run before the value group crosses the newline and the next line's
    indent, so the terminator's `^` can no longer match and an indented label whose own
    line is blank absorbs every field after it. The blank `Existing` is then not reported,
    and `Re-entry`, `Prevention` and `Learning` are reported missing instead.
    """
    body = (
        "## Fix coverage\n"
        "  - **Existing:**\n"
        "  - **Re-entry:** `every_block_is_settled` reports a block written around settle_block\n"
        f"  - **Prevention:** {REAL_TEST}\n"
        "  - **Learning:** a block written outside settle_block reads as handled\n"
    )
    found = _problems("fix: x", body)
    assert found == ["'Existing' is missing or still the template placeholder."], found


def test_every_missing_prevention_reference_is_named():
    """R2-AC1: the false green — a real test beside absent ones reported nothing.

    `_prevention_problems` only spoke when EVERY reference was missing, so one real
    reference silenced the rest.
    """
    prevention = f"\n  - **unit:** {REAL_TEST}\n  - **edge:** {ABSENT_TEST}\n  - **edge:** {ALSO_ABSENT_TEST}"
    found = _problems("fix: x", _body(prevention=prevention))
    assert found
    assert any("does not exist in this checkout" in p for p in found), found
    for absent in ("test_does_not_exist_at_all", "test_also_absent"):
        assert any(absent in p for p in found), (absent, found)
    assert not any("test_invariant_names_are_unique" in p for p in found), found


def test_a_mixed_prevention_on_one_line_is_rejected():
    """R2-AC2: the false green is the all-or-nothing rule, not the line split.

    Written on one line with no sub-bullets, so the widened parser cannot be what fixes
    it: this pins `_prevention_problems` independently of `_FIELD`.
    """
    prevention = f"{REAL_TEST}, server/tests/test_invariants.py::test_fake_one"
    found = _problems("fix: x", _body(prevention=prevention))
    assert any("test_fake_one" in p for p in found), found
    assert not any("test_invariant_names_are_unique" in p for p in found), found


def test_a_prevention_whose_references_all_exist_has_no_existence_problem():
    """R2-AC3: the stricter rule must not newly reject references that are all real."""
    assert _problems("fix: x", _body(prevention=f"{REAL_TEST}, `{REAL_JEST_TEST}`")) == []


def test_a_real_reference_beside_an_unverifiable_jest_one_says_nothing_about_existence(
    jest_root,
):
    """R2-AC3: the unverifiable problem is reported, and existence is not."""
    prevention = f'{_JEST_FILE}::"refuses a write with no owner", {_JEST_FILE}::"handles %s"'
    found = _jest_problems(jest_root, prevention)
    assert any("cannot be verified" in p for p in found), found
    assert not any("does not exist" in p for p in found), found


def test_a_missing_reference_and_an_unverifiable_one_are_both_reported(jest_root):
    """R2-r2: the missing-list message is returned WITH `unverifiable`, not instead of it.

    Returning only the missing list drops the jest problem, and a reference that is both
    absent and named at runtime would be judged on one half of the answer.
    `jest_root` is a synthetic tree, so the python reference is absent from it too.
    """
    prevention = f'\n  - **unit:** {ABSENT_TEST}\n  - **edge:** {_JEST_FILE}::"handles %s"'
    found = _jest_problems(jest_root, prevention)
    assert any("does not exist in this checkout" in p for p in found), found
    assert any("cannot be verified" in p for p in found), found


def test_a_mixed_reentry_list_passes_when_one_name_is_registered():
    """R3-AC1: `_reentry_problem` is unchanged — it fails only when EVERY name is unknown."""
    reentry = f"\n  - `no_such_thing_at_all` is not registered\n  - `{REAL_INVARIANT}` is"
    assert _problems("fix: x", _body(reentry=reentry)) == []


def test_a_sub_bulleted_reentry_naming_only_unregistered_names_still_fails():
    """R3-AC1: widening the value must not weaken the rule over it."""
    reentry = "\n  - `no_such_thing_at_all` is not registered\n  - `nor_is_this_one` either"
    found = _problems("fix: x", _body(reentry=reentry))
    assert any("not registered in" in p for p in found), found
