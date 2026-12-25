"""One vocabulary for a test id, beside the parser that implements it.

`lg-carry-product-3010`. Three sites taught `path::test_name` as if it were the
only shape, so an agent holding a jest test was taught to write a value that
reads as python-only — while 176 of 924 stored criterion settlements already
carry quoted jest ids and run. `named_tests` owns the only parser for a test id
(`split_test_id` strips the quotes, `_runner_for` selects by prefix), so R1 puts
the WORDING there too, as `TEST_ID_SHAPE`, and every teaching site renders it.

What these tests pin, and the mis-implementation each kills:

- **R1**: the constant names both forms AND names the prefix table that decides
  which one runs. The two wrong constants are "pytest only" (false against 176
  live rows) and "jest is supported" (false in every workspace but loregarden,
  because `criterion_test_commands` defaults to an empty list).
- **R4**: "agrees with the rerunner's behaviour" as structure rather than a
  claim — the parser is shape-agnostic, the prefix table selects, and an id no
  command matches is reported existing-but-not-run rather than failed. No
  subprocess is invoked by anything here.
"""

from __future__ import annotations

import re

import pytest
from loregarden.mcp.criterion_tools import CRITERION_TOOL_DEFINITIONS
from loregarden.mcp.tool_ids import McpTool
from loregarden.services import fix_coverage, named_tests
from loregarden.services.asserted_not_proven import listing
from loregarden.services.criterion_settle_check import unsettled_pass_message
from loregarden.services.named_tests import (
    TEST_ID_SHAPE,
    run_named_tests_in_turn,
    split_test_id,
)
from loregarden.services.orchestration_profile import load_profile_from_path, orchestration_dir
from loregarden.services.seed import seed_database
from tests.factories import make_workspace_ticket
from tests.id_shape_helpers import (
    PREFIX_TABLE,
    missing_shapes,
    unconditional_jest_run_claims,
)
from tests.repo_paths import OWN_CHECKOUT_ROOT, REPO_ROOT

# The settler-stage fixture: a live V3 workflow whose verify stage is running with
# its criteria unsettled. Imported rather than rebuilt so R3's message is produced
# by the same shape the settle-check suite pins (the precedent is
# `test_stage_report_criteria.py`, which imports it the same way).
from tests.test_criterion_settle_check import ticket_fixture  # noqa: F401

#: A pytest node id and a jest id, as the two sides actually spell them. The
#: jest example is a real stored shape, not an invention: settlements carrying
#: `client/.../StudioPage.runtime.test.tsx::"keeps a stored value…"` were
#: accepted and are rerun by the loregarden profile's `client/` prefix.
PYTEST_ID = "server/tests/test_named_tests.py::test_a_pytest_node_id_keeps_its_bare_name"
JEST_NAME = "keeps a stored value on the Select while runtimeOptions is still loading"
JEST_ID = f'client/src/pages/__tests__/StudioPage.runtime.test.tsx::"{JEST_NAME}"'


@pytest.fixture(name="loregarden_commands")
def loregarden_commands_fixture():
    """This workspace's own prefix table, read from its profile.

    Read from the profile rather than constructed, because R4(b) is about the
    real routing decision; a hand-built table would pin nothing about what the
    rerunner does here.
    """
    profile = load_profile_from_path(orchestration_dir() / "loregarden.yaml")
    commands = profile.gates.criterion_test_commands
    assert commands, "the loregarden profile must carry a criterion_test_commands table"
    return commands


# =========================================================================== #
# R1 — one wording, one home
# =========================================================================== #


def test_the_shared_wording_names_both_forms():
    """R1. A constant naming one form teaches the defect this ticket removes."""
    assert missing_shapes(TEST_ID_SHAPE) == [], (
        f"TEST_ID_SHAPE must name both forms; missing: {missing_shapes(TEST_ID_SHAPE)}"
    )


def test_the_shared_wording_names_the_prefix_table_that_decides_which_one_runs():
    """R1. Which shape actually runs is a per-workspace fact, so the wording
    must point at the table that holds it rather than answer for every
    workspace."""
    assert PREFIX_TABLE in TEST_ID_SHAPE


def test_the_shared_wording_promises_no_runner_it_cannot_deliver():
    """R1, and the assertion the rationale is really about.

    `OrchestrationProfile.criterion_test_commands` is `default_factory=list`, so
    the DEFAULT is empty, and `blobert.yaml`, `lore-eden.yaml` and
    `loremaker.yaml` carry pytest prefixes only. "jest is accepted" written
    unconditionally is therefore false everywhere but here. The mutation this
    kills is a well-meaning implementer appending one reassuring sentence.
    """
    offenders = unconditional_jest_run_claims(TEST_ID_SHAPE)
    assert offenders == [], (
        "TEST_ID_SHAPE asserts jest runs independent of the prefix table, which is "
        f"false in three sibling profiles and in any profile-less workspace: {offenders}"
    )


def test_the_wording_lives_beside_the_parser_whose_behaviour_it_describes():
    """R1's placement, not just its text. A constant in a teaching module could
    drift from the parser; one in `named_tests` is read by whoever edits it."""
    assert named_tests.TEST_ID_SHAPE is TEST_ID_SHAPE
    assert isinstance(TEST_ID_SHAPE, str) and TEST_ID_SHAPE.strip()


# =========================================================================== #
# R4 — the rerunner is shape-agnostic and prefix-driven
# =========================================================================== #


def test_a_pytest_node_id_parses_to_its_bare_name():
    """R4(a). The python half of "shape-agnostic"."""
    path, name = split_test_id(PYTEST_ID)

    assert path == "server/tests/test_named_tests.py"
    assert name == "test_a_pytest_node_id_keeps_its_bare_name"


def test_a_jest_id_parses_to_its_exact_name_with_the_quotes_stripped():
    """R4(a). The quotes are the jest id's delimiters, not part of the name: a
    parser that keeps them asks the file for `"does x"` and never finds it."""
    path, name = split_test_id(JEST_ID)

    assert path == "client/src/pages/__tests__/StudioPage.runtime.test.tsx"
    assert name == JEST_NAME
    assert '"' not in name


def test_the_prefix_table_decides_which_command_runs_an_id(loregarden_commands):
    """R4(b). Routing is by prefix, so the same parser serves both runners."""
    jest = named_tests._runner_for(JEST_ID, loregarden_commands)
    pytest_runner = named_tests._runner_for(PYTEST_ID, loregarden_commands)

    assert jest is not None and pytest_runner is not None
    assert jest is not pytest_runner, "both ids routed to one command: the prefix table is not read"
    assert jest.prefix == "client/"
    assert "criterion-jest.cjs" in jest.command
    assert pytest_runner.prefix == "server/"
    assert "pytest" in pytest_runner.command


def test_an_id_no_prefix_matches_routes_to_no_command(loregarden_commands):
    """R4(b)'s other half. `_runner_for` answering None is what makes the
    not-run report possible; a fallback to the first command would rerun a
    client test under pytest and report a failure nobody caused."""
    assert named_tests._runner_for("docs/notes.md::something", loregarden_commands) is None


def test_a_test_no_configured_command_runs_is_reported_existing_but_not_run(db_session, tmp_path):
    """R4(c). The direction this must never be wrong in: a test that was NOT RUN
    must never be reported as one that FAILED.

    Through the public entry, with the real profile, and with no subprocess
    invoked — an id matching no prefix plans no batch at all, which is why this
    needs neither capacity nor a checkout.
    """
    seed_database(db_session)
    ticket = make_workspace_ticket(db_session, "id-shape-not-run")
    unmatched = "docs/architecture.md::some-claim"

    result = run_named_tests_in_turn(db_session, ticket, tmp_path, {"R1": [unmatched]})

    assert result.not_run == [unmatched]
    assert result.runs == [], "nothing may be reported as run, let alone failed"
    assert result.unavailable == ""


# =========================================================================== #
# R2/R3 — the criterion side teaches one thing
# =========================================================================== #


def _settle_criterion_definition() -> dict:
    return next(d for d in CRITERION_TOOL_DEFINITIONS if d["name"] == McpTool.SETTLE_CRITERION)


def test_the_settle_criterion_tool_and_its_retry_message_teach_one_test_id_shape(
    db_session, ticket
):
    """R3. The two texts an agent reads on either side of writing the value.

    `criterion_tools.py`'s description is read before the call; the message from
    `unsettled_pass_message` is read at the moment a pass was refused for want
    of a settlement. At HEAD they disagreed — the description named both shapes
    and the message named only `'path::test_name'` — so an agent holding a jest
    test was told, at the decisive moment, to write a python-only value.

    The message is built by CALLING `unsettled_pass_message` with this module's
    real session, ticket and settler stage, never by reading the module's
    source: a refactor that computes the sentence some other way, or stops
    rendering the constant, must go red here. It is red before R2 and green
    after.
    """
    description = _settle_criterion_definition()["description"]
    message = unsettled_pass_message(db_session, ticket, "verify", then="try again")

    assert message is not None, "the fixture's criteria must still be unsettled"
    assert TEST_ID_SHAPE in description, "the tool description no longer renders TEST_ID_SHAPE"
    assert TEST_ID_SHAPE in message, "the retry message no longer renders TEST_ID_SHAPE"


def test_both_criterion_side_texts_still_say_the_named_tests_are_rerun_at_head(db_session, ticket):
    """R2's second half, which a careless interpolation drops.

    "they are rerun at HEAD before the gate" is why naming a test is a claim and
    not a label. Replacing a sentence with a constant is the easiest way to lose
    the clause that was wrapped around it, and nothing else would notice.
    """
    description = _settle_criterion_definition()["description"]
    message = unsettled_pass_message(db_session, ticket, "verify", then="try again")

    for text in (description, message):
        assert "rerun" in text and "HEAD" in text, text


def test_the_spelling_neutral_tests_argument_description_is_left_alone(db_session, ticket):
    """R2's last clause, and the reason it is a clause at all.

    `criterion_tools.py:70` says `'path::name'` — spelling-neutral, matching
    `named_tests`'s own vocabulary, and so NOT a site of this defect. A sweep
    that rewrites every `path::` in the file would change it too, which is churn
    dressed as a fix.
    """
    tests_argument = _settle_criterion_definition()["inputSchema"]["properties"]["tests"]

    assert tests_argument["description"] == "met: the tests that prove it, as 'path::name'."


# =========================================================================== #
# lg-carry-product-3170 — one rule per shape, and TWO rules were shared
#
# `split_test_id` applied both of pytest's trimming rules to every shape:
# `.rsplit("::", 1)[-1]` (right for `f.py::TestX::test_y`) and
# `.split("[", 1)[0]` (right for `test_x[case-1]`). Each one truncates a live
# jest name, and `named_test_exists` then asks `name in file`, so the check is
# satisfied by a fragment nobody wrote. The reported half was the bracket; the
# `::` half has its own live stored rows and is asserted separately, so a fix
# that only drops the bracket rule stays red.
# =========================================================================== #

#: The two live stored shapes the two rules truncate (the description's count,
#: 2026-12-11). Both are real `it(...)` names in this checkout.
BRACKET_JEST_ID = 'c/f.test.ts::"renders [draft] badge"'
BRACKET_JEST_NAME = "renders [draft] badge"
COLON_JEST_ID = 'c/f.test.ts::"measures ::after as well as ::before"'
COLON_JEST_NAME = "measures ::after as well as ::before"

#: The four ids the live count found carrying a character one of the two rules
#: truncates on, verbatim, against the real files in this checkout (AC8).
LIVE_TRUNCATED_IDS = [
    'client/src/lib/__tests__/approvals.test.ts::"returns [] for an empty input"',
    'client/src/lib/__tests__/approvals.test.ts::"returns [] when the scope matches nothing"',
    "client/src/lib/__tests__/resolvedContrastOpacity.test.ts::"
    '"measures ::after as well as ::before"',
    "client/src/lib/__tests__/resolvedContrastOpacity.test.ts::"
    '"measures an unreadable ::before and names it so its CSS rule can be pasted into a search"',
]

#: A module reading the shape by its own copy of the rule: `partition("::")`,
#: index 2, and a `startswith` on a double quote, in one statement. This is the
#: inline predicate that stood at `asserted_not_proven/listing.py:206` before
#: AC1 lifted it beside the parser.
#:
#: `DOTALL`, and deliberately: confined to one physical line by `[^\n]*`, the
#: census missed a reinstated copy that `ruff format` had wrapped across lines
#: — which is the spelling a reinstated copy would actually HAVE, since the
#: formatter runs on it. A line-bound census reports clean on the drift it
#: exists to catch.
_INLINE_SHAPE_READ = re.compile(
    r"""partition\(\s*["']::["']\s*\)\s*\[\s*2\s*\].{0,120}?startswith\(""",
    re.DOTALL,
)


# --------------------------------------------------------------------------- #
# AC1 — one reading of the shape, in one module
# --------------------------------------------------------------------------- #


def test_the_shape_predicate_answers_true_for_a_quoted_jest_id():
    """AC1. The jest half: the remainder after the first `::` starts with `"`."""
    assert named_tests.is_jest_test_id(JEST_ID) is True
    assert named_tests.is_jest_test_id(BRACKET_JEST_ID) is True
    assert named_tests.is_jest_test_id(COLON_JEST_ID) is True


def test_the_shape_predicate_answers_false_for_a_pytest_node_id():
    """AC1. The python half, including the two pytest shapes that carry the
    characters the shared rules trimmed — neither makes a node id jest."""
    assert named_tests.is_jest_test_id(PYTEST_ID) is False
    assert named_tests.is_jest_test_id("t/f.py::test_x") is False
    assert named_tests.is_jest_test_id("t/f.py::test_x[case-1]") is False
    assert named_tests.is_jest_test_id("t/f.py::TestX::test_y") is False


def test_the_shape_predicate_strips_before_it_looks_at_the_first_character():
    """AC1's wording is "the remainder after the first `::`, STRIPPED, starts
    with `\"`". A predicate that omits the strip reads a padded jest id as
    python, and `split_test_id` — the caller this predicate selects a branch
    for, and since lg-carry-product-3191 the only one; `owed_test_resolves`
    routes by `fix_coverage.JEST_TEST_REF.fullmatch` instead — then runs the
    pytest trimming rules over a quoted name and hands `named_test_exists` a
    fragment with a delimiter still on it."""
    assert named_tests.is_jest_test_id('c/f.test.ts::  "a name"  ') is True


def test_the_shape_predicate_answers_false_for_a_string_that_is_not_an_id():
    """AC1, break pass: a string with no `::` has no remainder to read. A
    predicate reading the WHOLE string instead of the remainder answers True
    for a bare quoted name and sends it down the jest branch."""
    assert named_tests.is_jest_test_id("") is False
    assert named_tests.is_jest_test_id("t/f.py") is False
    assert named_tests.is_jest_test_id('"a name"') is False


def test_named_tests_is_the_only_module_that_reads_the_test_id_shape_itself():
    """AC1's census, which is the half that keeps holding after this change.

    A second inline reading of the shape is the next drift, and its failure is
    silent in the OPPOSITE direction: the python branch asking
    `def renders [draft] badge(` leaves every such claim permanently
    unclosable. `listing.py` argues this in its own docstring — "Two readings
    of one string is the defect, so there is one".
    """
    package = OWN_CHECKOUT_ROOT / "server" / "loregarden"
    offenders = sorted(
        str(path.relative_to(OWN_CHECKOUT_ROOT))
        for path in package.rglob("*.py")
        if path.name != "named_test_ids.py" and _INLINE_SHAPE_READ.search(path.read_text())
    )

    assert offenders == [], (
        "these modules read the test id shape by their own copy of the rule "
        f"instead of calling named_tests.is_jest_test_id: {offenders}"
    )


#: A secret-shaped string in a dotfile, so the neither-grammar case below is
#: the ticket's own repro rather than an invented non-pointer: at HEAD before
#: the fix, `.env::"wJalrXUtnFEMI"` resolved True and the one-character variant
#: `.env::"wJalrXUtnFEMJ"` resolved False — one bit of a file per call.
_A_SECRET = "wJalrXUtnFEMI"


def test_the_listing_resolver_reads_the_shape_through_the_shared_predicate(tmp_path):
    """AC1's substitution, asserted as behaviour rather than as a grep.

    The census above proves no module holds its own copy; this proves the
    module that used to hold one is still ANSWERING the question — a resolver
    that dropped the branch entirely passes the census and routes every
    pointer one way.

    REWRITTEN, not deleted (lg-carry-product-3191 AC5). This is
    lg-carry-product-3170 AC1's landed acceptance test, and what it guaranteed
    — the shape is read in one place and `listing` routes by that reading —
    still has to hold. What changed is which reading: the branch selector moved
    off `named_tests.is_jest_test_id` (a leading-quote heuristic, right for
    routing a value already known to be a test id, wrong as a gate on an
    arbitrary string) and onto `fix_coverage.JEST_TEST_REF`/`PY_TEST_REF`, the
    grammar the write boundary accepts the value with. The old assertion,
    `listing.is_jest_test_id is named_tests.is_jest_test_id`, now names an
    attribute that does not exist.

    Its replacement is behavioural rather than another identity assertion,
    because `listing.fix_coverage.JEST_TEST_REF is fix_coverage.JEST_TEST_REF`
    is true of any module that imports `fix_coverage` and uses neither pattern
    — it proves an import, not a routing decision. The three cases are picked
    so that no single-branch resolver passes all three:

    - a python pointer whose file holds the bare name but no `def name(` is
      False. A resolver routing everything through the jest branch (substring
      membership) answers True, and a comment or a `NAMES = [...]` list closes
      a member nobody wrote a test for.
    - a jest pointer whose name appears only inside a string literal is True.
      A resolver routing everything through the python branch asks
      `def keeps a stored value…(` and makes every jest claim permanently
      unclosable — the silent failure in the other direction.
    - a pointer matching neither grammar is False. The removed heuristic
      answered True for this one and handed an arbitrary file to an arbitrary
      substring search.
    """
    mentions_only = tmp_path / "t" / "f.py"
    mentions_only.parent.mkdir(parents=True, exist_ok=True)
    mentions_only.write_text(
        '# test_y is the test this module still owes\nNAMES = ["test_y"]\n',
        encoding="utf-8",
    )
    _write_jest_file(tmp_path, f'it("{JEST_NAME}", () => {{}})\n')
    (tmp_path / ".env").write_text(f"AWS_SECRET={_A_SECRET}\n", encoding="utf-8")

    assert listing.owed_test_resolves(tmp_path, "t/f.py::test_y") is False
    assert listing.owed_test_resolves(tmp_path, f'c/f.test.ts::"{JEST_NAME}"') is True
    assert listing.owed_test_resolves(tmp_path, f'.env::"{_A_SECRET}"') is False


# --------------------------------------------------------------------------- #
# AC2/AC3 — each pytest trimming rule is pytest-only, asserted separately
# --------------------------------------------------------------------------- #


def test_a_jest_name_containing_a_bracket_is_returned_whole():
    """AC2. Today: `('c/f.test.ts', 'renders')`, and `renders` is in essentially
    every jest file, so the existence check passes on a fragment."""
    assert split_test_id(BRACKET_JEST_ID) == ("c/f.test.ts", BRACKET_JEST_NAME)


def test_a_jest_name_containing_a_double_colon_is_returned_whole():
    """AC3, the half the original report did not name, with its own live rows.

    Today: `('c/f.test.ts', 'before')`. A fix that satisfies AC2 by deleting
    only `.split("[", 1)[0]` from the shared branch leaves this red, which is
    why it is a separate assertion and not a second case of AC2's.
    """
    assert split_test_id(COLON_JEST_ID) == ("c/f.test.ts", COLON_JEST_NAME)


def test_a_jest_name_carrying_both_characters_is_returned_whole():
    """AC2+AC3, break pass: a branch that drops one rule and keeps the other
    passes exactly one of the two tests above. One id carrying both characters
    cannot be satisfied by half a fix."""
    both = 'c/f.test.ts::"renders [draft] after ::before"'

    assert split_test_id(both) == ("c/f.test.ts", "renders [draft] after ::before")


def test_a_jest_name_is_unquoted_without_borrowing_the_pytest_branchs_strip():
    """Break pass. The likeliest jest branch is the pytest tail's trailing
    `.strip("\\"'")` copied across. It is wrong on a name whose own text ends
    in an apostrophe — a legitimate jest name, and not the `"`-inside-a-name
    case the ticket puts out of scope. Unquoting removes the delimiters, which
    are double quotes, not every quote character at either end.
    """
    path, name = split_test_id('c/f.test.ts::"keeps the operators\' names"')

    assert (path, name) == ("c/f.test.ts", "keeps the operators' names")


def test_a_padded_jest_id_parses_to_the_same_name():
    """Break pass. A jest branch that unquotes before stripping whitespace
    returns the name with its quotes still on, and `named_test_exists` then
    asks the file for a string that includes them."""
    assert split_test_id(f'c/f.test.ts::  "{BRACKET_JEST_NAME}"  ') == (
        "c/f.test.ts",
        BRACKET_JEST_NAME,
    )


def test_an_empty_jest_name_parses_to_an_empty_name():
    """Break pass, and the edge `named_test_exists` depends on: an empty name
    must stay empty so the existence check refuses it, rather than becoming a
    `""` the file trivially contains."""
    assert split_test_id('c/f.test.ts::""') == ("c/f.test.ts", "")
    assert named_tests.is_jest_test_id('c/f.test.ts::""') is True


# --------------------------------------------------------------------------- #
# AC4 — the pytest branch is byte-identical, both rules, in today's order
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("test_id", "expected"),
    [
        ("t/f.py::test_x[case-1]", ("t/f.py", "test_x")),
        ("t/f.py::TestX::test_y", ("t/f.py", "test_y")),
        ("t/f.py::TestX::test_y[case-1]", ("t/f.py", "test_y")),
    ],
    ids=["parametrized", "class-qualified", "class-qualified-and-parametrized"],
)
def test_the_pytest_branch_keeps_both_rules_in_todays_order(test_id, expected):
    """AC4. The third case is the shape real stored settlements carry (e.g.
    `…::TestSpriteSourceStaticStructure::test_source_modules_…[sprite_source_codex.py]`).

    A branch that applies the rules in the wrong order gets it wrong — strip at
    `[` first and the id is `t/f.py::TestX::test_y`, whose rsplit tail is
    `test_y` only by luck; strip at `[` first on
    `t/f.py::TestX[a::b]::test_y` and the rsplit is over a truncated string.
    A branch that DROPS a rule sends `named_test_exists` False and a met
    criterion reads as a gap, silently.
    """
    assert split_test_id(test_id) == expected


def test_a_pytest_parametrize_value_containing_a_quote_stays_on_the_pytest_branch():
    """Break pass. A predicate written as `'\"' in test_id` rather than
    `remainder.startswith('\"')` routes a parametrized node id whose case value
    is quoted down the jest branch and returns the whole tail as the name."""
    assert split_test_id('t/f.py::test_x["a"]') == ("t/f.py", "test_x")


# --------------------------------------------------------------------------- #
# AC5/AC6 — the consequence, at the function the callers actually ask
# --------------------------------------------------------------------------- #


def _write_jest_file(root, body: str):
    target = root / "c" / "f.test.ts"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    return target


def test_a_jest_name_containing_a_bracket_or_a_double_colon_is_not_truncated_by_named_test_exists(
    tmp_path,
):
    """AC5 and AC6, in one test, because they are one defect.

    This is the Prevention reference the fix-coverage record names, so its name
    is fixed. A REAL file, holding a DIFFERENT test whose text contains the
    truncated fragment — `renders` for the bracket rule, `before` for the `::`
    rule — which is exactly the situation the live corpus is one edit away
    from: both fragments appear in essentially every jest file.

    Today both False-cases answer True, so the pre-change behaviour is what
    goes red. The True-cases are asserted in the same test so a fix that
    satisfies it by making `named_test_exists` always False cannot pass.
    """
    # AC5 — the bracket rule, against a different test sharing the prefix.
    _write_jest_file(tmp_path, 'it("renders nothing at all", () => {})\n')
    assert named_tests.named_test_exists(tmp_path, BRACKET_JEST_ID) is False

    _write_jest_file(tmp_path, f'it("{BRACKET_JEST_NAME}", () => {{}})\n')
    assert named_tests.named_test_exists(tmp_path, BRACKET_JEST_ID) is True

    # AC6 — the `::` rule, against a different test holding `before`.
    _write_jest_file(tmp_path, 'it("measures the before state", () => {})\n')
    assert named_tests.named_test_exists(tmp_path, COLON_JEST_ID) is False

    _write_jest_file(tmp_path, f'it("{COLON_JEST_NAME}", () => {{}})\n')
    assert named_tests.named_test_exists(tmp_path, COLON_JEST_ID) is True


def test_named_test_exists_still_finds_a_pytest_test_it_should(tmp_path):
    """AC4's consequence at the existence check, which is where a dropped or
    reordered pytest rule would show up as a met criterion reading as a gap."""
    target = tmp_path / "t" / "f.py"
    target.parent.mkdir(parents=True)
    target.write_text("class TestX:\n    def test_y(self):\n        assert True\n")

    assert named_tests.named_test_exists(tmp_path, "t/f.py::TestX::test_y[case-1]") is True
    assert named_tests.named_test_exists(tmp_path, "t/f.py::TestX::test_absent[case-1]") is False


def test_named_test_exists_is_the_same_answer_twice(tmp_path):
    """Determinism: the parser is pure, so two reads of one unchanged file
    cannot disagree. A branch keyed on anything but the string itself would."""
    _write_jest_file(tmp_path, f'it("{COLON_JEST_NAME}", () => {{}})\n')

    answers = {named_tests.named_test_exists(tmp_path, COLON_JEST_ID) for _ in range(3)}

    assert answers == {True}


# --------------------------------------------------------------------------- #
# AC8 — no legitimate stored settlement is invalidated
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("stored_id", LIVE_TRUNCATED_IDS)
def test_every_live_stored_id_the_two_rules_truncate_still_resolves(stored_id):
    """AC8, against the real files in this checkout rather than a fixture.

    These four are the whole of the live corpus that carries a character either
    rule trims (5636 stored ids, 1395 quoted jest, read-only, 2026-12-11). All
    four hold their EXACT name in the file, so the fix tightens the check
    without turning a met criterion into a gap. The precedent for reading the
    real tree is `test_generate_commands.py:24,186`.
    """
    relpath, _ = split_test_id(stored_id)
    assert (REPO_ROOT / relpath).is_file(), (
        f"{relpath} is gone, so this id's settlement needs rewriting, not this test relaxing"
    )

    assert named_tests.named_test_exists(REPO_ROOT, stored_id) is True


# --------------------------------------------------------------------------- #
# lg-carry-product-3191 AC7 — the jest branch reads one string twice, and the
# two readings must agree.
#
# `owed_test_resolves` selects the jest branch with
# `fix_coverage.JEST_TEST_REF.fullmatch` and checks containment on that
# match's `path` group, then hands the RAW pointer to
# `named_tests.named_test_exists`, which parses it again with
# `split_test_id`. Two readings of one string is the shape of the defect the
# ticket's own fix removed one layer up (and of lg-carry-product-3010's last
# commit one layer down), so while the second parse stays — changing
# `named_test_exists`'s signature is out of scope, it has three other callers
# — the agreement is what holds the seam: the containment question and the
# open must be about the same path, and the grammar's name and the searched
# name must be the same substring.
#
# Measured, not reasoned: these spellings agree today. This pins it.
# --------------------------------------------------------------------------- #

#: Pointers `JEST_TEST_REF` accepts, chosen for the characters the two readers
#: could disagree about. `::` is what `split_test_id` partitions on and what
#: the pytest branch rsplits on; `[` is what the pytest branch truncates at; a
#: backslash escape is the only two-character token in the name grammar;
#: inner padding is what a `.strip()` applied inside the quotes would eat; and
#: a leading-dot path segment is the dotfile shape the oracle repro used.
_AGREEING_JEST_POINTERS = [
    'a/f.test.ts::"x"',
    'a/f.spec.tsx::"a::y"',
    'a/f.test.ts::"a [draft] b"',
    'a/f.test.tsx::"a\\"b"',
    '.a/f.test.ts::"n"',
    'a/f.test.ts::"  pad  "',
]


@pytest.mark.parametrize(
    "pointer",
    _AGREEING_JEST_POINTERS,
    ids=["plain", "double-colon", "bracket", "backslash-escape", "dotfile-path", "inner-padding"],
)
def test_the_grammars_groups_and_the_parsers_split_agree_on_a_jest_pointer(pointer):
    """AC7. The write boundary's grammar and the use boundary's parser read the
    same path and the same name out of every pointer the grammar accepts.

    A table rather than one example, and named per case, because the two
    readers are written in different styles: the grammar reads a path by what
    characters a jest file name may hold, while `split_test_id` reads it as
    "everything before the first `::`, stripped". Those answers coincide only
    because a jest path cannot hold `:` and a jest name cannot hold a bare
    `"`; each row is a character where one reader might have treated the
    string differently from the other.

    Break pass: an implementation that passed `match.group('name')` to a
    containment check but the raw pointer to the read would satisfy a
    single-row version of this with `'a/f.test.ts::"x"'`, where every spelling
    collapses to the same answer. The rows that can actually diverge are
    `::` (a second separator), `[` (a pytest truncation rule), the escape (a
    two-character token), the padding (a strip) and the dotted path.
    """
    match = fix_coverage.JEST_TEST_REF.fullmatch(pointer)

    assert match is not None, (
        f"{pointer!r} must be a pointer the write boundary accepts, or this row "
        "pins the agreement of two readers about a string neither ever sees"
    )
    assert split_test_id(pointer) == (match.group("path"), match.group("name"))
