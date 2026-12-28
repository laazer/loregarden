"""The two-tier scanner (AC2), which is the criterion this ticket turns on.

The highest risk in the ticket is an exemption class that exempts more than its
name claims: it ships green and resolves nothing. So every frozen Tier-2 class
has a fixture that lands in it and in NO other, both sides of each tightened
exemption are tested, and the live-corpus run asserts how many Tier-1 quotes it
examined — a scan that examined nothing must fail rather than pass with
'0 unresolved'.

The cue list and the Tier-2 class list are FROZEN by the spec. Widening either
is what these tests are here to make loud.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.models.domain.threshold_enums import ProvenanceKind, ResolutionOutcome
from loregarden.services.skill_service import seed_builtin_skills
from loregarden.services.studio_service import seed_builtin_agents
from loregarden.services.thresholds.documents import SOURCE_DOCS, db_bodies
from loregarden.services.thresholds.registry import THRESHOLDS
from loregarden.services.thresholds.scan import (
    CUES,
    QuoteTier,
    Tier2Class,
    scan_corpus,
    scan_text,
)
from sqlmodel import Session
from tests.repo_paths import REPO_ROOT
from tests.threshold_fixtures import doc, python_const, spec, write

REPO = Path(REPO_ROOT)

#: The frozen cue list, restated so a widened implementation fails here first.
FROZEN_CUES = (
    "at most",
    "at least",
    "default",
    "cap",
    "capped",
    "limit",
    "ceiling",
    "threshold",
    "timeout",
    "budget",
    "over",
    "under",
    "per",
    "exceeds",
    "no more than",
    "no fewer than",
)

#: The frozen Tier-2 classes, same reason.
FROZEN_TIER2_CLASSES = (
    "ticket-reference",
    "dependency-version",
    "date",
    "port",
    "http-status",
    "measurement",
    "code-sample",
)


def _scan(tmp_path: Path, text: str, *, thresholds=()):
    return scan_text(text, path="fixture.md", repo_root=tmp_path, thresholds=thresholds)


def _tier1(quotes):
    return [q for q in quotes if q.tier is QuoteTier.TIER_1]


def _tier2(quotes):
    return [q for q in quotes if q.tier is QuoteTier.TIER_2]


def _numerals(quotes) -> set[str]:
    return {q.numeral for q in quotes}


def _capped_row(tmp_path: Path, value: str = "3000"):
    locator = python_const(tmp_path, "cap.py", "SKILL_PROMPT_CAP", value)
    return spec("SKILL_PROMPT_CAP", locator, unit="chars", value_display=value)


# --------------------------------------------------------------------------
# The frozen lists
# --------------------------------------------------------------------------


def test_the_cue_list_is_frozen():
    """Assumption A2: widening the cue list needs a new census, attached.

    Weakness: a cue quietly added during implement changes what Tier 1 means
    with no measurement behind it, and nothing else in the suite notices.
    """
    assert tuple(CUES) == FROZEN_CUES


def test_the_tier2_class_list_is_frozen():
    assert tuple(c.value for c in Tier2Class) == FROZEN_TIER2_CLASSES


# --------------------------------------------------------------------------
# AC2 — Tier 1 fails on a mismatch or on nothing behind it
# --------------------------------------------------------------------------


def test_tier1_unregistered_quote_fails(tmp_path):
    quotes = _tier1(_scan(tmp_path, "The sweep keeps at most 50 rows per pass.\n"))
    assert [q.numeral for q in quotes] == ["50"]
    assert quotes[0].outcome is ResolutionOutcome.NO_CONSTANT
    assert quotes[0].key == ""


def test_tier1_mismatch_fails(tmp_path):
    row = _capped_row(tmp_path)
    text = "A skill body is capped at 3001 chars by `SKILL_PROMPT_CAP`.\n"
    quotes = _tier1(_scan(tmp_path, text, thresholds=(row,)))
    assert len(quotes) == 1
    assert quotes[0].outcome is ResolutionOutcome.MISMATCHED
    assert quotes[0].key == "SKILL_PROMPT_CAP"
    assert "3000" in quotes[0].detail


def test_a_matching_tier1_quote_resolves(tmp_path):
    """The other side of the mismatch test: without it, a scanner that reports
    MISMATCHED for everything passes `test_tier1_mismatch_fails`."""
    row = _capped_row(tmp_path)
    text = "A skill body is capped at 3000 chars by `SKILL_PROMPT_CAP`.\n"
    quotes = _tier1(_scan(tmp_path, text, thresholds=(row,)))
    assert [q.outcome for q in quotes] == [ResolutionOutcome.RESOLVED]


def test_renamed_symbol_is_no_constant_not_an_exception(tmp_path):
    """AC2: a locator naming a symbol that no longer exists is NO_CONSTANT with
    the reason, and does not raise. 'Could not read it' and 'it is not there'
    must not collapse into a pass."""
    python_const(tmp_path, "cap.py", "RENAMED_CAP", "3000")
    row = spec(
        "SKILL_PROMPT_CAP",
        "python:cap.py:SKILL_PROMPT_CAP",
        unit="chars",
        value_display="3000",
    )
    text = "A skill body is capped at 3000 chars by `SKILL_PROMPT_CAP`.\n"
    quotes = _tier1(_scan(tmp_path, text, thresholds=(row,)))
    assert [q.outcome for q in quotes] == [ResolutionOutcome.NO_CONSTANT]
    assert "SKILL_PROMPT_CAP" in quotes[0].detail


def test_an_unenforced_row_is_unenforced_not_a_failure(tmp_path):
    row = spec(
        "BASH_TOOL_TIMEOUT_MS",
        "none:the Bash tool's ceiling is outside this repository",
        unit="ms",
        value_display="600000",
    )
    text = "The Bash tool's own `BASH_TOOL_TIMEOUT_MS` ceiling is `timeout: 600000`.\n"
    quotes = _tier1(_scan(tmp_path, text, thresholds=(row,)))
    assert [q.outcome for q in quotes] == [ResolutionOutcome.UNENFORCED]


# --------------------------------------------------------------------------
# AC2 — what counts as Tier 1
# --------------------------------------------------------------------------


@pytest.mark.parametrize("cue", FROZEN_CUES)
def test_every_frozen_cue_makes_a_sentence_tier_one(tmp_path, cue: str):
    """The other side of `test_the_cue_list_is_frozen`: a cue that is in the
    list but that the matcher never fires on is a silent narrowing."""
    quotes = _tier1(_scan(tmp_path, f"The sweep is {cue} 77 rows.\n"))
    assert [q.numeral for q in quotes] == ["77"], cue


def test_cue_match_is_case_insensitive(tmp_path):
    assert _tier1(_scan(tmp_path, "AT MOST 77 rows.\n"))
    assert _tier1(_scan(tmp_path, "At Most 77 rows.\n"))


def test_cue_inside_snake_case_is_caught_by_the_identifier_limb(tmp_path):
    """ui-design's trap (3): `\\b(cap)\\b` does not match `SKILL_PROMPT_CAP`, so
    the first census wrongly measured `skills.body` as 0 of 15.

    The backticked-ALL_CAPS limb is what catches this sentence.
    """
    text = "A skill body is cut to 3000 chars by `SKILL_PROMPT_CAP` when rendered.\n"
    assert "3000" in _numerals(_tier1(_scan(tmp_path, text)))


@pytest.mark.parametrize(
    "text",
    [
        "The flag `--settle-timeout` defaults to 30 seconds.\n",
        "`LOREGARDEN_PUSH_TEST_FILES` is 40 files.\n",
    ],
)
def test_a_backticked_flag_or_env_var_makes_a_sentence_tier_one(tmp_path, text: str):
    assert _tier1(_scan(tmp_path, text)), text


def test_a_cue_inside_snake_case_alone_is_not_a_cue(tmp_path):
    """The other half of the identifier limb, and the mutation that matters: a
    matcher without word boundaries treats every `max_cap_value` as a cue and
    drags unrelated numerals into the fail set, which is how a scanner gets
    deleted within a day."""
    text = "The helper max_cap_value returned 42 on that run.\n"
    assert _tier1(_scan(tmp_path, text)) == []


def test_hyphenated_and_ranged_quotes_are_found(tmp_path):
    """The plan's trap (1): a numeral regex that excludes a trailing hyphen
    misses `1200-line cap` and `600-800ms`, both real quotes."""
    text = (
        "Editing one line makes its 1200-line cap yours to satisfy.\n\n"
        "Entrances at 600–800ms exceed what this budget allows.\n"
    )
    found = _numerals(_tier1(_scan(tmp_path, text)))
    assert "1200" in found
    assert {"600", "800"} <= found


def test_a_numeral_preceded_by_a_double_dash_is_still_found(tmp_path):
    """R0: a numeral immediately preceded by `--` is an exit code or a flag, not
    an exclusion."""
    text = "The gate exits --69 when the limit is unreachable.\n"
    assert "69" in _numerals(_tier1(_scan(tmp_path, text)))


def test_a_registered_single_digit_threshold_resolves(tmp_path):
    """`MAX_REWORK_REROUTES = 3` is the house exemplar and a single digit.

    See the spec gap recorded for this ticket: a single-digit numeral in a
    Tier-1 sentence is examined; a REGISTERED one resolves Tier-1, and an
    unregistered one falls to Tier 2 rather than manufacturing a failure.
    """
    locator = python_const(tmp_path, "rework.py", "MAX_REWORK_REROUTES", "3")
    row = spec("MAX_REWORK_REROUTES", locator, value_display="3")
    text = "The loop cap `MAX_REWORK_REROUTES = 3` blocks a ticket that has bounced.\n"
    quotes = _tier1(_scan(tmp_path, text, thresholds=(row,)))
    assert [(q.numeral, q.outcome) for q in quotes] == [("3", ResolutionOutcome.RESOLVED)]


def test_an_unregistered_single_digit_in_a_cue_sentence_is_counted_not_failed(tmp_path):
    """Recorded spec gap, resolved conservatively: it is classified and counted,
    never silently dropped. The audit publishes the count as a stated hole."""
    quotes = _scan(tmp_path, "Three consecutive framings is over 2 too many.\n")
    assert _tier1(quotes) == []
    assert "2" in _numerals(_tier2(quotes))


# --------------------------------------------------------------------------
# AC2 — Tier 2 is classified and counted, never failed
# --------------------------------------------------------------------------


_TIER2_FIXTURES: tuple[tuple[Tier2Class, str], ...] = (
    (Tier2Class.TICKET_REFERENCE, "Filed as lg-code-knowledge-2809 against the drift.\n"),
    (Tier2Class.DEPENDENCY_VERSION, "The client runs React 19 in the browser.\n"),
    (Tier2Class.DATE, "Measured 2026-11-26 across the corpus.\n"),
    (Tier2Class.PORT, "The dev server listens on port 5173 locally.\n"),
    (Tier2Class.HTTP_STATUS, "The endpoint answers HTTP 404 for a missing row.\n"),
    (Tier2Class.MEASUREMENT, "Measured 2026-11-26: `permission_bridge.py` is 1499 lines.\n"),
    (Tier2Class.CODE_SAMPLE, "```\nretries = 1499\n```\n"),
)


@pytest.mark.parametrize(("expected", "text"), _TIER2_FIXTURES)
def test_one_fixture_per_tier2_class(tmp_path, expected: Tier2Class, text: str):
    classes = {q.tier2_class for q in _tier2(_scan(tmp_path, text))}
    assert expected in classes, (expected, classes)


@pytest.mark.parametrize(("expected", "text"), _TIER2_FIXTURES)
def test_each_tier2_fixture_lands_in_no_other_class(tmp_path, expected: Tier2Class, text: str):
    """AC2: 'a fixture that lands in it AND IN NO OTHER'.

    Weakness: a classifier that returns the first matching class, or several,
    hides an over-broad class behind a passing membership check.
    """
    classes = {q.tier2_class for q in _tier2(_scan(tmp_path, text))}
    assert classes == {expected}, (expected, classes)


def test_no_tier2_quote_ever_fails(tmp_path):
    for _, text in _TIER2_FIXTURES:
        for quote in _tier2(_scan(tmp_path, text)):
            assert quote.outcome not in {
                ResolutionOutcome.MISMATCHED,
                ResolutionOutcome.NO_CONSTANT,
            }, text


def test_a_tier2_numeral_fitting_no_class_is_not_evaluated_never_resolved(tmp_path):
    """AC2: 'a Tier-2 numeral fitting no class is NOT_EVALUATED, NEVER A PASS'."""
    quotes = _tier2(_scan(tmp_path, "The office floor holds 37 desks in the simulation.\n"))
    assert [q.outcome for q in quotes] == [ResolutionOutcome.NOT_EVALUATED]
    assert quotes[0].tier2_class is None


def test_undated_measurement_is_not_evaluated(tmp_path):
    """AC2 exemption (a), tightened into a rule: a `measurement` REQUIRES a date.

    An undated measurement is the exemption that reads as coverage.
    """
    undated = _tier2(_scan(tmp_path, "`permission_bridge.py` is 1499 lines.\n"))
    assert [q.outcome for q in undated] == [ResolutionOutcome.NOT_EVALUATED]
    assert undated[0].tier2_class is None

    dated = _tier2(_scan(tmp_path, "Measured 2026-11-26, it is 1499 lines.\n"))
    assert Tier2Class.MEASUREMENT in {q.tier2_class for q in dated}


def test_a_measurement_date_may_be_elsewhere_in_the_paragraph(tmp_path):
    """AC2 says 'the same sentence OR PARAGRAPH', and the live corpus writes it
    that way. A sentence-only reading dates fifteen lines that are already
    dated one line up."""
    text = "Complexity hotspots, measured 2026-10-12.\nThe bridge is 1499 lines.\n"
    classes = {q.tier2_class for q in _tier2(_scan(tmp_path, text))}
    assert Tier2Class.MEASUREMENT in classes


def test_a_date_in_the_next_paragraph_does_not_date_a_measurement(tmp_path):
    """Weakness: 'anywhere in the document' is the over-broad reading of the
    paragraph rule, and it dates every undated measurement in the file."""
    text = "The bridge is 1499 lines.\n\nSeparately, measured 2026-10-12.\n"
    assert [q.outcome for q in _tier2(_scan(tmp_path, text))] == [ResolutionOutcome.NOT_EVALUATED]


def _measured_ceiling_row(tmp_path: Path):
    """A MEASURED row whose recorded provenance quotes figures of its own.

    The live shape (lg-carry-product-3289): a ceiling of 300s chosen against a
    stall that ran 182-187s, with both in the generated block's one row.
    """
    write(tmp_path, "conf.toml", "[tool.pytest.ini_options]\ntimeout = 300\n")
    return spec(
        "PYTEST_PER_TEST_TIMEOUT_SECONDS",
        "toml:conf.toml:tool.pytest.ini_options.timeout",
        unit="seconds",
        value_display="300",
        provenance_kind=ProvenanceKind.MEASURED,
        reason="measured 2026-11-23 in CI: the four tests the stalled workers held failed "
        "together at 182-187s",
    )


def test_a_dated_measurement_in_a_rows_own_provenance_is_not_a_quote_of_its_value(tmp_path):
    """A generated registry row is one sentence, so a MEASURED row's own figures
    are attributed to it and would be read as quotes of its value — which they
    are not: the stall ran 182-187s and the ceiling chosen against it is 300s.
    The module's rule for an incident report applies here at the same price (a
    date, and a figure the row itself records), or the generated block can carry
    no measurement at all and the provenance column says "measured" with nothing
    measured in it.
    """
    row = _measured_ceiling_row(tmp_path)
    line = (
        "| `conf.toml:timeout` | `PYTEST_PER_TEST_TIMEOUT_SECONDS` | 300 seconds | "
        f"measured — {row.reason} | raise it against a longer stall | "
        "`server/tests/test_hang_ceiling_configured.py::test_it` | whether it was a stall |\n"
    )

    quotes = _scan(tmp_path, line, thresholds=(row,))

    exempted = {q.numeral for q in _tier2(quotes) if q.tier2_class is Tier2Class.MEASUREMENT}
    assert exempted == {"182", "187"}, quotes
    assert [q.numeral for q in _tier1(quotes)] == ["300"]
    assert _tier1(quotes)[0].outcome is ResolutionOutcome.RESOLVED, _tier1(quotes)[0].detail


def test_the_rows_displayed_value_is_never_exempted_by_its_own_provenance(tmp_path):
    """The mutation that would make the rule above a hole: exempting any numeral
    a MEASURED row's reason happens to contain. The value cell is the quote the
    drift check exists for, so a row displaying a number the code does not hold
    must still fail — even when its own provenance names that number.
    """
    write(tmp_path, "conf.toml", "[tool.pytest.ini_options]\ntimeout = 300\n")
    row = spec(
        "PYTEST_PER_TEST_TIMEOUT_SECONDS",
        "toml:conf.toml:tool.pytest.ini_options.timeout",
        unit="seconds",
        value_display="120",
        provenance_kind=ProvenanceKind.MEASURED,
        reason="measured 2026-11-23: the ceiling was 120 seconds then",
    )
    line = "The ceiling `PYTEST_PER_TEST_TIMEOUT_SECONDS` is 120 seconds, measured 2026-11-23.\n"

    quotes = _tier1(_scan(tmp_path, line, thresholds=(row,)))

    assert [q.numeral for q in quotes] == ["120"]
    assert quotes[0].outcome is ResolutionOutcome.MISMATCHED, quotes[0].detail


def test_a_judgement_rows_reason_exempts_nothing(tmp_path):
    """The price is a MEASURED row, not any row: a REASONED row's prose figure
    is a number somebody chose, and a scanner that exempted it would let a
    reasoned row quote whatever it liked beside its key."""
    row = _capped_row(tmp_path)
    reasoned = spec(
        "SKILL_PROMPT_CAP",
        row.locator,
        unit="chars",
        value_display="3000",
        provenance_kind=ProvenanceKind.REASONED,
        reason="measured nothing; 2999 was tried and rejected",
    )
    line = "`SKILL_PROMPT_CAP` is capped at 2999 chars, as of 2026-11-23.\n"

    quotes = _tier1(_scan(tmp_path, line, thresholds=(reasoned,)))

    assert [q.outcome for q in quotes] == [ResolutionOutcome.MISMATCHED], quotes


def test_a_bare_number_in_prose_is_not_a_ticket_reference(tmp_path):
    """AC2 exemption (b): a ticket reference must be an external id or
    `#`-prefixed. A bare `595` is shape-identical to a threshold, so no
    mechanical exemption can admit it without admitting real thresholds."""
    bare = _tier2(_scan(tmp_path, "Ticket 595 was filed that morning.\n"))
    assert [q.tier2_class for q in bare] == [None]
    assert [q.outcome for q in bare] == [ResolutionOutcome.NOT_EVALUATED]

    for text in ("See lg-code-knowledge-595.\n", "See #595.\n", "Migration 0137 did it.\n"):
        classed = _tier2(_scan(tmp_path, text))
        assert Tier2Class.TICKET_REFERENCE in {q.tier2_class for q in classed}, text


def test_inline_backticks_are_not_exempt_but_fenced_blocks_are(tmp_path):
    """AC2: inline backticks are NOT an exemption; only a fenced block is.

    `timeout: 600000` is a real quote written in inline backticks, and it is in
    the live corpus exactly that way.
    """
    inline = _scan(tmp_path, "The ceiling is 10 minutes (`timeout: 600000`).\n")
    assert "600000" in _numerals(_tier1(inline))

    fenced = _scan(tmp_path, "```yaml\ntimeout: 600000\n```\n")
    assert _tier1(fenced) == []
    assert Tier2Class.CODE_SAMPLE in {q.tier2_class for q in _tier2(fenced)}


def test_a_tilde_fenced_block_is_also_a_fence(tmp_path):
    """Weakness: a fence detector written only for backticks leaves the other
    markdown fence as an unmeasured hole."""
    fenced = _scan(tmp_path, "~~~\ntimeout: 600000\n~~~\n")
    assert _tier1(fenced) == []


def test_text_after_a_closed_fence_is_scanned_again(tmp_path):
    """Weakness: an in-fence flag that is set and never cleared exempts the
    whole rest of the file, and the audit reports it as clean."""
    text = "```\nretries = 9\n```\n\nThe sweep keeps at most 50 rows.\n"
    assert "50" in _numerals(_tier1(_scan(tmp_path, text)))


# --------------------------------------------------------------------------
# Structure the audit depends on
# --------------------------------------------------------------------------


def test_a_quote_records_its_path_and_its_line(tmp_path):
    """AC12 clause (e) prints `path:line — document says N, <constant> is M`, so
    a quote with no line number makes that detail unprintable."""
    text = "Intro.\n\nThe sweep keeps at most 50 rows.\n"
    quote = _tier1(_scan(tmp_path, text))[0]
    assert quote.path == "fixture.md"
    assert quote.line == 3


def test_scanning_is_deterministic(tmp_path):
    text = "At most 50 rows, measured 2026-11-26, per lg-code-knowledge-1354.\n"
    first = _scan(tmp_path, text)
    second = _scan(tmp_path, text)
    assert [(q.numeral, q.tier, q.outcome, q.tier2_class) for q in first] == [
        (q.numeral, q.tier, q.outcome, q.tier2_class) for q in second
    ]


def test_empty_and_whitespace_text_scan_to_nothing(tmp_path):
    for text in ("", "\n\n", "   \n\t\n"):
        assert _scan(tmp_path, text) == []


def test_an_unreadable_document_is_recorded_not_skipped(tmp_path):
    """AC5: a scan that could not read part of the corpus is WARN naming what.

    Weakness: a `try: read except: continue` loop produces '0 unresolved' over
    a corpus it never opened, which is the conflict-check bug CLAUDE.md records.
    """
    write(tmp_path, "readable.md", "The sweep keeps at most 50 rows.\n")
    (tmp_path / "missing.md").unlink(missing_ok=True)
    result = scan_corpus(
        tmp_path,
        docs=(doc("readable.md"), doc("missing.md")),
        thresholds=(),
        db_bodies={},
    )
    assert "missing.md" in result.unreadable
    assert _tier1(result.quotes), "the readable document is still scanned"


def test_a_non_utf8_document_is_unreadable_not_a_crash(tmp_path):
    (tmp_path / "binary.md").write_bytes(b"\xff\xfe at most 50 rows\n")
    result = scan_corpus(tmp_path, docs=(doc("binary.md"),), thresholds=(), db_bodies={})
    assert "binary.md" in result.unreadable


def test_db_bodies_are_part_of_the_corpus(tmp_path):
    """The rows an agent actually reads are `skills.body` and
    `studio_agents.role_body`; a scanner over files alone checks the copy
    nobody is served."""
    result = scan_corpus(
        tmp_path,
        docs=(),
        thresholds=(),
        db_bodies={"skills.body:absorb-adapt": "A skill is cut at most 3000 chars.\n"},
    )
    quotes = _tier1(result.quotes)
    assert [q.path for q in quotes] == ["skills.body:absorb-adapt"]


# --------------------------------------------------------------------------
# AC2 — over the live corpus
# --------------------------------------------------------------------------


def test_scanner_over_the_live_corpus_reports_zero_tier1_failures(isolated_db):
    """AC2's landing assertion, with its own detector attached.

    The count of Tier-1 quotes examined must be at least 20: a scan that
    examined nothing FAILS here rather than passing with '0 unresolved'.
    """
    with Session(isolated_db) as session:
        seed_builtin_skills(session)
        seed_builtin_agents(session)
        bodies = db_bodies(session)

    result = scan_corpus(REPO, docs=SOURCE_DOCS, thresholds=THRESHOLDS, db_bodies=bodies)
    assert result.unreadable == (), result.unreadable
    examined = _tier1(result.quotes)
    assert len(examined) >= 20, f"only {len(examined)} Tier-1 quotes examined"
    failures = [
        f"{q.path}:{q.line} {q.numeral} — {q.outcome} {q.detail}"
        for q in examined
        if q.outcome in {ResolutionOutcome.MISMATCHED, ResolutionOutcome.NO_CONSTANT}
    ]
    assert failures == [], failures


def test_the_stated_hole_counts_are_read_off_a_typed_member(tmp_path):
    """The two stated holes AC12 clause (c) publishes are counted off
    `Quote.hole`, not off this module's prose.

    Weakness this covers: `run_audit` used to count the single-digit hole with
    `q.detail.startswith("a single digit")`. Rewording that sentence took the
    published count from 11 to 0 over the live tree with every scanner and
    doctor test still green — an operator then reads "single-digit quotes 0",
    which is 'nothing checked this' reading as 'checked and fine'.
    """
    from loregarden.services.thresholds.audit import run_audit
    from loregarden.services.thresholds.scan import Tier2Hole

    body = (
        "Three consecutive framings is over 2 too many.\n"
        "A fourth is over 3 too many.\n"
        "```\nretries = 1499\nbudget = 2048\n```\n"
    )
    audit = run_audit(
        tmp_path, docs=(), thresholds=THRESHOLDS, db_bodies={"skills.body:fixture": body}
    )
    assert audit.single_digit_hole == 2
    assert audit.fenced_block_hole == 2

    quotes = _scan(tmp_path, body)
    assert {q.numeral for q in quotes if q.hole is Tier2Hole.SINGLE_DIGIT} == {"2", "3"}
    assert {q.numeral for q in quotes if q.hole is Tier2Hole.FENCED_BLOCK} == {"1499", "2048"}
