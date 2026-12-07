"""The pure vocabulary the extraction tiers share (lg-code-knowledge-281).

What a path's language is, and the shape of what an extractor returns. No
database, no git, no filesystem — this module is importable from the pure
dispatcher and from both tiers without any of them reaching the others.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath

from loregarden.models.domain.symbol_map_enums import (
    ExtractorTier,
    ParseStatus,
    SourceLanguage,
    SymbolKind,
)

#: Extension to language, first and only match. Anything absent is OTHER, and
#: an OTHER path is never opened — which is also why a binary path can never
#: raise a decode error.
_LANGUAGE_BY_SUFFIX = {
    ".py": SourceLanguage.PYTHON,
    ".pyi": SourceLanguage.PYTHON,
    ".ts": SourceLanguage.TYPESCRIPT,
    ".tsx": SourceLanguage.TSX,
}


def detect(path: str) -> SourceLanguage:
    """The language of a repo-relative path, by extension."""
    return _LANGUAGE_BY_SUFFIX.get(PurePosixPath(path).suffix, SourceLanguage.OTHER)


def tier_for(language: SourceLanguage) -> ExtractorTier:
    """Which tier claims a language.

    OTHER is answered by the regex tier declining it, so the row still records
    which extractor looked and said no.
    """
    if language is SourceLanguage.PYTHON:
        return ExtractorTier.PYTHON_AST
    return ExtractorTier.REGEX_FALLBACK


@dataclass(frozen=True)
class ExtractedSymbol:
    """One definition an extractor found, before it is a row."""

    name: str
    qualified_name: str
    kind: SymbolKind
    line: int
    parent: str = ""
    #: `sym1:<32 hex>` over this node's unparsed source (368), or "" for a
    #: tier that cannot bound a body. See `symbol_map.fingerprint`.
    fingerprint: str = ""


@dataclass(frozen=True)
class FileExtraction:
    """Everything one file contributes: its status, and its definitions.

    A failure is a value on this, never an exception out of `extract` — that
    is what lets 386 swap a tier without the build loop learning a new
    failure mode.
    """

    language: SourceLanguage
    extractor_tier: ExtractorTier
    parse_status: ParseStatus
    parse_error: str = ""
    symbols: list[ExtractedSymbol] = field(default_factory=list)


@dataclass(frozen=True)
class UnparsedFile:
    """One file the index holds no symbols for, and why.

    A detached frozen value for the same reason as `SymbolLocation`: a
    consumer handed a live `SymbolMapFile` would lazy-load through a closed
    session and get an exception where it expected a path.

    "Not parsed" rather than "failed": a file of a language no tier claims was
    never opened and is not a defect, and `is_parse_failure` is what separates
    the two. That distinction is why the row carries `parse_status` at all.
    """

    path: str
    language: SourceLanguage
    parse_status: ParseStatus
    parse_error: str

    @property
    def is_parse_failure(self) -> bool:
        """Self-scoped: did THIS file fail to parse?

        The counterpart to `ParseCoverage.scope_has_parse_failure`, which is
        container-scoped. A README nobody tried to read answers False here
        while the scope it sits in answers True there, and conflating the two
        is the reference finding's whole subject.
        """
        return self.parse_status is ParseStatus.PARSE_FAILED


@dataclass(frozen=True)
class ParseCoverage:
    """How much of the indexed set the index could actually read.

    Follows the convention `services/retrieval_basis.py` landed: a frozen
    value, separate counts rather than one that reads as "the scope was
    examined", arithmetic checked at construction, and a quantity nobody
    measured typed `None` rather than guessed at. The vocabulary differs
    because `retrieval_basis`' corpus/scanned/terms/legs describes a search
    over a memory store and says nothing about whether a file parsed.

    Four counts rather than one, because `ParseStatus` already refuses to
    collapse them: "we do not read this kind" (`unsupported`) and "we could
    not read it" (`parse_failed`) are different facts, and one counter for
    both hides whichever is smaller.

    It describes the **indexed** set only. `MapStatus.files_behind` says how
    many paths the index does not describe at all, and the two must never be
    conflated: a file the index has not reached yet is not a file that failed
    to parse.
    """

    #: Rows the index holds for this partition — `parsed + unsupported +
    #: parse_failed`. `None` on an arm where nothing was measured.
    files_in_scope: int | None
    #: Files an extractor read and understood.
    parsed: int | None
    #: Files of a language no tier claims, which are never opened.
    unsupported: int | None
    #: Files a tier tried to read and could not. The defect count.
    parse_failed: int | None

    def __post_init__(self) -> None:
        counts = {
            "files_in_scope": self.files_in_scope,
            "parsed": self.parsed,
            "unsupported": self.unsupported,
            "parse_failed": self.parse_failed,
        }
        measured = [name for name, value in counts.items() if value is not None]
        if measured and len(measured) != len(counts):
            # A total that nothing verified, wearing the shape of one that
            # was: `files_in_scope=3` beside `parse_failed=None` is read by
            # every consumer as "3 files, no failures".
            raise ValueError(
                "ParseCoverage is measured or unmeasured as a whole; the arithmetic cannot "
                f"be checked across a None. Measured: {sorted(measured)}"
            )
        if not measured:
            return
        for name, value in counts.items():
            if value is not None and value < 0:
                raise ValueError(f"{name} cannot be negative ({value})")
        parts = (self.parsed or 0) + (self.unsupported or 0) + (self.parse_failed or 0)
        if self.files_in_scope != parts:
            raise ValueError(
                f"files_in_scope ({self.files_in_scope}) must be parsed + unsupported + "
                f"parse_failed ({parts}): a total that does not equal its parts passes every "
                "renderer and every consumer"
            )

    @property
    def scope_has_parse_failure(self) -> bool | None:
        """Container-scoped: does the queried scope hold a file that failed?

        The counterpart to `UnparsedFile.is_parse_failure`, which is
        self-scoped. This is the predicate the reference finding's
        `ts_node_is_error` trap is about: every row in an answer can be fine
        while the scope the answer came from is incomplete.

        `None`, never `False`, when nothing was measured — `False` there would
        say "nothing in scope failed" about a scope nobody looked at, which is
        the reassuring false this exists to remove.
        """
        if self.parse_failed is None:
            return None
        return self.parse_failed > 0


#: What a read with no measurement at all reports: nobody looked, so every
#: count is `None` rather than the 0 that would claim a complete index.
UNMEASURED_COVERAGE = ParseCoverage(
    files_in_scope=None, parsed=None, unsupported=None, parse_failed=None
)
