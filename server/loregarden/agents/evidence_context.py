"""The evidence ledger surfaced to a downstream *consumer* agent.

Commit-scoped evidence recorded by upstream stages is otherwise invisible to the
agents that could act on it. This block hands a downstream agent the proof that
already holds for the exact current tree, so it can rely on it instead of
re-deriving — the reviewer that need not re-run the static gates or a suite
already green, the gate that can see the change was exercised on its real
surface.

Only **proof** tells an agent to stop redoing something: a record backed by a
run the control plane observed (`services.evidence_reuse`). A record resting on
its producer's word alone is listed separately, as a claim to check.

It is a *consumer* view: producing evidence stays stage-specific (each stage
records what it proved). And it is deliberately withheld from the verifier — a
verifier told what was already concluded becomes a reader of that reasoning
rather than an independent check, the exact failure `build_verify_context`
exists to prevent.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from loregarden.models.domain import EvidenceKind, Ticket
from loregarden.services.evidence import (
    FULL_SUITE_EVIDENCE_KIND,
    FULL_SUITE_SKILL,
    STATIC_GATES_EVIDENCE_KIND,
)
from loregarden.services.evidence_reuse import ReuseDecision, evidence_reuse, gates_in_force
from loregarden.services.orchestration_profile import GatesConfig
from loregarden.services.worktree_snapshot import TreeSnapshot
from sqlmodel import Session

logger = logging.getLogger(__name__)


def _static_gates_line(decision: ReuseDecision) -> str:
    commands = "; ".join(f"`{command}`" for command in decision.commands)
    return (
        f"The transition gate's checks passed at this commit: {commands}. Do not re-run "
        "them. If you edit anything, the orchestrator runs them again at the next stage "
        "boundary."
    )


# What each kind of proof lets a downstream consumer stop redoing.
_PROOF_LINES: dict[EvidenceKind, Callable[[ReuseDecision], str]] = {
    STATIC_GATES_EVIDENCE_KIND: _static_gates_line,
    FULL_SUITE_EVIDENCE_KIND: lambda _: (
        "The full regression suite passed. Do not re-run it — review the change and run "
        "only fast static checks. If you edit anything, this no longer holds: re-run the "
        "full suite before reporting `pass`."
    ),
    EvidenceKind.REAL_SURFACE: lambda _: (
        "The change was exercised on the real surface a user touches, with the output "
        "captured — you can rely on that capture rather than re-running it."
    ),
    EvidenceKind.TEST_RED_GREEN: lambda _: "A red-to-green test was captured for this change.",
    EvidenceKind.VERIFY_VERDICT: lambda _: (
        "An independent verifier already recorded a verdict for this commit."
    ),
}

# What each kind says when only its producer vouches for it.
_CLAIM_NOUNS: dict[EvidenceKind, str] = {
    STATIC_GATES_EVIDENCE_KIND: "the static gates passing",
    FULL_SUITE_EVIDENCE_KIND: "the full regression suite passing",
    EvidenceKind.REAL_SURFACE: "a capture from the real surface",
    EvidenceKind.TEST_RED_GREEN: "a red-to-green test",
    EvidenceKind.VERIFY_VERDICT: "a verifier's verdict",
}


def build_evidence_ledger(
    session: Session,
    ticket: Ticket,
    tree: TreeSnapshot,
    *,
    is_verify: bool,
    gates_now: GatesConfig | None,
) -> str:
    """Reusable proof (and recorded claims) for the exact current commit, or "".

    Empty for a verifier (independence must not be primed), and empty when
    nothing reusable is recorded for the current clean tree. Every kind's
    answer, reusable or not, is logged with its reason.
    """
    if is_verify:
        return ""
    decisions = evidence_reuse(session, ticket, tree, gates_now=gates_now)
    for decision in decisions:
        logger.info(
            "%s evidence ledger: %s %s — %s",
            ticket.external_id,
            decision.kind,
            "proof" if decision.proof else ("claim" if decision.reusable else "not reusable"),
            decision.reason,
        )
    proof = [f"- {_PROOF_LINES[d.kind](d)}" for d in decisions if d.proof]
    claims = [
        f"- Claimed, not observed: {_CLAIM_NOUNS[d.kind]}, recorded {d.reason}. Treat it as "
        "a claim and check it yourself if your verdict rests on it."
        for d in decisions
        if d.reusable and not d.proof
    ]
    if not proof and not claims:
        return ""
    lines: list[str] = []
    if proof:
        lines += [
            "Already established for the exact current commit (clean working tree). Rely on",
            "these rather than re-deriving them; any edit you make invalidates them.",
            "",
            *proof,
        ]
    if claims:
        lines += [
            *([""] if proof else []),
            "Recorded for the exact current commit, but by their producer's word alone:",
            "",
            *claims,
        ]
    return "\n".join(lines)


def ticket_evidence_ledger(
    session: Session, ticket: Ticket, tree: TreeSnapshot, *, is_verify: bool
) -> str:
    """`build_evidence_ledger` against the gate configuration the ticket's workspace runs now."""
    if is_verify:
        return ""
    return build_evidence_ledger(
        session, ticket, tree, is_verify=False, gates_now=gates_in_force(session, ticket)
    )


def full_suite_producer_note(skill_name: str) -> str:
    """Tell the stage that runs the full suite to record a green run as
    reusable, commit-scoped evidence, or "" for any other stage.

    The *consumer* side — a later stage reusing this instead of re-running —
    is `ticket_evidence_ledger` above, not here.
    """
    if skill_name != FULL_SUITE_SKILL:
        return ""
    return (
        "When the full suite passes, record it as reusable proof so a later stage "
        "need not re-run it: call `loregarden_attach_evidence` with "
        f"`evidence_kind: {FULL_SUITE_EVIDENCE_KIND}` (the commit is stamped "
        "server-side). Do this only for a genuinely green full run — not a partial "
        "or scoped one."
    )
