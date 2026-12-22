"""The counts, and the one text that publishes them (AC5, AC12).

The audit is an operator-facing TEXT, not a pane. It publishes in exactly two
places and adds no user-facing surface: the generated block's header line, and
the `threshold_audit` doctor finding. A twenty-row reference that moves only
when a threshold is edited is not a surface an operator visits, and a pane would
be a second copy of the generated block — the duplication the routing table
exists to prevent.

Three things this file is careful about, each because the opposite has shipped
here before:

- **A scan that could not read part of the corpus is WARN, naming what.** Never
  PASS with "0 unresolved". That is the conflict check that reported a clean
  merge because the check itself threw.
- **The resolving count is never printed without the not-evaluated count beside
  it**, so "nothing checked this" cannot read as "checked and fine".
- **An audit that examined nothing is WARN.** Every count zero reads as a
  spotless tree, and a zero may be the detector rather than the finding.

`audit_finding` is pure: it takes a `ThresholdAudit` and returns the finding, so
the wording is pinned by tests that construct an audit rather than scan a tree.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from loregarden.models.domain import DoctorCheck, DoctorFinding, DoctorStatus
from loregarden.models.domain.threshold_enums import ResolutionOutcome
from loregarden.services.thresholds.documents import SOURCE_DOCS, ResolutionMode
from loregarden.services.thresholds.registry import THRESHOLDS
from loregarden.services.thresholds.render import GENERATOR_COMMAND, STALE_TEST_ID
from loregarden.services.thresholds.scan import QuoteTier, Tier2Class, Tier2Hole, scan_corpus

#: At most ten per-document lines. At nineteen quoting documents an exhaustive
#: list is nineteen lines of noise on a clean tree.
TIER1_DETAIL_CAP = 10

_FAIL_OUTCOMES = frozenset({ResolutionOutcome.MISMATCHED, ResolutionOutcome.NO_CONSTANT})


@dataclass(frozen=True)
class Tier1Failure:
    """One Tier-1 quote the code disagrees with, or has nothing behind."""

    path: str
    line: int
    key: str
    quoted: str
    constant: str
    outcome: ResolutionOutcome

    def describe(self) -> str:
        """`path:line — document says N, <constant> is M`, AC12 clause (e)."""
        if self.key and self.constant:
            behind = f"{self.key} is {self.constant}"
        elif self.key:
            behind = f"{self.key} no longer resolves"
        else:
            behind = "nothing is behind it"
        return f"{self.path}:{self.line} — document says {self.quoted}, {behind}"


@dataclass(frozen=True)
class ThresholdAudit:
    """Every count the finding publishes. Nothing derived at print time."""

    documents_quoting: int = 0
    documents_resolving: int = 0
    #: Documents with at least one Tier-1 quote whose every Tier-1 quote is
    #: `UNENFORCED`. Their own bucket, because the third value has to hold at
    #: the DOCUMENT level too: without it such a document sits inside
    #: `documents_quoting` and inside neither of the other two, so "N quote and
    #: M resolve" beside "0 Tier-1 unresolved" reads as a drift ratio on a tree
    #: with no drift. The three buckets partition `documents_quoting`.
    documents_unenforced_only: int = 0
    tier1_examined: int = 0
    tier1_unresolved: tuple[Tier1Failure, ...] = ()
    tier1_unenforced: int = 0
    tier2_not_evaluated: int = 0
    tier2_class_counts: dict[Tier2Class, int] = field(default_factory=dict)
    mode_counts: dict[ResolutionMode, int] = field(default_factory=dict)
    #: Documents nothing checked, by decision — an operator owns the text.
    not_evaluated_documents: tuple[str, ...] = ()
    #: The two stated holes, each with a number beside it. Counted off
    #: `Quote.hole`, a typed member, never off the scanner's prose: a reworded
    #: detail string once took `single_digit_hole` to 0 with every test green.
    single_digit_hole: int = 0
    fenced_block_hole: int = 0
    #: Documents the scan could not read. Non-empty makes the finding WARN.
    unreadable: tuple[str, ...] = ()


def run_audit(
    repo_root: Path, *, docs=SOURCE_DOCS, thresholds=THRESHOLDS, db_bodies=None
) -> ThresholdAudit:
    """Scan the corpus and count it."""
    bodies = db_bodies or {}
    result = scan_corpus(Path(repo_root), docs=docs, thresholds=thresholds, db_bodies=bodies)
    tier1 = [q for q in result.quotes if q.tier is QuoteTier.TIER_1]
    tier2 = [q for q in result.quotes if q.tier is QuoteTier.TIER_2]

    quoting: set[str] = {q.path for q in tier1}
    failed_paths = {q.path for q in tier1 if q.outcome in _FAIL_OUTCOMES}
    resolved_paths = {q.path for q in tier1 if q.outcome is ResolutionOutcome.RESOLVED}

    class_counts = dict.fromkeys(Tier2Class, 0)
    for quote in tier2:
        if quote.tier2_class is not None:
            class_counts[quote.tier2_class] += 1

    mode_counts = dict.fromkeys(ResolutionMode, 0)
    for row in docs:
        mode_counts[row.mode] += 1

    return ThresholdAudit(
        documents_quoting=len(quoting),
        documents_resolving=len(resolved_paths - failed_paths),
        # Every Tier-1 outcome is RESOLVED, MISMATCHED, NO_CONSTANT or
        # UNENFORCED (the scanner emits NOT_EVALUATED only on Tier 2), so what
        # is left once the failing and the resolving documents are removed is
        # exactly the set whose every Tier-1 quote no constant enforces.
        documents_unenforced_only=len(quoting - failed_paths - resolved_paths),
        tier1_examined=len(tier1),
        tier1_unresolved=tuple(
            Tier1Failure(
                path=q.path,
                line=q.line,
                key=q.key,
                quoted=q.numeral,
                constant=q.constant,
                outcome=q.outcome,
            )
            for q in tier1
            if q.outcome in _FAIL_OUTCOMES
        ),
        tier1_unenforced=sum(1 for q in tier1 if q.outcome is ResolutionOutcome.UNENFORCED),
        tier2_not_evaluated=sum(1 for q in tier2 if q.tier2_class is None),
        tier2_class_counts=class_counts,
        mode_counts=mode_counts,
        not_evaluated_documents=tuple(name for name, body in bodies.items() if body is None),
        single_digit_hole=sum(1 for q in tier2 if q.hole is Tier2Hole.SINGLE_DIGIT),
        fenced_block_hole=sum(1 for q in tier2 if q.hole is Tier2Hole.FENCED_BLOCK),
        unreadable=result.unreadable,
    )


def _first_line(audit: ThresholdAudit) -> str:
    """The question an operator asks, answered in one line.

    "Is any number an agent is being told right now different from what the code
    enforces, and how much did nothing check?" — the counts, and the resolving
    count never appears without the not-evaluated count beside it.

    Two things are said here and not only in a docstring, because here is where
    an operator reads them: the document counts partition into three buckets, so
    an unenforced-only document is not presented as failing to resolve; and a
    class count that reads zero by CONVENTION rather than by measurement says so
    on the line it is printed on.
    """
    classes = ", ".join(
        f"{member.value} {audit.tier2_class_counts.get(member, 0)}" for member in Tier2Class
    )
    modes = ", ".join(
        f"{member.value} {audit.mode_counts.get(member, 0)}" for member in ResolutionMode
    )
    unresolved_documents = len({failure.path for failure in audit.tier1_unresolved})
    return (
        f"{audit.documents_quoting} agent-facing documents quote a registered number: "
        f"{audit.documents_resolving} resolve, {unresolved_documents} hold an unresolved "
        f"quote, {audit.documents_unenforced_only} quote only numbers no constant enforces; "
        f"{len(audit.tier1_unresolved)} Tier-1 unresolved; "
        f"{audit.tier2_not_evaluated} Tier-2 not evaluated; "
        f"{audit.tier1_unenforced} Tier-1 registered-unenforced. "
        f"Tier-2 classes: {classes} "
        f"(`{Tier2Class.DATE.value}` reads 0 over any real corpus by convention, not by "
        f"measurement: a date span is counted as a date quote only when its sentence holds "
        f"no other numeral). "
        f"Stated holes: single-digit quotes {audit.single_digit_hole}, "
        f"numerals inside a fence {audit.fenced_block_hole}. "
        f"Document modes: {modes}. "
        f"Documents nothing evaluated: {len(audit.not_evaluated_documents)}."
    )


def audit_finding(audit: ThresholdAudit) -> DoctorFinding:
    """The `threshold_audit` finding: one line on a healthy tree."""
    lines = [_first_line(audit)]
    if audit.unreadable:
        lines.append(
            "Part of the corpus could not be read, so these were not checked at all: "
            + ", ".join(audit.unreadable)
        )
    if audit.not_evaluated_documents:
        lines.append(
            "An operator owns these bodies, so nothing here checked them: "
            + ", ".join(audit.not_evaluated_documents)
        )
    if audit.tier1_unresolved:
        shown = audit.tier1_unresolved[:TIER1_DETAIL_CAP]
        lines.extend(failure.describe() for failure in shown)
        if len(audit.tier1_unresolved) > TIER1_DETAIL_CAP:
            lines.append(
                f"{len(audit.tier1_unresolved)} Tier-1 quotes are unresolved in total; the "
                f"{TIER1_DETAIL_CAP} above are the first by document."
            )

    if audit.tier1_unresolved:
        status = DoctorStatus.FAIL
    elif audit.unreadable or audit.tier1_examined == 0 or audit.documents_quoting == 0:
        status = DoctorStatus.WARN
    else:
        status = DoctorStatus.PASS

    remediation = ""
    if status is DoctorStatus.FAIL:
        remediation = (
            f"Re-run `{GENERATOR_COMMAND}` and fix the prose it does not own; "
            f"`{STALE_TEST_ID}` fails while a block is stale."
        )
    elif status is DoctorStatus.WARN:
        remediation = (
            "Make the named documents readable, or declare them in "
            "`services/thresholds/documents.py:SOURCE_DOCS` so the scan covers them."
        )
    return DoctorFinding(
        check=DoctorCheck.THRESHOLD_AUDIT,
        status=status,
        finding="\n".join(lines),
        remediation=remediation,
    )


__all__ = [
    "TIER1_DETAIL_CAP",
    "ThresholdAudit",
    "Tier1Failure",
    "audit_finding",
    "run_audit",
]
