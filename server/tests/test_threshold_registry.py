"""The two closed vocabularies and the threshold registry (lg-code-knowledge-1354).

AC4 (the third value), AC6 (provenance per row), AC7 (locators, not values),
AC8 (change clause / rerun) and AC9 (what it cannot see).

Written before the implementation. Every test here asserts a property of the
registry data or of the vocabularies, never an interaction, so a row added later
is covered without touching this file.

Break-pass notes are on the tests that exist only to kill a specific wrong
implementation; each names the weakness in its own docstring.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

import pytest
from loregarden.models.domain.threshold_enums import ProvenanceKind, ResolutionOutcome
from loregarden.services.thresholds.registry import (
    _LOCATOR_KINDS,
    THRESHOLDS,
    ThresholdSpec,
    threshold_by_key,
)
from loregarden.services.thresholds.resolve import resolve_row
from pydantic import ValidationError
from tests.repo_paths import OWN_CHECKOUT_ROOT

#: The first-pass locator-bearing set, measured by the spec stage (assumption A5)
#: against this worktree. A registry that shipped three rows satisfies every
#: "every row carries X" test in this module; this is what makes that fail.
MEASURED_FIRST_PASS_KEYS = (
    "SKILL_PROMPT_CAP",
    "CONTROL_PLANE_MODULE_CAP",
    "MEMORY_PROTOCOL_MODULE_CAP",
    "EX_UNAVAILABLE",
    "EXIT_QUEUE_STALLED",
    "LOREGARDEN_PUSH_TEST_FILES",
    "LOREGARDEN_PUSH_BUDGET_SECONDS",
    "LOREGARDEN_TEST_WALL_LIMIT_SECONDS",
    "MAX_FILE_LINES",
    "REPEATED",
    "LONG_LIST",
    "TABULAR_ITEMS",
    "TABULAR_FIELDS",
    "FS_MICRO",
    "FS_SMALL",
    "FS_BODY",
    "FS_LEAD",
    "FS_TITLE",
    "FS_DISPLAY",
    "UI_DURATION_CEILING_MS",
    "MAX_REWORK_REROUTES",
    "MAX_SCREENSHOTS",
    "MAX_CAPTURE_BYTES",
    "MAX_VIDEO_BYTES",
)

#: Strings that read as "there is nothing here" and must never stand in for a
#: required clause. AC9 is explicit that a dash is not an answer.
_EMPTY_SIGNIFIERS = frozenset({"", "-", "--", "—", "–", ".", "n/a", "na", "tbd", "none", "todo"})

#: Every locator kind that names code to read. `toml:` joined them for the
#: suite's per-test ceiling (lg-carry-product-3289 R7); a kind missing from this
#: tuple is silently dropped from `test_every_code_locator_resolves_against_the_live_tree`,
#: so the row that needed the new kind is the one row nothing resolves.
#: `test_this_tuple_covers_every_kind_the_registry_accepts` holds it to the registry.
_CODE_LOCATOR_PREFIXES = ("python:", "ts:", "sh:", "toml:")


def _is_code_locator(spec: ThresholdSpec) -> bool:
    return spec.locator.startswith(_CODE_LOCATOR_PREFIXES)


def _blank(value: str) -> bool:
    return value.strip().lower() in _EMPTY_SIGNIFIERS


def _valid_spec(**overrides: object) -> dict[str, object]:
    """A row that constructs, so a validator test varies exactly one field."""
    base: dict[str, object] = {
        "key": "SKILL_PROMPT_CAP",
        "locator": "python:server/loregarden/skills/registry.py:SKILL_PROMPT_CAP",
        "unit": "chars",
        "value_display": "3000",
        "provenance_kind": ProvenanceKind.REASONED,
        "reason": "A role is identity, not a document.",
        "where_the_constant_lives": "server/loregarden/skills/registry.py:SKILL_PROMPT_CAP",
        "change_condition": "Raise it only when a skill body is genuinely longer than this.",
        "rerun_after": "server/tests/test_threshold_docs.py::test_generated_block_is_current",
        "cannot_see": "Whether the kept 3000 chars are the useful ones.",
    }
    base.update(overrides)
    return base


# --------------------------------------------------------------------------
# AC4 — 'not evaluated' is a third value in two closed vocabularies
# --------------------------------------------------------------------------


def test_both_vocabularies_carry_not_evaluated():
    assert "NOT_EVALUATED" in ProvenanceKind.__members__
    assert "NOT_EVALUATED" in ResolutionOutcome.__members__


def test_both_vocabularies_are_str_enums_with_their_declared_members():
    """Weakness: a plain class of string constants passes a membership check.

    AC4 says *closed vocabularies*, and `py-organization` exists to stop the
    stringly-typed alternative, so the type itself is part of the contract.
    """
    assert issubclass(ProvenanceKind, StrEnum)
    assert issubclass(ResolutionOutcome, StrEnum)
    assert {m.name for m in ProvenanceKind} == {
        "EXTERNAL_SOURCE",
        "MEASURED",
        "REASONED",
        "NOT_EVALUATED",
    }
    assert {m.name for m in ResolutionOutcome} == {
        "RESOLVED",
        "MISMATCHED",
        "NO_CONSTANT",
        "UNENFORCED",
        "NOT_EVALUATED",
    }


@pytest.mark.parametrize("vocabulary", [ProvenanceKind, ResolutionOutcome])
def test_no_outcome_member_is_falsy_or_a_bool(vocabulary: type[StrEnum]):
    """AC4: no member is a bool or falsy.

    `if outcome:` must never be the same question as "did the check pass", which
    is how a 'not evaluated' that is `""` or `0` becomes an 'evaluated and false'.
    """
    for member in vocabulary:
        assert not isinstance(member.value, bool), member.name
        assert bool(member) is True, member.name
        assert bool(member.value) is True, member.name
        assert member.value.strip().lower() not in {
            "",
            "0",
            "false",
            "none",
            "null",
            "no",
            "off",
        }, member.name
    values = [m.value for m in vocabulary]
    assert len(set(values)) == len(values), f"aliased members collapse the vocabulary: {values}"


@pytest.mark.parametrize("vocabulary", [ProvenanceKind, ResolutionOutcome])
def test_every_member_docstrings_its_remedy(vocabulary: type[StrEnum]):
    """AC4: every member states its remedy, and no two remedies are the same.

    Weakness this kills: one shared remedy string on every member passes a
    "non-empty" check and passes the NOT_EVALUATED-vs-RESOLVED comparison as
    soon as that single pair is special-cased. Pairwise distinctness is the
    property AC4 actually wants — five dispositions with five remedies.
    """
    remedies = {member: member.remedy for member in vocabulary}
    assert all(not _blank(text) for text in remedies.values()), remedies
    assert len(set(remedies.values())) == len(remedies), remedies


def test_the_not_evaluated_and_resolved_remedies_differ_textually():
    """AC4's own sentence: 'the check has not run' and 'the check ran and found
    nothing wrong' are different facts with different remedies."""
    assert (
        ResolutionOutcome.NOT_EVALUATED.remedy.strip() != ResolutionOutcome.RESOLVED.remedy.strip()
    )


# --------------------------------------------------------------------------
# AC6 — provenance in the same row as the value
# --------------------------------------------------------------------------


def test_every_provenance_kind_enforces_its_required_field():
    with pytest.raises(ValidationError):
        ThresholdSpec(
            **_valid_spec(provenance_kind=ProvenanceKind.EXTERNAL_SOURCE, source_url="", reason="")
        )
    with pytest.raises(ValidationError):
        ThresholdSpec(**_valid_spec(provenance_kind=ProvenanceKind.REASONED, reason=""))
    # NOT_EVALUATED requires neither, which is the point of it.
    row = ThresholdSpec(
        **_valid_spec(provenance_kind=ProvenanceKind.NOT_EVALUATED, reason="", source_url="")
    )
    assert row.provenance_kind is ProvenanceKind.NOT_EVALUATED


def test_a_whitespace_only_required_field_is_refused():
    """Weakness: a validator written as `if value is None` admits `"   "`.

    A row carrying a whitespace reason renders an empty provenance cell, which
    AC12 clause (h) says reads as 'no provenance needed' and silently undoes AC4.
    """
    with pytest.raises(ValidationError):
        ThresholdSpec(**_valid_spec(provenance_kind=ProvenanceKind.REASONED, reason="   "))
    with pytest.raises(ValidationError):
        ThresholdSpec(
            **_valid_spec(
                provenance_kind=ProvenanceKind.EXTERNAL_SOURCE, source_url="  ", reason=""
            )
        )


def test_an_external_source_url_must_be_a_url_not_a_sentence():
    """Weakness: `source_url="see the docs"` satisfies a non-empty check and
    publishes a citation nobody can follow, which is the fabricated-reason
    failure AC6 names as the one outcome worse than the honest third value."""
    with pytest.raises(ValidationError):
        ThresholdSpec(
            **_valid_spec(
                provenance_kind=ProvenanceKind.EXTERNAL_SOURCE,
                source_url="see the Claude Code docs",
                reason="",
            )
        )


def test_every_row_carries_its_provenance_required_field():
    for spec in THRESHOLDS:
        if spec.provenance_kind is ProvenanceKind.EXTERNAL_SOURCE:
            assert not _blank(spec.source_url), spec.key
        if spec.provenance_kind is ProvenanceKind.REASONED:
            assert not _blank(spec.reason), spec.key


# --------------------------------------------------------------------------
# AC8 / AC9 — the change clause, the rerun, and what it cannot see
# --------------------------------------------------------------------------


def test_every_row_carries_change_condition_rerun_after_and_cannot_see():
    missing: list[str] = []
    for spec in THRESHOLDS:
        for field in ("change_condition", "rerun_after", "cannot_see"):
            if _blank(getattr(spec, field)):
                missing.append(f"{spec.key}.{field}")
    assert missing == [], f"rows whose required clause is blank or a dash: {missing}"


def test_unenforced_rows_carry_the_three_clauses_too():
    """AC8 says 'EVERY row, UNENFORCED rows included'.

    Weakness: exempting the rows with no constant is the obvious shortcut, and
    those are exactly the rows a reader most needs the clause on.
    """
    unenforced = [spec for spec in THRESHOLDS if spec.locator.startswith("none:")]
    assert unenforced, "the measured tree holds four UNENFORCED rows; none are registered"
    for spec in unenforced:
        assert not _blank(spec.change_condition), spec.key
        assert not _blank(spec.rerun_after), spec.key
        assert not _blank(spec.cannot_see), spec.key


def test_every_rerun_after_names_a_test_id_shaped_value():
    """AC8's `rerun_after` is 'what must be re-run', and AC10 is the ticket's own
    rule that a generated value is named beside the test that fails when it is
    stale. A rerun clause that names no runnable thing is prose."""
    for spec in THRESHOLDS:
        assert "::" in spec.rerun_after or spec.rerun_after.strip().startswith(
            ("python ", "task ", "npm ", "uv ", "./")
        ), f"{spec.key}: rerun_after names nothing runnable: {spec.rerun_after!r}"


# --------------------------------------------------------------------------
# AC7 — locators, not values
# --------------------------------------------------------------------------


def test_every_row_names_where_its_constant_lives():
    for spec in THRESHOLDS:
        assert not _blank(spec.where_the_constant_lives), spec.key
        if not _is_code_locator(spec):
            continue
        _, path, symbol = spec.locator.split(":", 2)
        assert path in spec.where_the_constant_lives, (spec.key, spec.where_the_constant_lives)
        assert symbol in spec.where_the_constant_lives, (spec.key, spec.where_the_constant_lives)


def test_no_row_holds_a_value_only_a_locator():
    """AC7: the registry holds LOCATORS, NOT VALUES.

    Weakness: a `value: int` field beside the locator makes the row a second
    copy of the number, which is the drift this whole ticket exists to prevent.
    `value_display` is the quoted form a document uses, not the authority.
    """
    forbidden = {"value", "live_value", "current_value", "number", "amount"}
    assert forbidden.isdisjoint(ThresholdSpec.model_fields), ThresholdSpec.model_fields.keys()


def test_no_row_holds_a_list_of_values():
    """AC7: one row per number. A range is permitted only on an UNENFORCED row."""
    for spec in THRESHOLDS:
        if spec.locator.startswith("none:"):
            continue
        digits = [part for part in spec.value_display.replace(",", "").split() if part.isdigit()]
        assert len(digits) <= 1, f"{spec.key} displays more than one number: {spec.value_display}"
        assert not any(sep in spec.value_display for sep in ("–", "..", ", ")), (
            f"{spec.key} displays a range or a list: {spec.value_display}"
        )


def test_one_row_per_number_for_the_two_sets_that_invite_collapsing():
    """AC7 names both by hand: six font-scale tokens are six rows and the four
    `usabilityCheck.ts` thresholds are four rows.

    Weakness: a single `FONT_SCALE` row holding six numbers satisfies every
    other test in this module.
    """
    keys = {spec.key for spec in THRESHOLDS}
    font_rows = {"FS_MICRO", "FS_SMALL", "FS_BODY", "FS_LEAD", "FS_TITLE", "FS_DISPLAY"}
    usability_rows = {"REPEATED", "LONG_LIST", "TABULAR_ITEMS", "TABULAR_FIELDS"}
    assert font_rows <= keys, sorted(font_rows - keys)
    assert usability_rows <= keys, sorted(usability_rows - keys)


def test_registry_keys_are_unique():
    """Weakness: a duplicate key makes `threshold_by_key` pick one silently, so
    a document resolves against a row nobody intended."""
    keys = [spec.key for spec in THRESHOLDS]
    assert len(set(keys)) == len(keys), [k for k in keys if keys.count(k) > 1]


def test_threshold_by_key_answers_for_every_row_and_none_for_an_unknown_key():
    for spec in THRESHOLDS:
        assert threshold_by_key(spec.key) is spec
    assert threshold_by_key("NO_SUCH_THRESHOLD_KEY") is None


def test_the_registry_covers_the_measured_first_pass_set():
    """Assumption A5: 23 locator-bearing rows, every path and symbol verified
    present in this worktree.

    Weakness this kills: a registry of three rows passes every 'every row
    carries X' assertion above and resolves almost nothing. A row is added,
    never removed, if the census finds another quote — so this is a floor.
    """
    keys = {spec.key for spec in THRESHOLDS}
    assert set(MEASURED_FIRST_PASS_KEYS) <= keys, sorted(set(MEASURED_FIRST_PASS_KEYS) - keys)


def test_every_code_locator_resolves_against_the_live_tree():
    """AC7: a row whose locator stops resolving is a test failure.

    This is the test that makes drift visible, so it also asserts how many rows
    it examined: 'every one of zero rows resolved' is the shape of a zero that
    is really the detector.
    """
    code_rows = [spec for spec in THRESHOLDS if _is_code_locator(spec)]
    assert len(code_rows) >= len(MEASURED_FIRST_PASS_KEYS), len(code_rows)
    unresolved = []
    for spec in code_rows:
        resolved = resolve_row(Path(OWN_CHECKOUT_ROOT), spec)
        if resolved.outcome is not ResolutionOutcome.RESOLVED or resolved.value is None:
            unresolved.append(f"{spec.key} ({spec.locator}): {resolved.outcome} {resolved.reason}")
    assert unresolved == [], unresolved


def test_every_unenforced_row_declares_why_there_is_no_constant():
    """AC4/AC7: `none:<why>` is a recorded decision, not a blank.

    Weakness: `none:` with an empty tail reads as 'unenforced' and records
    nothing, which is indistinguishable from forgetting to write the locator.
    """
    for spec in THRESHOLDS:
        if not spec.locator.startswith("none:"):
            continue
        why = spec.locator.split(":", 1)[1]
        assert not _blank(why), spec.key
        assert spec.provenance_kind in {
            ProvenanceKind.EXTERNAL_SOURCE,
            ProvenanceKind.REASONED,
            ProvenanceKind.NOT_EVALUATED,
        }, spec.key


def test_unenforced_is_not_counted_as_resolving(tmp_path):
    """AC4: an UNENFORCED quote is in neither the resolving count nor the
    Tier-1-unresolved count, and its own count is published."""
    from loregarden.services.thresholds.audit import run_audit
    from tests.threshold_fixtures import unenforced_only_corpus

    corpus = unenforced_only_corpus(tmp_path)
    audit = run_audit(
        corpus.repo_root, docs=corpus.docs, thresholds=corpus.thresholds, db_bodies={}
    )
    assert audit.documents_quoting == 1
    assert audit.documents_resolving == 0
    assert audit.tier1_unresolved == ()
    assert audit.tier1_unenforced == 1


def _named_in_tree_path(spec: ThresholdSpec) -> str:
    """The first path in `where_the_constant_lives` that exists in this checkout."""
    for token in spec.where_the_constant_lives.replace(",", " ").split():
        candidate = token.strip("`'\"")
        if "/" in candidate and (Path(OWN_CHECKOUT_ROOT) / candidate).is_file():
            return candidate
    return ""


def test_no_unenforced_row_names_a_constant_that_lives_in_this_checkout():
    """AC7: prose and constant cannot drift without one of them being visibly wrong.

    A `none:` locator means no constant enforces the number (AC4), so the
    registry is allowed to hold its value. A row that declares `none:` while
    naming a file inside this checkout holds a value for a constant that really
    is in the tree, and nothing reads it: editing that file leaves the registry,
    the generated block and every agent-facing document quoting the row stating
    the old number, with the audit at PASS and this suite green.

    Observed 2026-11-26: `--t-fast: 0.12s` -> `0.5s` in `client/src/index.css`
    left `threshold_audit` PASS and `motion_v1.md` still telling the frontend
    implementer `120ms`.
    """
    offenders = [
        f"{spec.key}: locator {spec.locator!r} but the constant is in {_named_in_tree_path(spec)}"
        for spec in THRESHOLDS
        if spec.locator.startswith("none:") and _named_in_tree_path(spec)
    ]
    assert offenders == [], offenders


# --------------------------------------------------------------------------
# lg-carry-product-3289 (R7/AC6) — the suite's per-test ceiling has a row
# --------------------------------------------------------------------------

#: The row key AC6 requires: "the threshold registry row for it
#: (scripts/generate_threshold_docs.py) reports the live value".
_CEILING_KEY = "PYTEST_PER_TEST_TIMEOUT_SECONDS"


def test_this_tuple_covers_every_kind_the_registry_accepts():
    """`_LOCATOR_KINDS` grew a fifth member and this list is the thing that
    decides which rows get resolved against the live tree. A kind in the registry
    and not here is a row nothing checks — and it would be exactly the row whose
    author added the kind, so the gap lands where the evidence is thinnest.
    """
    accepted = {kind for kind in _LOCATOR_KINDS if kind != "none:"}

    assert accepted == set(_CODE_LOCATOR_PREFIXES), accepted ^ set(_CODE_LOCATOR_PREFIXES)


def test_the_suites_per_test_ceiling_has_a_row_that_reports_the_live_value():
    """AC6. `none:<why>` would satisfy every "every row carries X" assertion in
    this module and report no value at all, which is the one thing AC6 names."""
    row = threshold_by_key(_CEILING_KEY)

    assert row is not None, sorted(spec.key for spec in THRESHOLDS)
    assert row.locator == "toml:server/pyproject.toml:tool.pytest.ini_options.timeout"
    assert row.unit == "seconds"

    resolved = resolve_row(Path(OWN_CHECKOUT_ROOT), row)
    assert resolved.outcome is ResolutionOutcome.RESOLVED, resolved.reason
    assert resolved.value == _ini_timeout()


def test_the_ceilings_row_records_the_measurement_it_was_chosen_against():
    """AC3/AC6 again, in the registry rather than the comment: `provenance_kind`
    is MEASURED here and the reason must name the stall, not the slowest test.
    A REASONED row would pass the registry's own validator while erasing the only
    measurement anybody has — and the generated block is what agents read."""
    row = threshold_by_key(_CEILING_KEY)
    assert row is not None, f"no {_CEILING_KEY} row in the registry"

    assert row.provenance_kind is ProvenanceKind.MEASURED, row.provenance_kind
    assert "2026-11-23" in row.reason, row.reason
    assert "182-187" in row.reason, row.reason


def test_the_ceilings_row_says_what_it_cannot_see():
    """The registry's own AC: a passing check must not be read as a passing
    judgement. What this ceiling cannot see is the stall that held exactly one
    test — the case AC1's second branch exists for."""
    row = threshold_by_key(_CEILING_KEY)
    assert row is not None, f"no {_CEILING_KEY} row in the registry"

    assert "stall" in row.cannot_see.lower(), row.cannot_see
    assert "test_hang_ceiling_configured" in row.rerun_after, row.rerun_after


def _ini_timeout() -> int:
    import tomllib

    raw = tomllib.loads(
        (Path(OWN_CHECKOUT_ROOT) / "server" / "pyproject.toml").read_text(encoding="utf-8")
    )
    return raw["tool"]["pytest"]["ini_options"]["timeout"]
