"""Vocabulary for evidence records (`services.evidence`)."""

from __future__ import annotations

from enum import StrEnum


class EvidenceKind(StrEnum):
    """What a piece of evidence proves. Closed, so a gate's question has one answer."""

    #: A failing-then-passing test: the floor. Cheap, and proves the logic.
    TEST_RED_GREEN = "test_red_green"
    #: Output captured from the surface a user touches: the ceiling.
    REAL_SURFACE = "real_surface"
    #: An independent verifier's confirm/refute of a stage's done-claim.
    VERIFY_VERDICT = "verify_verdict"
    #: The full regression suite, green at a specific commit.
    FULL_SUITE_GREEN = "full_suite_green"
    #: The transition gate's commands at a commit, recorded only by the
    #: orchestrator from the evaluation it watched return.
    STATIC_GATES_GREEN = "static_gates_green"


class EvidenceStatus(StrEnum):
    """What an evidence record says happened when the proof was attempted.

    Only ESTABLISHED is proof. The other two are kept so that "could not be
    asked" and "was asked and failed" read differently from "nobody tried",
    and so a stage cannot report a pass over a check recorded against its tree
    as not passing. A record written before statuses existed is ESTABLISHED.
    """

    ESTABLISHED = "established"
    #: The check ran and reported a failure (a gate command exited non-zero).
    FAILED = "failed"
    #: The check could not reach a verdict: its tool could not run, or it ran
    #: out of time. A fact about the machine, for a person.
    UNAVAILABLE = "unavailable"


class ObservedRunKind(StrEnum):
    """What the control plane itself observed, that an evidence record rests on.

    A record naming one of these is proof the control plane watched return. A
    record naming none is the producer's own word: kept, and shown as a claim.
    """

    #: A transition-gate evaluation, by the id of the context artifact
    #: `record_gate_evaluation` wrote for it.
    GATE_EVALUATION = "gate_evaluation"


__all__ = ["EvidenceKind", "EvidenceStatus", "ObservedRunKind"]
