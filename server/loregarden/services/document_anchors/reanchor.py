"""The only writer of an anchor set, and the only writer of a `fresh` stamp.

Three refusals, in this order, and the order is the point:

1. **A vanished source is STICKY.** While any path on the EXISTING anchor rows
   is gone, the call is refused outright, naming the file and the remedy. The
   only resolution is editing the document so it no longer derives from that
   file. Checked FIRST so that an operator with no reason to give is told about
   the deleted file, rather than being told to supply a witness, supplying one,
   and being refused a second time having learned nothing.

   It reads the STORED anchors and never the body's new citation set
   (lg-code-knowledge-1189 A12): deriving it from the new set lets a body edit
   that merely renames the mention launder it clean, because the vanished path
   is then no longer cited and nothing refuses.

2. **The write cannot be empty, and a malformed entry refuses the whole write.**
   `AnchorWrite` declares its anchor list required, with no default and a
   minimum length of one, and forbids extra keys. One mistyped key is the
   reference's own defect: the entry is dropped and the count that remains is
   positive, non-zero, plausible, and smaller than it should have been.

3. **A re-anchor needs a WITNESS.** A new anchor set on a body whose content
   hash has not changed is accepted only alongside a recorded reason. The
   reference's re-anchor rewrote the hash block and the date and never read the
   prose — which is its "impossible to fake" claim failing on its own terms. The
   body hash here is recomputed from the STORED artifact row on every call, so a
   stale in-memory copy cannot stand in for the witness.

**One artifact per invocation.** No list, no glob, no ticket selector, no
all-drifted selector, no flag. The mass form of a stamp with no witness is one
command that launders a whole corpus back to fresh without a word of prose
changing, and it is forbidden by name (AC9). The test that holds this
enumerates every public callable here rather than spot-checking the one that
exists today, because what it guards against is the entry point a later ticket
adds.
"""

from __future__ import annotations

import logging
from pathlib import Path

from loregarden.models.domain import document_anchor_tables as anchor_tables
from loregarden.models.domain import tables as domain_tables
from loregarden.models.domain.document_anchor_enums import CitationResolution, DocumentFreshness
from loregarden.models.domain.enums import utcnow
from loregarden.services.document_anchors import citations, freshness, hashing
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlmodel import Session, select

# NOTE for anyone adding an import here: the tables and `Artifact` are reached
# through their MODULES rather than imported by name, because `SQLModel`
# subclasses `BaseModel` and AC4's test enumerates every Pydantic model this
# module declares. A bare `from ... import DocumentAnchoring` would put a table
# in that enumeration and the write payload's own rules would be asserted
# against the schema.

logger = logging.getLogger(__name__)

#: The refusal an operator reads when a source has vanished, in the words the
#: surface record fixes. It names the file and the remedy, because the remedy is
#: not the one the button they just pressed performs.
STICKY_REFUSAL = (
    "This document anchors a file that no longer exists: {path}. A vanished source "
    "cannot be re-anchored — edit the document so it no longer derives from that file."
)


class AnchorEntry(BaseModel):
    """One anchor on the write payload.

    `extra="forbid"` rather than the `extra="ignore"` several nearby models use
    deliberately: an unknown key here is a mistyped one, and ignoring it drops
    the entry from a count that then reads positive and plausible.
    """

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    blob_hash: str = Field(min_length=1)
    resolution: CitationResolution


class AnchorWrite(BaseModel):
    """The payload a re-anchor stores, validated before anything is written.

    The anchor list is REQUIRED, has no default of any kind, and holds at least
    one entry. `= []`, `| None = None` and `default_factory=list` are three
    spellings of the same hole: each of them lets the service construct an empty
    anchor set and store it as an anchoring that claims somebody looked.
    """

    model_config = ConfigDict(extra="forbid")

    anchors: list[AnchorEntry] = Field(min_length=1)
    body_hash: str
    #: Counted, never dropped. It is this number that blocks FRESH until the
    #: per-document attestation is recorded.
    foreign_citation_count: int


def _artifact_body(artifact: domain_tables.Artifact) -> str:
    """The document's markdown body, read back out of the stored row.

    Raises rather than returning "": an unreadable body and a body that cites
    nothing both derive an empty anchor set, and reporting the second sentence
    for the first would send an operator to add a citation to a document whose
    stored content is the actual problem.
    """
    try:
        return freshness.StoredBody.model_validate_json(artifact.content_json or "{}").body
    except ValidationError as exc:
        raise ValueError(
            f"Artifact {artifact.id} does not hold a readable document object, so its body "
            f"cannot be hashed and its citations cannot be resolved: {exc}"
        ) from exc


def _existing(session: Session, artifact_id: str) -> anchor_tables.DocumentAnchoring | None:
    return session.execute(
        select(anchor_tables.DocumentAnchoring).where(
            anchor_tables.DocumentAnchoring.artifact_id == artifact_id
        )
    ).scalar_one_or_none()


def _stored_anchors(session: Session, anchoring_id: str) -> list[anchor_tables.DocumentAnchor]:
    return list(
        session.execute(
            select(anchor_tables.DocumentAnchor).where(
                anchor_tables.DocumentAnchor.anchoring_id == anchoring_id
            )
        ).scalars()
    )


def _refuse_a_vanished_source(
    session: Session,
    anchoring: anchor_tables.DocumentAnchoring | None,
    detector: freshness.Detector,
) -> None:
    """Raise while any ALREADY-anchored source is gone from this checkout."""
    if anchoring is None:
        return
    root = detector.repo_root
    for anchor in _stored_anchors(session, anchoring.id):
        gone = anchor.path not in detector.tracked or (
            root is not None and not (root / anchor.path).is_file()
        )
        if gone:
            raise ValueError(STICKY_REFUSAL.format(path=anchor.path))


def _derive(detector: freshness.Detector, body: str) -> AnchorWrite:
    """The anchor set this body's own citations require, hashed against the tree.

    Validated on construction, so an empty derivation is refused here rather
    than being stored as an anchoring with a count of zero.
    """
    resolved = citations.resolve(body, detector.tracked)
    root = detector.repo_root
    assert root is not None  # noqa: S101 - the caller refuses an unavailable detector first
    # ONE ANCHOR PER FILE, not per citation (AC1: "a per-file CONTENT hash for
    # every source it depends on"). A body routinely names one file twice — as
    # `agents/prompt_blocks.py` in prose and as the full path in a code fence —
    # and those are two citations of ONE source. Keyed on the resolved path,
    # those collapse. Left per-citation, `anchor_count` counts tokens while
    # claiming to count sources: measured over the live corpus, one document
    # read 15 for 12 files. That number is the one the CHECK constrains, the
    # chip renders and the re-anchor queue sizes its work from, so an inflated
    # count is this ticket's own defect wearing a different hat — evidence
    # counted by its spelling rather than by what it is evidence of. It also
    # makes the drift list name the same file twice to whoever has to fix it.
    #
    # EXACT wins a tie: both resolutions name the same file and carry the same
    # hash, so only the recorded derivation differs, and the exact one is the
    # one a reader can check against the body without re-running the resolver.
    strongest: dict[str, CitationResolution] = {}
    for citation in resolved:
        if citation.resolution not in citations.ANCHORING_RESOLUTIONS:
            continue
        if strongest.get(citation.path) is not CitationResolution.EXACT:
            strongest[citation.path] = citation.resolution
    entries = [
        AnchorEntry(
            path=path,
            blob_hash=hashing.blob_hash((root / path).read_bytes()),
            resolution=resolution,
        )
        for path, resolution in strongest.items()
    ]
    foreign = [c for c in resolved if c.resolution is CitationResolution.FOREIGN]
    if not entries:
        raise ValueError(
            "This document cites no source file in this repository, so there is nothing "
            "to anchor it to. A document with no anchors is UNANCHORED; it is the write "
            "that cannot be empty."
        )
    return AnchorWrite(
        anchors=entries, body_hash=hashing.body_hash(body), foreign_citation_count=len(foreign)
    )


def _refuse_a_stamp_with_no_witness(
    anchoring: anchor_tables.DocumentAnchoring | None, payload: AnchorWrite, reason: str
) -> None:
    """Raise when the body did not change and nobody said why it is being re-anchored."""
    if anchoring is None:
        # The first anchoring of a document: there is no previous body hash for
        # a reason to witness, so there is nothing to ask for.
        return
    if anchoring.body_hash != payload.body_hash or reason.strip():
        return
    raise ValueError(
        "This document's body has not changed since it was last anchored, so a new anchor "
        "set would be a stamp with no witness. Record a reason (for example "
        "'formatting-only') saying why it is being re-anchored."
    )


def reanchor(
    session: Session,
    artifact_id: str,
    *,
    repo_root: Path,
    reason: str = "",
    foreign_attested: bool = False,
    actor: str = "",
) -> freshness.AnchorStatus:
    """Re-derive and store ONE document's anchor set. Returns its state afterwards.

    Raises `ValueError` on each of the three refusals above, having written
    nothing: "refused" has to mean nothing changed, not that an exception was
    raised after `anchored_at` had already moved the date the chip renders.
    """
    artifact = session.get(domain_tables.Artifact, artifact_id)
    if artifact is None:
        raise ValueError(f"Artifact not found: {artifact_id}")
    detector = freshness.Detector(repo_root)
    if detector.unavailable:
        raise ValueError(
            f"This document cannot be re-anchored because the detector could not run: "
            f"{detector.unavailable}"
        )

    anchoring = _existing(session, artifact_id)
    _refuse_a_vanished_source(session, anchoring, detector)
    payload = _derive(detector, _artifact_body(artifact))
    _refuse_a_stamp_with_no_witness(anchoring, payload, reason)

    if anchoring is None:
        anchoring = anchor_tables.DocumentAnchoring(artifact_id=artifact_id)
        session.add(anchoring)
        session.flush()
    else:
        for stale in _stored_anchors(session, anchoring.id):
            session.delete(stale)
        session.flush()

    anchoring.anchored_at = utcnow()
    anchoring.anchored_by = actor
    anchoring.body_hash = payload.body_hash
    anchoring.anchor_count = len(payload.anchors)
    anchoring.reanchor_reason = reason
    anchoring.foreign_citation_count = payload.foreign_citation_count
    if foreign_attested:
        anchoring.foreign_attested_at = utcnow()
        anchoring.foreign_attested_by = actor
    # The stamp starts at UNANCHORED and is replaced by what the detector then
    # says, so the row never passes through a `fresh` it has not earned — and
    # the CHECK never sees `fresh` beside a count of zero.
    anchoring.state = DocumentFreshness.UNANCHORED
    for entry in payload.anchors:
        session.add(
            anchor_tables.DocumentAnchor(
                anchoring_id=anchoring.id,
                path=entry.path,
                blob_hash=entry.blob_hash,
                resolution=entry.resolution,
            )
        )
    session.flush()

    status = detector.state_for(session, artifact)
    anchoring.state = status.state
    session.add(anchoring)
    session.commit()
    logger.info(
        "Re-anchored document %s to %d source(s): %s",
        artifact_id,
        len(payload.anchors),
        status.state.value,
    )
    return status
