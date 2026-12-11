"""A generated value is named beside the test that fails when it is stale (AC10).

windmill's AGENTS.md does this five times ('`mcpSessionGen.test.ts` fails
otherwise': 'stale generated files give agents the wrong flags'). This repo's
AGENTS.md does it zero times today, which is why
`test_zero_generate_sentences_is_a_failure` is load-bearing: a scan that matched
nothing must not read as a pass.

`services/named_tests.py:named_test_exists` is REUSED, not re-implemented. The
test that proves the reuse patches it and asserts the verdict moves.
"""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest
from loregarden.services.generate_commands import (
    GenerateSentence,
    generate_command_findings,
    generate_sentences,
)
from tests.repo_paths import REPO_ROOT
from tests.threshold_fixtures import write

REPO = Path(REPO_ROOT)

#: An instruction in the shape the renderer emits: the command, then the test
#: that fails while it is stale, then the reason.
GOOD = (
    "Re-run `python scripts/generate_threshold_docs.py` after editing a threshold; "
    "`server/tests/test_threshold_docs.py::test_generated_block_is_current` fails "
    "otherwise, because a stale block tells an agent the wrong number."
)
#: The same instruction with no test named.
NO_TEST = "Re-run `python scripts/generate_threshold_docs.py` after editing a threshold."
#: Prose that merely mentions a script, which is not an instruction to rerun it.
MERE_MENTION = (
    "The block is written by `scripts/generate_threshold_docs.py` through "
    "`scripts/managed_block.py`."
)


# --------------------------------------------------------------------------
# AC10 — parsing the sentences
# --------------------------------------------------------------------------


def test_a_renderer_shaped_sentence_parses_into_its_command_and_its_test():
    parsed = generate_sentences(GOOD)
    assert len(parsed) == 1
    assert isinstance(parsed[0], GenerateSentence)
    assert parsed[0].command == "python scripts/generate_threshold_docs.py"
    assert parsed[0].test_id == (
        "server/tests/test_threshold_docs.py::test_generated_block_is_current"
    )


def test_prose_that_merely_mentions_a_script_does_not_match():
    """AC10: 'prose that merely mentions a script does not match'.

    Weakness: a pattern anchored on the path alone counts every reference to the
    generator as a compliant instruction, so the criterion is satisfied by text
    that tells nobody to run anything.
    """
    assert generate_sentences(MERE_MENTION) == []


def test_an_instruction_with_no_test_is_parsed_and_carries_no_test_id():
    """The pair of the test above: the instruction IS found (so it can fail),
    while a bare mention is not found at all."""
    parsed = generate_sentences(NO_TEST)
    assert len(parsed) == 1
    assert parsed[0].test_id == ""


def test_sentences_are_found_across_a_whole_document():
    text = f"# Doc\n\n{MERE_MENTION}\n\n- {GOOD}\n\n- {NO_TEST}\n"
    assert len(generate_sentences(text)) == 2


def test_parsing_is_deterministic():
    assert generate_sentences(GOOD) == generate_sentences(GOOD)


# --------------------------------------------------------------------------
# AC10 — the findings, on fixtures
# --------------------------------------------------------------------------


def test_a_generate_instruction_without_its_test_fails(tmp_path):
    write(tmp_path, "AGENTS.md", f"# Fixture\n\n{NO_TEST}\n")
    findings = generate_command_findings(tmp_path, paths=("AGENTS.md",))
    assert findings, "an instruction naming no test must fail"
    assert "scripts/generate_threshold_docs.py" in " ".join(findings)


def test_a_renamed_named_test_fails(tmp_path):
    """AC10: the named test must resolve to a test PRESENT IN THE CHECKOUT."""
    write(tmp_path, "AGENTS.md", f"# Fixture\n\n{GOOD}\n")
    write(
        tmp_path,
        "server/tests/test_threshold_docs.py",
        "def test_generated_block_is_current():\n    pass\n",
    )
    assert generate_command_findings(tmp_path, paths=("AGENTS.md",)) == []

    write(
        tmp_path,
        "server/tests/test_threshold_docs.py",
        "def test_generated_block_is_up_to_date():\n    pass\n",
    )
    findings = generate_command_findings(tmp_path, paths=("AGENTS.md",))
    assert findings, "a renamed test must fail"
    assert "test_generated_block_is_current" in " ".join(findings)


def test_a_missing_test_file_fails(tmp_path):
    write(tmp_path, "AGENTS.md", f"# Fixture\n\n{GOOD}\n")
    assert generate_command_findings(tmp_path, paths=("AGENTS.md",))


def test_zero_generate_sentences_is_a_failure(tmp_path):
    """AC10: AGENTS.md has none today, and a scan that matched nothing must not
    read as a pass."""
    write(tmp_path, "AGENTS.md", f"# Fixture\n\n{MERE_MENTION}\n")
    findings = generate_command_findings(tmp_path, paths=("AGENTS.md",))
    assert findings
    assert any("no generate" in f.lower() or "zero" in f.lower() for f in findings), findings


def test_an_unreadable_document_is_a_finding_not_a_pass(tmp_path):
    """No silent failures: 'could not read it' must not produce the same answer
    as 'it was clean'."""
    findings = generate_command_findings(tmp_path, paths=("AGENTS.md",))
    assert findings
    assert any("AGENTS.md" in f for f in findings), findings


def test_named_test_resolution_is_reused_not_reimplemented(tmp_path):
    """AC10 names the function by hand: `services/named_tests.py:named_test_exists`,
    REUSED, not re-implemented.

    Patching it and watching the verdict move is the only way to assert reuse;
    a second copy of the same logic passes every other test in this module and
    then drifts from the one the criterion gate uses.
    """
    write(tmp_path, "AGENTS.md", f"# Fixture\n\n{GOOD}\n")
    write(
        tmp_path,
        "server/tests/test_threshold_docs.py",
        "def test_generated_block_is_current():\n    pass\n",
    )
    assert generate_command_findings(tmp_path, paths=("AGENTS.md",)) == []
    with mock.patch(
        "loregarden.services.generate_commands.named_test_exists", return_value=False
    ) as stub:
        assert generate_command_findings(tmp_path, paths=("AGENTS.md",))
    assert stub.called


# --------------------------------------------------------------------------
# AC10 — over the live checkout
# --------------------------------------------------------------------------


def test_every_generate_command_names_a_test_that_exists():
    assert generate_command_findings(REPO) == [], generate_command_findings(REPO)


def test_the_live_checkout_carries_at_least_one_generate_sentence():
    """The detector behind the zero: AGENTS.md carried none before this ticket,
    so 'no findings' must not be reachable by having nothing to check."""
    text = (REPO / "AGENTS.md").read_text(encoding="utf-8")
    assert generate_sentences(text), "AGENTS.md names no generator with its test"


@pytest.mark.parametrize("path", ["AGENTS.md"])
def test_every_named_test_in_the_live_checkout_resolves(path: str):
    from loregarden.services.named_tests import named_test_exists

    text = (REPO / path).read_text(encoding="utf-8")
    for sentence in generate_sentences(text):
        assert sentence.test_id, sentence
        assert named_test_exists(REPO, sentence.test_id), sentence.test_id
