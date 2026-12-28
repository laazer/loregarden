"""Which names a ticket's own text asks the brief to localize (VL R1).

The source text is the ticket's title, description and acceptance criteria.
Extraction is deliberately narrow and the rejections are deliberately blunt:
measured over the 300 most recent open tickets, the three most frequent
backticked tokens in the whole corpus are `finding`, `loregarden_read_artifact`
and `loregarden_list_artifacts` — all three from the auto-generated prior-art
boilerplate, none of them a repository symbol. A brief that spends its budget
on those is worse than no brief, because the implementer reads it as the
harness's answer to "where does this live".
"""

from __future__ import annotations

import builtins
import keyword
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

#: A backticked token shaped like an identifier, e.g. `apply_stage_route`.
#: The same shape as `services/code_map.py`'s `_SYMBOL`, copied rather than
#: imported: that constant is module-private and scoped to AGENTS.md parsing,
#: and importing it would tie this extraction to that parser's next change.
_SYMBOL = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*)`")
#: A backticked path with a file extension, the shape of `code_map.py`'s `_PATH`.
_PATH = re.compile(r"`([\w./-]+\.(?:py|ts|tsx|md|json|yaml|yml))`")

#: The auto-generated section R1 cuts, and everything after it in the field
#: that carries it. Per field rather than over the concatenation: the control
#: plane appends this block to the *description*, and cutting the whole source
#: text at it would throw away acceptance criteria the ticket still names.
PRIOR_ART_HEADING = "## Prior art — moved to a document"

#: Control-plane MCP tool names. Never repository symbols, and the boilerplate
#: above makes them the most frequent backticked tokens in the corpus.
MCP_TOOL_PREFIX = "loregarden_"

#: Below this a token is punctuation with a backtick round it.
MIN_NAME_CHARS = 3

#: R1's cap, which covers the measured p90 of 11 backticked tokens per ticket.
MAX_CANDIDATES = 12

#: Ticket-workflow vocabulary. Every one of these is a word this control plane's
#: own prose uses constantly and none of them names code.
WORKFLOW_VOCABULARY = frozenset(
    {
        "blocked",
        "running",
        "ready",
        "parked",
        "pass",
        "fail",
        "finding",
        "decision",
        "work",
        "reason",
        "main",
        "done",
    }
)

#: Python keywords, Python builtins and the vocabulary above.
STOPWORDS = frozenset(keyword.kwlist) | frozenset(dir(builtins)) | WORKFLOW_VOCABULARY


@dataclass(frozen=True)
class Candidate:
    """One name the ticket backticked, with where it first said it.

    `first_at` is a character offset into the source text, which is R1's third
    tie-break. It is kept rather than recomputed so the rank order is total
    without a second pass over the prose.
    """

    name: str
    #: True when the token is a path (`services/code_map.py`) rather than an
    #: identifier. A path pins the file itself; it resolves to no symbol.
    is_path: bool
    first_at: int


@dataclass(frozen=True)
class Extraction:
    """The candidates, and how many backticked tokens were refused."""

    candidates: tuple[Candidate, ...]
    rejected: int


def _escapes_the_checkout(path: str) -> bool:
    """Whether *path* is shaped to point outside the repository.

    Refused here, at the boundary where ticket text becomes a candidate, as
    well as at the readers: `containment.inside` is what actually protects the
    filesystem, but a candidate that could never be legal has no business
    taking one of R1's 12 slots or appearing in the brief at all.
    """
    pure = PurePosixPath(path)
    return pure.is_absolute() or ".." in pure.parts


def _cut_prior_art(field: str) -> str:
    return field.split(PRIOR_ART_HEADING, 1)[0]


def source_text(title: str, description: str, criteria: list[str]) -> str:
    """R1's source text: title, description and every criterion, boilerplate cut."""
    fields = [title or "", description or "", *(criteria or [])]
    return "\n".join(_cut_prior_art(field) for field in fields)


def _rejects(name: str, path_names: frozenset[str]) -> bool:
    """Whether R1 refuses *name*, in R1's own order."""
    if name.startswith(MCP_TOOL_PREFIX):
        return True
    if name in STOPWORDS:
        return True
    if len(name) < MIN_NAME_CHARS:
        return True
    # R1's reason for this rule is "the path already carries it", which holds of
    # the stem: no token matching `[A-Za-z_][A-Za-z0-9_]*` can equal a basename
    # with its extension, so the literal reading would do nothing at all.
    return name in path_names


def extract(text: str) -> Extraction:
    """Every candidate *text* names, in R1's order of refusal.

    First appearance wins for a token said twice, so the rank order's third
    tie-break is the one the ticket's own prose implies.
    """
    paths: dict[str, int] = {}
    refused_paths: set[str] = set()
    for match in _PATH.finditer(text):
        token = match.group(1)
        if _escapes_the_checkout(token):
            refused_paths.add(token)
            continue
        paths.setdefault(token, match.start())
    path_names = frozenset(
        {PurePosixPath(path).stem for path in paths} | {PurePosixPath(path).name for path in paths}
    )

    names: dict[str, int] = {}
    refused: set[str] = set()
    for match in _SYMBOL.finditer(text):
        token = match.group(1)
        if token in names or token in refused:
            continue
        if _rejects(token, path_names):
            refused.add(token)
            continue
        names[token] = match.start()

    candidates = [Candidate(name=name, is_path=True, first_at=at) for name, at in paths.items()]
    candidates += [Candidate(name=name, is_path=False, first_at=at) for name, at in names.items()]
    ordered = tuple(sorted(candidates, key=lambda candidate: candidate.first_at))
    return Extraction(candidates=ordered, rejected=len(refused) + len(refused_paths))
