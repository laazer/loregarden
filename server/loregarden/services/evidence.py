"""Evidence artifacts — what a stage offers as proof, and what it proves it against.

A stage used to close on its own `outcome=pass`, with green tests as the only
corroboration. Tests passing says the code does what its tests say; it does not
say the feature works on the surface a user touches. Evidence is the record of
that second claim, stamped with the commit it was captured against so a verifier
can tell proof from a leftover.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    EvidenceKind,
    EvidenceStatus,
    ObservedRunKind,
    Ticket,
)
from loregarden.services.git.git_commit_push_service import head_commit_sha
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from loregarden.services.worktree_snapshot import TreeSnapshot, read_tree
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Kept as a name because this module's callers read it; the value is the
#: platform vocabulary, not a local one (613).
ARTIFACT_KIND = ArtifactKind.EVIDENCE

# What a piece of evidence is. Closed rather than free-form so a gate can ask
# "is there a real-surface proof for this commit?" and get a reliable answer.
# The kinds an agent may attach (`EvidenceKind` documents each).
EVIDENCE_KINDS = (
    EvidenceKind.TEST_RED_GREEN,
    EvidenceKind.REAL_SURFACE,
    EvidenceKind.VERIFY_VERDICT,
    EvidenceKind.FULL_SUITE_GREEN,
)

FULL_SUITE_EVIDENCE_KIND = EvidenceKind.FULL_SUITE_GREEN

#: The transition gate's commands, passed at a commit. Recorded only by the
#: orchestrator (`services.gates.gate_evidence`), from the evaluation it watched
#: return; never attachable by an agent, so it is not in `EVIDENCE_KINDS`.
STATIC_GATES_EVIDENCE_KIND = EvidenceKind.STATIC_GATES_GREEN

#: The one skill entitled to record `full_suite_green`. The prompt that tells a
#: run to record it (`CLIExecutor._full_suite_producer_note`) and the check that
#: refuses it from any other run (`full_suite_refusal`) both read this, so the
#: two cannot drift.
FULL_SUITE_SKILL = "run_tests"

#: Where the control plane keeps a record's own metadata inside `content_json`.
#: Reserved: an agent's content naming it is refused, so an agent cannot mark
#: its own record as observed. Not `evidence`: live agent content already uses it.
EVIDENCE_META_KEY = "_loregarden_evidence"


class ObservedRun(BaseModel):
    """The execution an evidence record rests on, that the control plane wrote."""

    kind: ObservedRunKind
    ref: str


class EvidenceMeta(BaseModel):
    """What the control plane recorded about a piece of evidence.

    Defaults describe a record written before this existed, or by an agent:
    established, and backed by no observed run, so a claim rather than proof.
    """

    status: EvidenceStatus = EvidenceStatus.ESTABLISHED
    observed: ObservedRun | None = None
    #: For `static_gates_green`: digest of the gate configuration it ran under
    #: (`services.gates.gate_evidence.gate_config_digest`).
    config_digest: str = ""
    #: The commands the check ran, as configured.
    commands: list[str] = Field(default_factory=list)
    #: Why it is not established: the failing or unavailable command's message.
    reason: str = ""
    #: Why a check that did not pass is not this ticket's to answer for, or "". Set when
    #: its gate let the ticket past a failure in other work (`gate_evidence.excuse_failed_gates`).
    excused: str = ""


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="ignore")

    meta: EvidenceMeta = Field(default_factory=EvidenceMeta, validation_alias=EVIDENCE_META_KEY)


@dataclass(frozen=True)
class EvidenceRecord:
    """An evidence artifact with its metadata read once."""

    artifact: Artifact
    meta: EvidenceMeta

    @property
    def established(self) -> bool:
        return self.meta.status is EvidenceStatus.ESTABLISHED


def evidence_meta(artifact: Artifact) -> EvidenceMeta:
    """The control plane's metadata on `artifact`, or the defaults when it has none."""
    try:
        return _Envelope.model_validate_json(artifact.content_json or "{}").meta
    except ValidationError:
        # The key is reserved and refused from agents, so a row that fails here
        # was written by hand or by a bug. Read as the defaults (established,
        # self-asserted: a claim, never proof) and say so.
        logger.warning(
            "evidence %s: unreadable %s metadata; reading it as an unbacked claim",
            artifact.id,
            EVIDENCE_META_KEY,
            exc_info=True,
        )
        return EvidenceMeta()


def resolve_head_sha(session: Session, ticket: Ticket) -> str:
    """HEAD of the ticket checkout (active worktree or workspace-root fallback), or ""."""
    workspace = workspace_for_ticket(session, ticket)
    if not workspace:
        return ""
    return head_commit_sha(resolve_ticket_root(session, ticket, workspace))


def evidence_for_commit(
    session: Session,
    ticket: Ticket,
    *,
    commit_sha: str = "",
    evidence_kind: str = "",
) -> list[Artifact]:
    """Established evidence on `ticket`, optionally narrowed to a commit and kind.

    Passing `commit_sha` is what makes this useful to a gate: evidence captured
    before the last source edit proves nothing about the code being gated. A
    record of a failed or unavailable attempt is not evidence and is left out.
    `evidence_kind` is as a stage's configuration spells it, so a kind no record
    carries is simply not found.
    """
    query = _evidence_query(ticket, commit_sha)
    if evidence_kind:
        query = query.where(Artifact.evidence_kind == evidence_kind)
    rows = session.exec(query).all()
    return [row for row in rows if evidence_meta(row).status is EvidenceStatus.ESTABLISHED]


def evidence_records(
    session: Session,
    ticket: Ticket,
    *,
    commit_sha: str = "",
    evidence_kind: EvidenceKind | None = None,
) -> list[EvidenceRecord]:
    """Every evidence record on `ticket`, whatever its status, oldest first.

    `evidence_for_commit` is the proof; this is the history, including the
    attempts that failed or could not be made.
    """
    query = _evidence_query(ticket, commit_sha)
    if evidence_kind is not None:
        query = query.where(Artifact.evidence_kind == evidence_kind)
    return [EvidenceRecord(row, evidence_meta(row)) for row in session.exec(query).all()]


def _evidence_query(ticket: Ticket, commit_sha: str):
    query = select(Artifact).where(
        Artifact.ticket_id == ticket.id,
        Artifact.kind == ARTIFACT_KIND,
    )
    if commit_sha:
        query = query.where(Artifact.commit_sha == commit_sha)
    return query.order_by(col(Artifact.created_at), col(Artifact.id))


def has_evidence(
    session: Session,
    ticket: Ticket,
    *,
    commit_sha: str = "",
    evidence_kind: str = "",
) -> bool:
    """Whether any matching evidence exists — the predicate a gate blocks on."""
    return bool(
        evidence_for_commit(session, ticket, commit_sha=commit_sha, evidence_kind=evidence_kind)
    )


def evidence_kinds_at_head(session: Session, ticket: Ticket, repo_root: Path) -> set[str]:
    """The evidence kinds proven for the *exact current tree* of `repo_root`."""
    return evidence_kinds_for_tree(session, ticket, read_tree(repo_root))


def evidence_kinds_for_tree(session: Session, ticket: Ticket, tree: TreeSnapshot) -> set[str]:
    """The evidence kinds proven for the tree `tree` describes: recorded at the
    current HEAD with a clean working tree.

    The clean-tree requirement closes the gap the commit stamp alone leaves:
    evidence is keyed only to HEAD, so an uncommitted edit would leave HEAD (and
    the evidence) unchanged while the tree a downstream stage sees is no longer
    the one that was proven. Empty when HEAD is unresolved or anything is dirty —
    the proof no longer covers what's there.

    Cleanliness is asked first because a dirty tree answers without HEAD at all.
    HEAD is the ticket checkout's (`resolve_head_sha`), the commit evidence is
    stamped with; the snapshot supplies it when it is of that same checkout,
    which on the dispatch path it always is.
    """
    # A tree we could not read is NOT a clean tree: `latest_records_at_head`
    # treats `dirty_paths` None (a git failure) as dirty, so evidence is never
    # accepted against a tree nobody inspected. The newest record of a kind
    # decides it, so a later failure at the same commit withdraws a pass.
    return {
        kind
        for kind, record in latest_records_at_head(session, ticket, tree).items()
        if record.established
    }


def ticket_head(session: Session, ticket: Ticket, tree: TreeSnapshot) -> str:
    """`resolve_head_sha`, answered from `tree` when it is of the same checkout."""
    workspace = workspace_for_ticket(session, ticket)
    if not workspace:
        return ""
    root = resolve_ticket_root(session, ticket, workspace)
    return tree.head_sha if root == tree.repo_root else head_commit_sha(root)


def full_suite_green_at_head(session: Session, ticket: Ticket, repo_root: Path) -> bool:
    """Whether the full suite is already proven green for the exact tree a stage
    is about to test — `full_suite_green` recorded at HEAD with a clean tree."""
    return FULL_SUITE_EVIDENCE_KIND in evidence_kinds_at_head(session, ticket, repo_root)


def latest_records_at_head(
    session: Session, ticket: Ticket, tree: TreeSnapshot
) -> dict[str, EvidenceRecord]:
    """The newest record of each kind at the current HEAD, for a clean tree only.

    Newest wins: a gate that failed at a commit and then passed at the same
    commit (a flaky command, a retry) is established there, and the reverse is
    not. Empty for a dirty or unreadable tree, where no commit describes it.
    """
    if tree.dirty_paths is None or tree.dirty_paths:
        return {}
    records = evidence_records(session, ticket)
    if not records:
        return {}
    head = ticket_head(session, ticket, tree)
    if not head:
        return {}
    latest: dict[str, EvidenceRecord] = {}
    for record in records:
        if record.artifact.commit_sha == head and record.artifact.evidence_kind:
            latest[record.artifact.evidence_kind] = record
    return latest


def non_passing_checks_at_head(
    session: Session, ticket: Ticket, tree: TreeSnapshot
) -> list[EvidenceRecord]:
    """Checks whose newest record against the exact current tree did not pass."""
    return [
        record
        for record in latest_records_at_head(session, ticket, tree).values()
        if not record.established
    ]


def full_suite_refusal(run_skill: str, *, stage_key: str) -> str:
    """Why a run on `run_skill` may not record `full_suite_green`, or "" when it may.

    `run_skill` is the skill the run was given (its own, else its agent's
    default), the same one the producer note is chosen by.
    """
    if run_skill == FULL_SUITE_SKILL:
        return ""
    return (
        f"{FULL_SUITE_EVIDENCE_KIND} is recorded only by a run on the {FULL_SUITE_SKILL!r} "
        f"skill, which runs the full suite; this run is stage {stage_key or 'none'!r} on "
        f"skill {run_skill or 'none'!r}. Record what you ran as test_red_green or in your "
        "stage report instead."
    )


def non_passing_checks_now(session: Session, ticket: Ticket) -> list[EvidenceRecord]:
    """`non_passing_checks_at_head` for the ticket's checkout as it stands now.

    Asks git only when some record on the ticket did not pass: this runs for
    every claimed pass, and most tickets have none.
    """
    if all(record.established for record in evidence_records(session, ticket)):
        return []
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        return []
    tree = read_tree(resolve_ticket_root(session, ticket, workspace))
    return non_passing_checks_at_head(session, ticket, tree)
