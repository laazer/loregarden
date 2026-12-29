"""The predicate: how a document stands against the sources it derives from.

`state_for` is the only answer. It reads the stored anchor set, re-hashes every
anchored file against the checkout in front of it, re-resolves the body's own
citations, and returns one of five states. It reads
`document_anchorings.state` NEVER: that column is the STAMP the database's
CHECK constrains and the operator's queue reads, and serving it back as the
answer would be a cached verdict about a moment that has passed — the lie this
whole package exists to stop.

**THE EVALUATION ORDER IS FIXED, WORST FIRST.** A document can be several of
these at once, and which one it reports decides what an operator does next:

  1. the detector could not run                -> DETECTOR_UNAVAILABLE
  2. no anchoring row, a count of zero, or a
     stored anchor list that cannot be read    -> UNANCHORED
  3. an anchored path is gone                  -> SOURCE_GONE
  4. an anchored path's content hash differs   -> DRIFTED
  5. a cited path resolving to a tracked file
     that the stored anchor set does not hold,
     an unattested FOREIGN, or any AMBIGUOUS
     citation                                  -> UNANCHORED
  6. otherwise                                 -> FRESH

SOURCE_GONE outranks DRIFTED because it is sticky: no re-anchor clears it, only
editing the document, so reporting the drift first sends an operator to a
remedy that will be refused.

**FRESH IS NEVER COMPUTED AS "NO DRIFTS FOUND".** Over an empty anchor list
that formulation is vacuously true, and it is the entire defect: absence of
evidence reported as positive evidence. It is computed as *there is at least
one anchor* AND *every anchor was read* AND *every anchor matched* AND *every
local source the body cites is anchored* AND *no citation is
unresolved-and-unattested*.

**THE SET IS COMPARED, NOT COUNTED.** The stored anchors are re-hashed, and the
body's citations are re-resolved, but until a comparison between the two the
predicate can only find a source that MOVED — never one that was never anchored
at all. Three ways in, all reached by ordinary work and none by database
surgery: a citation FOREIGN at anchoring time resolves to a tracked file once
somebody adds that file; an anchor row is lost while `anchor_count` is
corrected to match the rows that remain (the registered invariant reconciles
the count against the ROWS, so 1 == 1 and it cannot see a deficient SET); and a
human's FOREIGN attestation is never revisited when the citation it covered
stops being foreign. In each the document derives from a local source nothing
anchors, which is defect 4 of the surveyed reference — "the anchor set excludes
files the prose itself declares load-bearing" — in our own code, and the
remedy for all three is the same re-anchor, so all three read UNANCHORED.

**It never raises, and it errs stale-side.** This runs inside stage-prompt
assembly for every stage of every ticket, so an exception out of it is a total
outage rather than a failed check. What it catches is named: `OSError` from the
filesystem and from git, and the parse errors from a stored row. NOT a bare
`Exception` — that buries a programming error as DETECTOR_UNAVAILABLE forever,
in which state every document reads "cannot check", nothing is ever wrong, and
no test fails.

Nothing here writes. The state is recomputed on every read and persisted
nowhere; `reanchor` is the only writer of a stamp.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from loregarden.config import settings
from loregarden.models.domain import Artifact
from loregarden.models.domain.document_anchor_enums import (
    AnchorDrift,
    CitationResolution,
    DocumentFreshness,
)
from loregarden.models.domain.document_anchor_tables import DocumentAnchor, DocumentAnchoring
from loregarden.services.document_anchors import citations, hashing
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: What a stored row failing to parse raises. Named so the catch below can say
#: what it is catching instead of reaching for `Exception`.
_PARSE_ERRORS = (ValidationError, ValueError)


class StoredBody(BaseModel):
    """Just enough of a document's `content_json` to re-derive its citations.

    Parsed here rather than through `ticket_documents.document_body`, which
    imports this module: the predicate is imported by the gate and by four read
    paths and may not be made to depend on any of them. Public because
    `reanchor` parses the same stored row for the same two fields, and two
    models over one payload disagree the day one of them is widened.
    """

    model_config = ConfigDict(extra="ignore")

    body: str = ""
    format: str = ""


@dataclass(frozen=True)
class _Resolved:
    """What a document body's own citations resolve to, here, right now.

    Read on EVERY arm that answers UNANCHORED, not only on the ones that got as
    far as comparing an anchor set. A document with no anchoring row is the
    day-one state of 1,452 of 1,930 documents and the per-document re-anchor is
    the only remedy shipped for it, so an arm that returns before resolving
    anything hands the client a payload it cannot tell apart from a document
    that genuinely cites nothing — and the client withholds the remedy.
    """

    foreign: tuple[str, ...] = ()
    ambiguous: tuple[str, ...] = ()
    #: The tracked paths the body's citations resolve to: exactly the anchor set
    #: a re-anchor would write this second. A SET of paths rather than a count,
    #: because the predicate has to COMPARE it against the stored anchors — a
    #: count can only say the two differ in size, and one of the three ways a
    #: document loses an anchor it needs (module docstring) keeps the count
    #: honest while the set is deficient.
    anchoring_paths: frozenset[str] = frozenset()
    #: "" when the body was read; else why it could not be, in its own words.
    problem: str = ""

    @property
    def anchorable(self) -> int:
        """How many anchors a re-anchor would write, derived from one place."""
        return len(self.anchoring_paths)


@dataclass(frozen=True)
class Drift:
    """One anchored file that no longer holds the bytes it was anchored to."""

    path: str
    drift: AnchorDrift


@dataclass(frozen=True)
class AnchorStatus:
    """What can honestly be said about the document just read.

    Every field is decided by the arm that returns it; none has a default that
    would let an arm nobody wrote inherit a claim it never measured — except
    the collections, whose empty value means "none found" rather than "not
    looked at", because `state` already carries whether anybody looked.
    """

    state: DocumentFreshness
    #: When the anchor set was written; None for a document never anchored.
    anchored_at: datetime | None
    #: How many sources this document is anchored to. 0 is UNANCHORED, always.
    anchor_count: int
    #: What MOVED, and nothing else. An entry that is not really drifted sends
    #: an operator to the wrong file; the unchanged ones are counted by
    #: `anchor_count`, not listed here.
    drifts: tuple[Drift, ...] = ()
    #: Cited paths resolving to no tracked file here, awaiting the per-document
    #: attestation that the prose derives from no local source.
    foreign_citations: tuple[str, ...] = ()
    #: Cited paths tail-matching more than one tracked file. No attestation
    #: clears one: the remedy is editing the body to name the full path.
    ambiguous_citations: tuple[str, ...] = ()
    #: How many of the body's OWN citations resolve to a file tracked here —
    #: how many anchors a re-anchor would write, right now. Distinct from
    #: `anchor_count`, which is how many were written at the last anchoring and
    #: is 0 for the whole day-one corpus. Without it a document citing two
    #: tracked files and a document citing nothing at all are byte-identical on
    #: the wire, and the client withholds the only remedy there is from the
    #: 1,452 documents that have one.
    anchorable_citation_count: int = 0
    #: Why the state is what it is, in the DETECTOR'S OWN WORDS — the OSError's
    #: message, the vanished path. The reference discarded its error and left a
    #: deleted file and an unreadable git reading identically; a constant
    #: sentence per state would do the same thing more neatly.
    reason: str = ""

    @property
    def foreign_citation_count(self) -> int:
        """The number the anchoring row stores, derived from one place."""
        return len(self.foreign_citations)


def is_document(artifact: Artifact) -> bool:
    """Whether *artifact* is a derived knowledge DOCUMENT rather than run output.

    A document is a `write_document` row: no run, and a markdown body. A run
    artifact — a log, a diff, a test result — derives from nothing and has no
    anchor set, so it is not asked about and never withheld. Naming the test
    here rather than at each reader keeps the three of them from drifting into
    three answers about one row.
    """
    if artifact.run_id is not None:
        return False
    try:
        return StoredBody.model_validate_json(artifact.content_json or "{}").format == "markdown"
    except ValidationError:
        # silent-ok: a row whose content is not a document object is not a document, which is the answer the caller asked for
        return False


def as_wire(status: AnchorStatus) -> dict[str, object]:
    """`status` in the shape the client reads off the row that carries the document.

    It RIDES IN ON THE ROW (the lg-code-knowledge-1149 precedent): the chip never
    asks for it, because a per-row query over a 525-row artifact feed is the
    design failing. Named once here so the artifact feed, the MCP tools and the
    re-anchor response cannot spell it three ways.
    """
    return {
        "state": status.state.value,
        "anchored_at": status.anchored_at.isoformat() if status.anchored_at else None,
        "anchor_count": status.anchor_count,
        "drifts": [{"path": drift.path, "drift": drift.drift.value} for drift in status.drifts],
        "foreign_citations": list(status.foreign_citations),
        "anchorable_citation_count": status.anchorable_citation_count,
        "reason": status.reason,
    }


def repo_root_for_read() -> Path:
    """The checkout a read path should compare against.

    `LOREGARDEN_REPO_ROOT` is read HERE, per call, and not through
    `settings.repo_root`, which pydantic-settings resolved once at import. An
    agent's MCP server is handed that variable pointing at the ticket's own
    worktree (`agents/mcp_context.py`), and comparing a ticket's documents
    against the primary checkout would answer about a tree the agent is not
    standing in.
    """
    named = os.environ.get("LOREGARDEN_REPO_ROOT")
    return Path(named) if named else settings.repo_root


class Detector:
    """One checkout's tracked set, read once and shared across documents.

    `document_index` asks about every document on a chain — the worst live
    chain holds 103 — and `git ls-files` once per document would make the check
    cost what the reference's whole argument says it must not.
    """

    def __init__(self, repo_root: Path | None) -> None:
        self.repo_root = repo_root
        self.unavailable = ""
        self.tracked: frozenset[str] = frozenset()
        if repo_root is None:
            self.unavailable = (
                "no checkout was named, so nothing could be compared against "
                "(LOREGARDEN_REPO_ROOT is unset)"
            )
            return
        try:
            self.tracked = citations.tracked_paths(repo_root)
        except OSError as exc:
            self.unavailable = str(exc)

    def _detector_unavailable(self, reason: str) -> AnchorStatus:
        logger.warning("Document freshness could not be determined: %s", reason)
        return AnchorStatus(
            state=DocumentFreshness.DETECTOR_UNAVAILABLE,
            anchored_at=None,
            anchor_count=0,
            reason=reason,
        )

    def state_for(self, session: Session, artifact: Artifact) -> AnchorStatus:
        """`state_for`'s body, with the tracked set already in hand."""
        if self.unavailable:
            return self._detector_unavailable(self.unavailable)
        assert self.repo_root is not None  # noqa: S101 - `unavailable` is set when it is None

        anchoring = session.execute(
            select(DocumentAnchoring).where(DocumentAnchoring.artifact_id == artifact.id)
        ).scalar_one_or_none()
        if anchoring is None:
            return self._unanchored(
                artifact, None, "this document has never been anchored to any source"
            )

        anchors = list(
            session.execute(
                select(DocumentAnchor).where(DocumentAnchor.anchoring_id == anchoring.id)
            ).scalars()
        )
        unreadable = _why_the_anchor_list_cannot_be_read(anchoring, anchors)
        if unreadable:
            return self._unanchored(artifact, anchoring.anchored_at, unreadable)

        try:
            drifts = self._compare(anchors)
        except OSError as exc:
            return self._detector_unavailable(str(exc))

        gone = [drift for drift in drifts if drift.drift is AnchorDrift.MISSING]
        if gone:
            return AnchorStatus(
                state=DocumentFreshness.SOURCE_GONE,
                anchored_at=anchoring.anchored_at,
                anchor_count=len(anchors),
                drifts=tuple(drifts),
                reason=(
                    "this document anchors a file that no longer exists: "
                    + ", ".join(drift.path for drift in gone)
                ),
            )

        resolved = self._resolve(artifact)
        if resolved.problem:
            return AnchorStatus(
                state=DocumentFreshness.UNANCHORED,
                anchored_at=anchoring.anchored_at,
                anchor_count=0,
                reason=resolved.problem,
            )
        foreign, ambiguous = resolved.foreign, resolved.ambiguous

        if drifts:
            return AnchorStatus(
                state=DocumentFreshness.DRIFTED,
                anchored_at=anchoring.anchored_at,
                anchor_count=len(anchors),
                drifts=tuple(drifts),
                foreign_citations=foreign,
                ambiguous_citations=ambiguous,
                anchorable_citation_count=resolved.anchorable,
                reason=", ".join(f"{drift.path} changed" for drift in drifts),
            )

        # AC6, and the one comparison the rest of the predicate cannot stand in
        # for: every cited path resolving to a tracked file here is a REQUIRED
        # anchor, so a derived path the stored set does not hold is a local
        # source this document derives from and nothing anchors. Read against
        # the anchor ROWS, not against `anchor_count` — the registered
        # invariant keeps that count equal to those rows, so it stays honest
        # about a set that is missing one.
        unanchored_sources = sorted(resolved.anchoring_paths - {anchor.path for anchor in anchors})
        unattested = foreign if anchoring.foreign_attested_at is None else ()
        if unattested or ambiguous or unanchored_sources:
            return AnchorStatus(
                state=DocumentFreshness.UNANCHORED,
                anchored_at=anchoring.anchored_at,
                anchor_count=len(anchors),
                foreign_citations=foreign,
                ambiguous_citations=ambiguous,
                anchorable_citation_count=resolved.anchorable,
                reason=_unresolved_reason(unattested, ambiguous, unanchored_sources),
            )

        # FRESH, stated as the conjunction rather than as the absence of
        # drifts: there IS at least one anchor (the count check above), every
        # one of them was read (no OSError escaped `_compare`), every one
        # matched (`drifts` is empty), every local source the body cites is in
        # the stored anchor set (`unanchored_sources` is empty), and nothing is
        # unresolved-and-unattested.
        return AnchorStatus(
            state=DocumentFreshness.FRESH,
            anchored_at=anchoring.anchored_at,
            anchor_count=len(anchors),
            foreign_citations=foreign,
            anchorable_citation_count=resolved.anchorable,
        )

    def _compare(self, anchors: Sequence[DocumentAnchor]) -> list[Drift]:
        """What moved, among the anchors. Raises `OSError` if one cannot be read."""
        moved: list[Drift] = []
        for anchor in anchors:
            if anchor.path not in self.tracked:
                moved.append(Drift(anchor.path, AnchorDrift.MISSING))
                continue
            assert self.repo_root is not None  # noqa: S101 - guarded by the caller
            target = self.repo_root / anchor.path
            if not target.is_file():
                moved.append(Drift(anchor.path, AnchorDrift.MISSING))
                continue
            if hashing.blob_hash(target.read_bytes()) != anchor.blob_hash:
                moved.append(Drift(anchor.path, AnchorDrift.CHANGED))
        return moved

    def _unanchored(
        self, artifact: Artifact, anchored_at: datetime | None, reason: str
    ) -> AnchorStatus:
        """UNANCHORED, carrying what the body's own citations still resolve to.

        The state is the same on both arms that reach here and so is the
        remedy; what differs is whether there is anything to re-anchor TO, and
        that is the one thing the client needs to decide whether to offer it.
        """
        resolved = self._resolve(artifact)
        return AnchorStatus(
            state=DocumentFreshness.UNANCHORED,
            anchored_at=anchored_at,
            anchor_count=0,
            foreign_citations=resolved.foreign,
            ambiguous_citations=resolved.ambiguous,
            anchorable_citation_count=resolved.anchorable,
            reason=resolved.problem or reason,
        )

    def _resolve(self, artifact: Artifact) -> _Resolved:
        """What *artifact*'s own body cites, resolved against this checkout.

        Never raises: a body that cannot be parsed comes back as a `problem`,
        because every caller here is already answering a question that must be
        a value (`state_for` runs inside stage-prompt assembly for every stage
        of every ticket).
        """
        try:
            parsed = StoredBody.model_validate_json(artifact.content_json or "{}")
            resolved = citations.resolve(parsed.body, self.tracked)
        except _PARSE_ERRORS as exc:
            return _Resolved(
                problem=f"this document's own body could not be read, so no anchor set "
                f"could be derived from it ({type(exc).__name__}: {exc})"
            )
        return _Resolved(
            foreign=tuple(c.token for c in resolved if c.resolution is CitationResolution.FOREIGN),
            ambiguous=tuple(
                c.token for c in resolved if c.resolution is CitationResolution.AMBIGUOUS
            ),
            # Keyed on the resolved PATH, not the token: a body routinely names
            # one file twice (in prose and in a code fence) and AC1 counts
            # sources, the same derivation `reanchor._derive` does.
            anchoring_paths=frozenset(
                c.path for c in resolved if c.resolution in citations.ANCHORING_RESOLUTIONS
            ),
        )


def _why_the_anchor_list_cannot_be_read(
    anchoring: DocumentAnchoring, anchors: Sequence[DocumentAnchor]
) -> str:
    """ "" when the stored anchor set can be trusted, else the reason it cannot.

    Three zero-evidence spellings land here and all three are UNANCHORED: a
    count of zero; a count that disagrees with the rows it counts (the
    denormalisation drifting, which `anchor_counts_match_their_anchor_rows`
    reconciles but which must not read as fresh in the meantime); and a row
    whose path or hash is blank, which is an entry nothing can be compared
    against.
    """
    if anchoring.anchor_count == 0 or not anchors:
        return "this document's anchoring records no anchors at all"
    if anchoring.anchor_count != len(anchors):
        return (
            f"this document's anchoring claims {anchoring.anchor_count} anchors and holds "
            f"{len(anchors)}, so the stored anchor set cannot be read"
        )
    blank = [anchor.id for anchor in anchors if not anchor.path or not anchor.blob_hash]
    if blank:
        return f"{len(blank)} stored anchor(s) name no path or no hash, so nothing can be compared"
    return ""


def _unresolved_reason(
    foreign: Sequence[str], ambiguous: Sequence[str], unanchored_sources: Sequence[str] = ()
) -> str:
    parts = []
    if unanchored_sources:
        parts.append(
            f"{len(unanchored_sources)} cited path(s) resolve to a file tracked here that this "
            f"document's anchor set does not hold, so it derives from a local source nothing "
            f"anchors: {', '.join(unanchored_sources)}"
        )
    if foreign:
        parts.append(
            f"{len(foreign)} citation(s) resolve to no file tracked here and nobody has "
            f"attested that they name another repository: {', '.join(foreign)}"
        )
    if ambiguous:
        parts.append(
            f"{len(ambiguous)} citation(s) match more than one tracked file, so which source "
            f"the prose derives from is not established: {', '.join(ambiguous)}"
        )
    return "; ".join(parts)


def state_for(session: Session, artifact: Artifact, repo_root: Path | None) -> AnchorStatus:
    """How *artifact* stands against *repo_root*. Returns a value; never raises."""
    return Detector(repo_root).state_for(session, artifact)


def states_for(
    session: Session, artifacts: Sequence[Artifact], repo_root: Path | None
) -> dict[str, AnchorStatus]:
    """`state_for` over a listing, reading the tracked set once for all of them."""
    detector = Detector(repo_root)
    return {artifact.id: detector.state_for(session, artifact) for artifact in artifacts}
