"""What an implementer is told when the same code keeps coming back.

Every round on lmkr-deploy-product-36 named a real hole in
`task_execution_runtime`: credentials read without an environment check, then a
check that only looked for a run id, then a new config key with no check at
all. Each fix closed the case it was shown, and each cost an implement, a
verify and a review. The rounds were all in the prompt; nothing said they were
one problem.
"""

from __future__ import annotations

import re

from loregarden.models.domain import Ticket
from loregarden.services.rework_feedback import rework_rounds
from sqlmodel import Session

_SOURCE_FILE = re.compile(r"(?<![\w.-])(?:[\w.-]+/)*([\w-]+)\.(?:py|tsx?|jsx?|cjs|mjs|gd|rs|go)\b")
#: What `rework_context` appends after the reasons. Every round repeats the
#: criteria and the tests, so they say nothing about which code a round is on.
_APPENDED = re.compile(r"\n\n(?:Acceptance criteria reported unmet:|Tests that show the defect\.)")
_TEST_STEM = re.compile(r"^test_|_test$|^conftest$")
#: Names many packages reuse: two rounds citing one are not on the same code.
_COMMON_STEMS = frozenset({"__init__", "index", "types", "models", "utils", "main"})


def _reasons(context: str) -> str:
    return _APPENDED.split(context, maxsplit=1)[0]


def _source_stems(text: str) -> set[str]:
    return {
        stem
        for stem in _SOURCE_FILE.findall(text)
        if stem not in _COMMON_STEMS and not _TEST_STEM.search(stem)
    }


def repeated_modules(rounds: list[str]) -> dict[str, list[int]]:
    """Each source module the newest round is about that an earlier one was too, with its rounds.

    A round may write `runtime.py:434` and the next `runtime._merge(…)`, so a
    module any round names as a file is looked for by name in all of them.
    """
    reasons = [_reasons(text) for text in rounds]
    stems = set().union(*(_source_stems(text) for text in reasons)) if reasons else set()
    repeated: dict[str, list[int]] = {}
    for stem in sorted(stems):
        named = re.compile(rf"(?<![\w-]){re.escape(stem)}(?![\w-])")
        hits = [number for number, text in enumerate(reasons, start=1) if named.search(text)]
        if len(hits) > 1 and hits[-1] == len(reasons):
            repeated[stem] = hits
    return repeated


def repeat_notice(session: Session, ticket: Ticket, stage_key: str) -> str:
    """The instruction for a round on code an earlier round was already about, or ""."""
    # A hand-off rejects nothing. Blank rather than dropped: the numbers named
    # below are the ones the rounds carry in the prompt.
    repeated = repeated_modules(
        [
            "" if sent.handoff_to else sent.context
            for sent in rework_rounds(session, ticket, stage_key)
        ]
    )
    if not repeated:
        return ""
    named = "; ".join(
        f"`{stem}` in rounds {', '.join(map(str, hits))}" for stem, hits in repeated.items()
    )
    return (
        f"This code has been sent back before: {named}. The earlier fixes closed the case they "
        "were shown and left another way in. Before you edit, read those rounds together and "
        "list every path that reaches the problem, including any your last fix added. Put the "
        "rule in one place all of them go through, add a test for each path, and give the list "
        "in your report."
    )
