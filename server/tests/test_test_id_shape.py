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

import pytest
from loregarden.mcp.criterion_tools import CRITERION_TOOL_DEFINITIONS
from loregarden.mcp.tool_ids import McpTool
from loregarden.services import named_tests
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
