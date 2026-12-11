"""A generated value is named beside the test that fails when it is stale (AC10).

windmill's `AGENTS.md` does this five times — "`mcpSessionGen.test.ts` fails
otherwise": "stale generated files give agents the wrong flags". This repo's
`AGENTS.md` did it zero times, which is why a scan that matched nothing must be
a FAILURE rather than a pass: "no findings" is otherwise reachable by having
nothing to check.

The sentence shape is the one the renderer emits, and prose that merely MENTIONS
a script does not match. A pattern anchored on the path alone would count every
reference to a generator as a compliant instruction, so the criterion would be
satisfied by text that tells nobody to run anything.

`services/named_tests.py:named_test_exists` is reused rather than
re-implemented: a second copy of that logic drifts from the one the criterion
gate uses, and then two surfaces disagree about whether a named test exists.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from loregarden.services.named_tests import named_test_exists

#: The documents an agent reads out of the worktree, so the ones whose generate
#: instructions nothing renders or checks for them.
DEFAULT_PATHS = ("AGENTS.md",)

#: What a command has to start with to be a command somebody runs.
_RUNNERS = ("python", "python3", "task", "npm", "npx", "uv", "./", "bash", "make")

#: "Re-run `<command>`" — an instruction, not a mention.
_INSTRUCTION_RE = re.compile(r"(?i:re-?run)\s+`(?P<command>[^`]+)`")

#: A test id, pytest or jest.
_TEST_ID_RE = re.compile(r"`(?P<test_id>[^`]*::[^`]*)`")


@dataclass(frozen=True)
class GenerateSentence:
    """One instruction to re-run a generator, and the test it names."""

    command: str
    #: "" when the instruction names no test — which is itself a finding.
    test_id: str = ""


def generate_sentences(text: str) -> list[GenerateSentence]:
    """Every re-run instruction in `text`, with the test id in the same sentence."""
    found: list[GenerateSentence] = []
    for line in text.split("\n"):
        for match in _INSTRUCTION_RE.finditer(line):
            command = match.group("command").strip()
            if not command.startswith(_RUNNERS):
                continue
            tail = line[match.end() :]
            test_id = ""
            named = _TEST_ID_RE.search(tail)
            if named:
                test_id = named.group("test_id").strip()
            found.append(GenerateSentence(command=command, test_id=test_id))
    return found


def generate_command_findings(root: Path, *, paths=DEFAULT_PATHS) -> list[str]:
    """What is wrong with the generate instructions at `root`. Empty means nothing is.

    A document that could not be read is a finding, not a pass: "could not read
    it" and "it was clean" must not produce the same answer.
    """
    root = Path(root)
    findings: list[str] = []
    sentences: list[GenerateSentence] = []
    for rel in paths:
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            findings.append(
                f"{rel} could not be read, so its generate instructions were not checked: {exc}"
            )
            continue
        for sentence in generate_sentences(text):
            sentences.append(sentence)
            if not sentence.test_id:
                findings.append(
                    f"{rel} tells a reader to re-run `{sentence.command}` and names no test that "
                    "fails while its output is stale"
                )
            elif not named_test_exists(root, sentence.test_id):
                findings.append(
                    f"{rel} names `{sentence.test_id}` beside `{sentence.command}`, and no test "
                    "of that name is in this checkout"
                )
    if not sentences and not findings:
        findings.append(
            "no generate instruction was matched in "
            + ", ".join(paths)
            + ": a scan that examined nothing is a failure, not a clean tree"
        )
    elif not sentences:
        findings.append(
            "zero generate instructions were matched, because the documents could not be read"
        )
    return findings
