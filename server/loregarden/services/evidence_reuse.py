"""Whether a downstream stage may rely on recorded evidence, and why or why not.

The ledger used to be binary: a line appeared or it did not. A reviewer who
re-ran the gates could not tell "nothing was ever recorded" from "it was
recorded and refused", and neither could anyone measuring whether agents
ignore the ledger. `evidence_reuse` answers each kind in one sentence naming
the stamped and the current values, and the ledger, the ticket brief and the
assembly log all read that one answer.

A reusable record is either **proof** — it names a run the control plane
itself observed (`EvidenceMeta.observed`), so a later stage is told not to redo
it — or a **claim**: established by its producer's word alone, shown as such,
and never told to suppress a check.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ArtifactKind,
    EvidenceKind,
    GateOutcome,
    ObservedRunKind,
    Ticket,
)
from loregarden.services.evidence import (
    FULL_SUITE_EVIDENCE_KIND,
    STATIC_GATES_EVIDENCE_KIND,
    EvidenceRecord,
    evidence_records,
    ticket_head,
)
from loregarden.services.gates.gate_evidence import gate_config_digest
from loregarden.services.orchestration_profile import (
    GatesConfig,
    ProfileUnreadableError,
    resolve_orchestration_profile,
)
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from loregarden.services.worktree_snapshot import TreeSnapshot, read_tree
from pydantic import BaseModel, ValidationError
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: The kinds a downstream stage can reuse, most- to least load-bearing.
REUSABLE_KINDS: tuple[EvidenceKind, ...] = (
    STATIC_GATES_EVIDENCE_KIND,
    FULL_SUITE_EVIDENCE_KIND,
    EvidenceKind.REAL_SURFACE,
    EvidenceKind.TEST_RED_GREEN,
    EvidenceKind.VERIFY_VERDICT,
)

_SHORT = 12


@dataclass(frozen=True)
class ReuseDecision:
    """One kind's answer: may a later stage rely on it, as proof or as a claim, and why."""

    kind: EvidenceKind
    reusable: bool
    #: Reusable *and* backed by a run the control plane observed: a later stage
    #: is told not to redo it. A reusable record that is not proof is a claim.
    proof: bool
    reason: str
    #: The record the answer rests on (its commands, for `static_gates_green`).
    commands: tuple[str, ...] = ()


class _ContextRow(BaseModel):
    k: str
    v: str = ""


class _ContextContent(BaseModel):
    rows: list[_ContextRow] = []


def evidence_reuse(
    session: Session,
    ticket: Ticket,
    tree: TreeSnapshot,
    *,
    gates_now: GatesConfig | None,
) -> list[ReuseDecision]:
    """Every reusable kind's answer for the exact tree `tree` describes.

    `gates_now` is the gate configuration in force, or None when the profile
    could not be read, in which case no `static_gates_green` is honoured.
    """
    head = ticket_head(session, ticket, tree)
    return [
        _decide(
            session,
            ticket,
            kind,
            evidence_records(session, ticket, evidence_kind=kind),
            tree=tree,
            head=head,
            gates_now=gates_now,
        )
        for kind in REUSABLE_KINDS
    ]


def _decide(
    session: Session,
    ticket: Ticket,
    kind: EvidenceKind,
    records: Sequence[EvidenceRecord],
    *,
    tree: TreeSnapshot,
    head: str,
    gates_now: GatesConfig | None,
) -> ReuseDecision:
    if not records:
        return ReuseDecision(kind, False, False, f"never recorded: no {kind} for this ticket")
    latest = records[-1].artifact.commit_sha[:_SHORT] or "no commit"
    if tree.dirty_paths is None:
        return ReuseDecision(
            kind,
            False,
            False,
            f"recorded at {latest}, but the working tree could not be read, so no commit "
            "is known to describe it",
        )
    if tree.dirty_paths:
        return ReuseDecision(
            kind,
            False,
            False,
            f"recorded at {latest}, but the working tree has {len(tree.dirty_paths)} "
            "uncommitted path(s), so no commit describes it",
        )
    if not head:
        return ReuseDecision(
            kind, False, False, f"recorded at {latest}, but this checkout's HEAD could not be read"
        )
    at_head = [record for record in records if record.artifact.commit_sha == head]
    if not at_head:
        return ReuseDecision(
            kind,
            False,
            False,
            f"recorded at {latest}, superseded: HEAD is now {head[:_SHORT]}",
        )
    record = at_head[-1]
    where = head[:_SHORT]
    if not record.established:
        return ReuseDecision(
            kind,
            False,
            False,
            f"recorded at {where} as {record.meta.status.value}: "
            f"{record.meta.reason or 'no reason was recorded'}",
        )
    if kind == STATIC_GATES_EVIDENCE_KIND:
        refusal = _configuration_refusal(record, where, gates_now)
        if refusal:
            return ReuseDecision(kind, False, False, refusal)
    commands = tuple(record.meta.commands)
    backing, why_not = _observed_backing(session, ticket, record)
    if backing:
        return ReuseDecision(
            kind, True, True, f"established at {where}, observed: {backing}", commands
        )
    return ReuseDecision(
        kind,
        True,
        False,
        f"established at {where}, self-asserted by {_producer(session, record.artifact)}: "
        f"{why_not}",
        commands,
    )


def _configuration_refusal(
    record: EvidenceRecord, where: str, gates_now: GatesConfig | None
) -> str:
    stamped = record.meta.config_digest[:_SHORT] or "an unrecorded configuration"
    if gates_now is None:
        return (
            f"recorded at {where} under gate configuration {stamped}, but the profile in "
            "force could not be read"
        )
    now = gate_config_digest(gates_now)
    if record.meta.config_digest != now:
        return (
            f"recorded at {where} under gate configuration {stamped}, but the profile in "
            f"force is {now[:_SHORT]}: produced by a different configuration"
        )
    return ""


def _observed_backing(session: Session, ticket: Ticket, record: EvidenceRecord) -> tuple[str, str]:
    """(what the control plane observed, "") when the record names a real one, else ("", why)."""
    observed = record.meta.observed
    if observed is None:
        return "", "no run the control plane observed backs it"
    if observed.kind is ObservedRunKind.GATE_EVALUATION:
        context = session.get(Artifact, observed.ref)
        if (
            context is None
            or context.ticket_id != ticket.id
            or context.kind != ArtifactKind.CONTEXT
        ):
            return "", f"its observed gate evaluation {observed.ref} does not exist on this ticket"
        outcome = _context_outcome(context)
        if outcome != GateOutcome.PASSED.value:
            return "", (
                f"its observed gate evaluation {observed.ref} records {outcome or 'no outcome'}, "
                "not passed"
            )
        return f"gate evaluation {observed.ref} (passed)", ""
    return "", f"it names an observed run of unknown kind {observed.kind}"


def _context_outcome(context: Artifact) -> str:
    try:
        content = _ContextContent.model_validate_json(context.content_json or "{}")
    except ValidationError:
        logger.warning("gate evaluation %s: unreadable content", context.id, exc_info=True)
        return ""
    return next((row.v for row in content.rows if row.k == "Outcome"), "")


def _producer(session: Session, artifact: Artifact) -> str:
    run = session.get(AgentRun, artifact.run_id) if artifact.run_id else None
    if run is None:
        return "a writer with no run"
    return f"{run.agent_id} ({run.stage_key or 'no stage'})"


def gates_in_force(session: Session, ticket: Ticket) -> GatesConfig | None:
    """The gate configuration the ticket's workspace runs now, or None if unreadable."""
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        return None
    try:
        return resolve_orchestration_profile(workspace).gates
    except ProfileUnreadableError:
        logger.warning(
            "%s: orchestration profile unreadable; no static_gates_green is honoured",
            ticket.external_id,
            exc_info=True,
        )
        return None


def ticket_evidence_reuse(session: Session, ticket: Ticket) -> dict[str, object]:
    """`evidence_reuse` for a ticket's brief: each kind, whether it may be relied on, and why."""
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        return {"evidence_reuse": [], "evidence_reuse_error": "the ticket has no workspace"}
    tree = read_tree(resolve_ticket_root(session, ticket, workspace))
    decisions = evidence_reuse(session, ticket, tree, gates_now=gates_in_force(session, ticket))
    return {
        "evidence_reuse": [
            {key: value for key, value in asdict(decision).items() if key != "commands"}
            for decision in decisions
        ]
    }
