"""How a test asks "does this text name both test-id shapes?" — in one place.

Four places teach the vocabulary (`settle_criterion`'s description,
`unsettled_pass_message`'s retry text, `FINDING_SCHEMA['test']` /
`StageFinding.test`, `stage_report.Finding.test`'s `#:` comment) and three test
modules check them. A second copy of these predicates would drift, and a drifted
copy still passes its own assertions (lg-carry-product-3010 R1/R6).

The predicates are deliberately about SHAPE, not wording. The placeholder word
differs between sites that already read correctly (`path::name` on the domain
model, `path::test_name` in the tool description), and churning a `#:` comment
to match a constant character for character buys nothing. What must never drift
is that both forms are named and attributed to the right runner.
"""

from __future__ import annotations

import re

#: The pytest form: `path::` followed by a bare identifier, never a quote.
PYTEST_SHAPE = re.compile(r'path::(?!")\w')

#: The jest form: `path::` followed by the test's exact name, in quotes.
JEST_SHAPE = re.compile(r'path::"[^"\n]+"')

#: Words that turn a mention of jest into a claim that jest RUNS.
_RUN_CLAIM = re.compile(
    r"\b(run|runs|ran|support|supports|supported|accept|accepts|accepted)\b", re.I
)

#: The one thing that decides which shape actually runs, per workspace.
PREFIX_TABLE = "criterion_test_commands"
_CONDITIONAL = re.compile(rf"{PREFIX_TABLE}|prefix", re.I)


def names_both_shapes(text: str) -> bool:
    """True when ``text`` names the pytest form and the quoted jest form."""
    return bool(PYTEST_SHAPE.search(text) and JEST_SHAPE.search(text))


def missing_shapes(text: str) -> list[str]:
    """Which shapes ``text`` fails to name, for an assertion message."""
    absent = []
    if not PYTEST_SHAPE.search(text):
        absent.append("the pytest form `path::test_name`")
    if not JEST_SHAPE.search(text):
        absent.append('the jest form `path::"exact jest name"`')
    return absent


def unconditional_jest_run_claims(text: str) -> list[str]:
    """Sentences asserting jest RUNS without naming the prefix table that decides it.

    `OrchestrationProfile.criterion_test_commands` is `default_factory=list`, and
    three of four sibling profiles carry pytest prefixes only, so a sentence
    promising that jest runs is false in every workspace but loregarden. Naming
    the two SHAPES is honest; promising a runner is not.
    """
    offenders = []
    for sentence in re.split(r"(?<=[.;])\s+", text.strip()):
        if "jest" not in sentence.lower():
            continue
        if _RUN_CLAIM.search(sentence) and not _CONDITIONAL.search(sentence):
            offenders.append(sentence)
    return offenders


def attribute_comment(source: str, field_line: str) -> str:
    """The contiguous `#:` comment block directly above ``field_line``.

    `stage_report.Finding` documents its fields with `#:` comments, which cannot
    interpolate a constant and so are held by assertion instead (R6(d)).
    """
    lines = source.splitlines()
    index = next((i for i, line in enumerate(lines) if line.strip() == field_line.strip()), None)
    assert index is not None, f"no line {field_line!r} in the source read"
    block = []
    cursor = index - 1
    while cursor >= 0 and lines[cursor].strip().startswith("#:"):
        block.append(lines[cursor].strip().removeprefix("#:").strip())
        cursor -= 1
    return " ".join(reversed(block))
