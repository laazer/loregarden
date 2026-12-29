"""Vocabulary for the per-workspace symbol map (lg-code-knowledge-281).

Its own module rather than a corner of `enums`, following the
`merge_queue_enums` precedent. Eight closed sets. The
five stored as TEXT are read by the consumer tickets (282, 283, 284, 300,
304), so each member value is a wire format and not an implementation detail;
the three that are never stored (`ChangedPathsOutcome` and `RefreshFailure`
from lg-code-knowledge-284, `GroundingVerdict` from lg-code-knowledge-368)
are closed vocabularies all the same, and a string in their place is what
`py-organization` exists to stop.
"""

from __future__ import annotations

from enum import StrEnum


class SymbolKind(StrEnum):
    """What a recorded definition is.

    `METHOD` exists beside `FUNCTION` so a lookup can tell a method from a
    free function of the same name; `parent` on the row carries which class.
    """

    CLASS = "class"
    FUNCTION = "function"
    METHOD = "method"
    CONSTANT = "constant"
    INTERFACE = "interface"
    TYPE_ALIAS = "type_alias"
    ENUM = "enum"
    VARIABLE = "variable"


class SourceLanguage(StrEnum):
    """What a tracked path is, decided by extension and nothing else.

    `OTHER` is a recorded answer, not an absence: a path present-but-unsupported
    and a path missing from the map must not read the same way.
    """

    PYTHON = "python"
    TYPESCRIPT = "typescript"
    TSX = "tsx"
    OTHER = "other"


class ExtractorTier(StrEnum):
    """How strong a claim a row is.

    A 281-era TypeScript node comes from a line-anchored regex and is visibly
    a weaker claim than a parsed one; 386 adds `TREE_SITTER` beside these, and
    a new `StrEnum` member needs no migration.
    """

    PYTHON_AST = "python_ast"
    REGEX_FALLBACK = "regex_fallback"


class ParseStatus(StrEnum):
    """Why a file row holds the symbols it holds — or holds none.

    "We do not read this kind" and "we could not read it" are different facts.
    One counter for both hides whichever is smaller.
    """

    PARSED = "parsed"
    UNSUPPORTED_LANGUAGE = "unsupported_language"
    PARSE_FAILED = "parse_failed"


class Freshness(StrEnum):
    """Whether the stored line numbers describe the tree the caller is on.

    Four-valued and never a bool: no partition, a sha mismatch, a peer
    writing this index right now and a genuine zero hit would otherwise all
    arrive as an empty list. Four members, and a dirty working tree is not a
    fifth: this comparison is an indexed sha against live HEAD, which cannot
    see an uncommitted edit, and `test_verified_locations_grep.py:286-290`
    pins MATCHES on a dirty tree deliberately.

    `BUILDING` is reachable rather than vocabulary: lg-code-knowledge-284
    stamps `symbol_map_partitions.refresh_started_at` before any row is
    written and clears it on commit, so a reader entering while a peer
    refreshes the same partition sees it.

    **Two axes, and the paragraph above is about only one of them.** That
    argument — four, and a dirty working tree is not a fifth — is about the
    COMPARISON axis: what an indexed sha against live HEAD can and cannot
    see. `BUILDING` was never on that axis. It is on the BUILD-STATE axis:
    what the writer of these rows was doing when it last touched them, which
    the comparison cannot answer at all. `interrupted` and
    `interrupted_after_publishing` (lg-code-knowledge-1149) are two more
    positions on that same build-state axis, not a fifth comparison. Reading
    the first paragraph as forbidding them is reading an argument about one
    axis as a cap on the other, and the members below are reachable for the
    same kind of reason `BUILDING` is: a refresh killed outright skips the
    `except BaseException` that clears its stamp, so `refresh_started_at`
    outlives the writer that set it, and without these two every later read
    of that checkout says `building` forever about a process that is gone.
    """

    MATCHES = "matches"
    SHA_MISMATCH = "sha_mismatch"
    NO_PARTITION = "no_partition"
    BUILDING = "building"
    #: A stamp with no live writer over a partition holding NO file rows: a
    #: generation that published nothing, so there is nothing to serve.
    INTERRUPTED = "interrupted"
    #: The same stamp over a partition that DOES hold a committed generation:
    #: work that may have landed, neither done nor failed. The ordinary shape
    #: — a seeded partition commits its rows before the pass that was killed
    #: ever stamped.
    INTERRUPTED_AFTER_PUBLISHING = "interrupted_after_publishing"


class MapOutcome(StrEnum):
    """What a localisation read ACHIEVED, as one name a consumer can branch on.

    Beside `Freshness` because it is derived from it: `Freshness` says whether
    the index describes the tree in front of the caller, and this says what
    the read therefore managed to establish. Three members and not four — a
    read either answered, answered out of an index describing another commit,
    or established nothing at all.

    **Not `RetrievalEmptiness`.** That vocabulary is about a TEXT search over a
    corpus: its `NO_TERMS` and `NO_OVERLAP` have no meaning for a symbol
    lookup, which tokenises nothing and has no corpus to overlap with. A
    shared enum would have four members that can never occur on this path and
    would invite a consumer to handle them.

    The distinction that earns the enum is `ANSWERED` with no rows: a current
    index that does not hold the name HAS answered, and that is the one case
    `if rows:` gets wrong.
    """

    #: The index described this commit, so its answer — rows or no rows — is
    #: an answer about this commit.
    ANSWERED = "answered"
    #: Rows came back, out of an index that is stale or still being built. A
    #: real answer with a real caveat, not a failure.
    DEGRADED = "degraded"
    #: Nothing was established: no partition at all, or no rows under an index
    #: that describes a commit the caller has moved past. An absent name under
    #: a foreign commit has said nothing about this one.
    COULD_NOT_ANSWER = "could_not_answer"


class GroundingVerdict(StrEnum):
    """Whether an anchored claim still describes the code in front of a reader.

    Five states, not four (D3). UNVERIFIABLE is not a fifth kind of drift: it
    means NO VERDICT WAS COMPUTED — no partition for this checkout, a sha
    mismatch, a stored scheme prefix this build does not compute, or an
    extractor tier that produces no fingerprint. Collapsing any of those into
    MISSING would report a deletion nobody observed.

    Claim-level severity, worst first:
    MISSING > CHANGED > UNVERIFIABLE > MOVED > GROUNDED. UNVERIFIABLE above
    MOVED is D4's fail-safe direction — an anchor nothing could decide must
    not be swallowed by a sibling that merely moved.
    """

    GROUNDED = "grounded"
    MOVED = "moved"
    CHANGED = "changed"
    MISSING = "missing"
    UNVERIFIABLE = "unverifiable"


class ChangedPathsOutcome(StrEnum):
    """Whether `sources.changed_paths` answered, and if not, why not.

    Closed and three-valued because the one answer it may never give is a
    failure wearing the shape of success. An empty changed-set under a failed
    `git diff` re-stamps the sha onto a map describing another tree, and the
    reader then answers MATCHES with every line number wrong — strictly worse
    than no map, because the designed grep fallback never fires.
    """

    OK = "ok"
    #: The stored base is not something this checkout can diff a tree against
    #: (force-pushed away, garbage-collected, a copied database). Recoverable:
    #: the refresh rebuilds and re-stamps a sha it has actually read.
    BASE_UNUSABLE = "base_unusable"
    #: git ran and failed for any other reason. The stored sha is left alone.
    GIT_FAILED = "git_failed"


class RefreshFailure(StrEnum):
    """Why a refresh declined, as a value a consumer can branch on.

    Never an exception class name and never a traceback string: the run-log
    line (lg-code-knowledge-2731) and the degrade path both have to switch on
    this, and a message is not a vocabulary.
    """

    GIT_FAILED = "git_failed"
    UNBORN_HEAD = "unborn_head"
    INTERPRETER_TOO_OLD = "interpreter_too_old"
    UNEXPECTED = "unexpected"


__all__ = [
    "ChangedPathsOutcome",
    "ExtractorTier",
    "Freshness",
    "GroundingVerdict",
    "MapOutcome",
    "ParseStatus",
    "RefreshFailure",
    "SourceLanguage",
    "SymbolKind",
]
