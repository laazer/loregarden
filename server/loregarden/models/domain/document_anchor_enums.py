"""Vocabulary for document anchoring (lg-code-knowledge-1189).

Its own module rather than a corner of `enums`, following the
`symbol_map_enums` precedent. Three closed sets, every member value a WIRE
format: the client reads them off the artifact row and agents read them over
MCP, so a member's value is not an implementation detail.

**Why five freshness members and not a boolean.** A boolean has to compute
"fresh" as *no drifts found*, and over an empty anchor list that is vacuously
true — absence of evidence reported as positive evidence, which is the whole
defect this ticket exists to close. Five members keep apart the four ways of
not being fresh, because their remedies differ: DRIFTED is re-anchored,
SOURCE_GONE is resolved by editing the document, UNANCHORED is anchored for the
first time (or has a citation attested), and DETECTOR_UNAVAILABLE is nobody
having looked at all.

**No member of `GroundingVerdict` is reused.** `MOVED` has no referent for a
file-content hash, and its `UNVERIFIABLE` folds "no index" together with
"detector down" — the two states AC10 exists to keep apart.
"""

from __future__ import annotations

from enum import StrEnum


class DocumentFreshness(StrEnum):
    """How a derived document stands against the sources it derives from.

    Ordered here worst-last for reading; the EVALUATION order is fixed in
    `services.document_anchors.freshness` and is not this declaration order.
    """

    #: Every anchor was read and every one matched, there is at least one of
    #: them, and no citation is unresolved-and-unattested. Never computed as
    #: "no drifts found".
    FRESH = "fresh"
    #: At least one anchored file's content hash differs from the stored one.
    DRIFTED = "drifted"
    #: No anchor set is established: no anchoring row, a count of zero, a
    #: stored anchor list that cannot be read, or an unattested FOREIGN or
    #: AMBIGUOUS citation. The day-one state of the whole corpus.
    UNANCHORED = "unanchored"
    #: An anchored path is no longer tracked or no longer on disk. Sticky: no
    #: re-anchor clears it, only editing the document.
    SOURCE_GONE = "source_gone"
    #: Nobody could look — no checkout to compare against, or a read that
    #: failed. Stale-side, never fresh, and computed rather than stored, so
    #: only a successful detector run replaces it.
    DETECTOR_UNAVAILABLE = "detector_unavailable"


class CitationResolution(StrEnum):
    """What a path-shaped token in a document body resolved to.

    `FOREIGN` is a RECORDED outcome and never an absence: a resolver that
    quietly required no anchor for an unresolvable path produces a document
    reporting fresh on a smaller count than it should have had, which is the
    headline defect at one remove.
    """

    #: The token is itself a tracked path.
    EXACT = "exact"
    #: The token tail-matches exactly one tracked path, on a segment boundary.
    SUFFIX_UNIQUE = "suffix_unique"
    #: It tail-matches more than one. No attestation clears this; the remedy is
    #: editing the body to name the full path.
    AMBIGUOUS = "ambiguous"
    #: It matches no tracked path here, so it names a file in another
    #: repository — 5,616 of 6,635 live citations, measured 2026-12-28.
    FOREIGN = "foreign"


class AnchorDrift(StrEnum):
    """How one anchored MOVED file stands against the checkout in front of us.

    Two members and not three. An `UNCHANGED` was declared here and emitted
    nowhere — `freshness._compare` lists only what moved, and
    `test_the_drift_list_names_only_what_actually_moved` is what holds it to
    that, because an entry that is not really drifted sends an operator to the
    wrong file. How much was CHECKED is `AnchorStatus.anchor_count`, which is
    one number rather than a list of every anchor repeated on every row of a
    525-row artifact feed.
    """

    CHANGED = "changed"
    MISSING = "missing"
