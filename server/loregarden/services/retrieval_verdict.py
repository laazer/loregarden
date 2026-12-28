"""Pure policy: what a retrieval statistic may claim about a localization hit.

Producers emit a typed ``Ordering``; this module alone compares it to
thresholds. Thresholds, the named-identifier carve-out, and the
``CalibrationRecord`` live together so a number never travels without its
calibration (lg-code-knowledge-1140).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any

from loregarden.models.domain.calibration import CalibrationRecord, FittedState
from loregarden.models.domain.enums import MemoryStoreState
from loregarden.models.domain.memory_enums import (
    MemoryNodeType,
    RetrievalEmptiness,
    RetrievalVerdict,
)
from loregarden.services.retrieval_basis import RetrievalBasis
from loregarden.services.retrieval_ordering import (  # re-export for test contract
    Ordering,
    coerce_ordering,
    make_ordering,
)
from loregarden.services.term_overlap import terms as tokenize

#: Absolute floor on distinct-term overlap for CONFIDENT / to escape WEAK.
ABSOLUTE_FLOOR = 3

#: Minimum gap between the leading entity and the next distinct content entity.
MARGIN_THRESHOLD = 2

#: Query-normalised coverage floor (matched asked terms / asked terms).
COVERAGE_FLOOR = 0.5


@dataclass(frozen=True, slots=True)
class NamedIdentifierCarveOut:
    """Exact title/alias match → WEAK is unreachable regardless of Ordering.

    Limit: exact match after the same normalisation kept terms use (casefold
    token equality against title/alias tokens), never substring or fuzzy.
    """

    reason: str
    limit: str


NAMED_IDENTIFIER_CARVE_OUT = NamedIdentifierCarveOut(
    reason=(
        "A kept query term exactly matches a node title or alias in scope, "
        "so WEAK is unreachable regardless of Ordering."
    ),
    limit=(
        "Exact token match on title or alias after the same normalisation kept "
        "terms use; never a substring or fuzzy alias."
    ),
)

#: Shipped unfitted: the committed snapshot cannot separate floor+margin from
#: margin-only on a coarse integer overlap without inventing a fit. Every
#: answer is WITHHELD until a real measurement lands.
CALIBRATION = CalibrationRecord(
    method="our measurement on committed snapshot",
    fitted_state=FittedState.UNFITTED_DECLARED,
    fitted_on="",
    measured={},
    version="retrieval-verdict-v1-unfitted",
)


class VerdictReason(str, Enum):
    """Threshold causes on a VerdictDiagnostic (emptiness reused for store/terms)."""

    BELOW_ABSOLUTE_FLOOR = "below_absolute_floor"
    INSUFFICIENT_COVERAGE = "insufficient_coverage"
    MARGIN_TOO_SMALL = "margin_too_small"
    NAMED_IDENTIFIER = "named_identifier"
    CALIBRATION_UNFITTED = "calibration_unfitted"
    STATISTIC_INELIGIBLE = "statistic_ineligible"
    HARD_NEGATIVE = "hard_negative"
    EMPTY_SCOPE = "empty_scope"


@dataclass(frozen=True, slots=True)
class RankedEntity:
    content_key: Any
    ordering: Ordering


@dataclass(frozen=True)
class VerdictDiagnostic:
    """Closed-reason diagnostic that rides beside basis on the MCP envelope."""

    normalised_query: str = ""
    kept_terms: tuple[str, ...] = ()
    dropped_terms: tuple[str, ...] = ()
    top: Ordering | None = None
    runner_up: Ordering | None = None
    margin: int | None = None
    coverage: float = 0.0
    abstained: bool = True
    calibration_version: str = ""
    reasons: tuple[Any, ...] = ()
    verdict: RetrievalVerdict = RetrievalVerdict.WITHHELD

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["verdict"] = self.verdict.value
        payload["reasons"] = [_reason_value(r) for r in self.reasons]
        if self.top is not None:
            payload["top"] = self.top.as_dict()
        if self.runner_up is not None:
            payload["runner_up"] = self.runner_up.as_dict()
        return payload


@dataclass(frozen=True, slots=True)
class VerdictDecision:
    verdict: RetrievalVerdict
    diagnostic: VerdictDiagnostic


def _reason_value(reason: Any) -> Any:
    if type(reason) is str:
        return reason
    if isinstance(reason, Enum):  # py-org: allow-isinstance - closed reason union Enum|str
        return reason.value
    return reason


def coverage(*, asked: Iterable[str], matched: Iterable[str]) -> float:
    """Query-normalised coverage: matched asked terms / asked terms."""
    asked_set = {str(t) for t in asked}
    if not asked_set:
        return 0.0
    matched_set = {str(t) for t in matched}
    return len(asked_set & matched_set) / len(asked_set)


def ordering_and_coverage(
    item: Mapping[str, Any],
    asked: Iterable[str],
    *,
    result_set: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[Ordering, float]:
    """Ordering + coverage for one item; stable across different result sets.

    ``result_set`` is accepted so callers can pass the hit list, but coverage
    is query-normalised and must not depend on it (AC11).
    """
    del result_set  # query-normalised; set size must not change the answer
    asked_set = {str(t) for t in asked}
    haystack = " ".join(
        [
            str(item.get("title") or ""),
            str(item.get("body") or ""),
            " ".join(item.get("tags") or []),
            " ".join(item.get("aliases") or []),
        ]
    )
    # Substring presence matching graph_rows_for_terms / terms_matched.
    lower = haystack.lower()
    matched = {t for t in asked_set if t in lower}
    return make_ordering(len(matched)), coverage(asked=asked_set, matched=matched)


def rank_distinct_entities(
    hits: Sequence[Mapping[str, Any]],
    *,
    content_key: Callable[[Mapping[str, Any]], Any],
) -> list[RankedEntity]:
    """Best Ordering per distinct content entity, leading first."""
    best: dict[Any, Ordering] = {}
    for row in hits:
        key = content_key(row)
        raw = row.get("ordering") or row.get("overlap")
        ordering = coerce_ordering(raw)
        if ordering is None:
            continue
        current = best.get(key)
        if current is None or ordering.value > current.value:
            best[key] = ordering
    ranked = [RankedEntity(content_key=k, ordering=o) for k, o in best.items()]
    ranked.sort(key=lambda e: e.ordering.value, reverse=True)
    return ranked


def _margin(top: Ordering | None, runner_up: Ordering | None) -> int | None:
    if top is None:
        return None
    if runner_up is None:
        return top.value
    return top.value - runner_up.value


def _withheld_decision(
    *,
    reasons: Sequence[Any],
    top: Ordering | None,
    runner_up: Ordering | None,
    margin: int | None,
    coverage: float,
    calibration: CalibrationRecord,
    normalised_query: str,
    kept_terms: Sequence[str],
    dropped_terms: Sequence[str],
) -> VerdictDecision:
    diagnostic = _diagnostic(
        normalised_query=normalised_query,
        kept_terms=kept_terms,
        dropped_terms=dropped_terms,
        top=top,
        runner_up=runner_up,
        margin=margin,
        coverage=coverage,
        abstained=True,
        calibration=calibration,
        reasons=reasons,
        verdict=RetrievalVerdict.WITHHELD,
    )
    return VerdictDecision(verdict=RetrievalVerdict.WITHHELD, diagnostic=diagnostic)


def _append_threshold_reasons(
    reasons: list[Any],
    *,
    floor_ok: bool,
    coverage_ok: bool,
    margin_ok: bool,
    named_identifier: bool,
) -> None:
    if not floor_ok:
        reasons.append(VerdictReason.BELOW_ABSOLUTE_FLOOR)
    if not coverage_ok:
        reasons.append(VerdictReason.INSUFFICIENT_COVERAGE)
    if not margin_ok:
        reasons.append(VerdictReason.MARGIN_TOO_SMALL)
    if named_identifier:
        reasons.append(VerdictReason.NAMED_IDENTIFIER)


def _fitted_verdict(
    *,
    floor_ok: bool,
    margin_ok: bool,
    coverage_ok: bool,
    named_identifier: bool,
    reasons: list[Any],
) -> tuple[RetrievalVerdict, bool, list[Any]]:
    """Floor+margin+coverage once calibration is fitted; WEAK overrides margin."""
    _append_threshold_reasons(
        reasons,
        floor_ok=floor_ok,
        coverage_ok=coverage_ok,
        margin_ok=margin_ok,
        named_identifier=named_identifier,
    )
    if floor_ok and margin_ok and coverage_ok:
        kept = [r for r in reasons if r is VerdictReason.NAMED_IDENTIFIER]
        return RetrievalVerdict.CONFIDENT, False, kept
    if not floor_ok:
        # WEAK is the absolute-only arm and beats the margin rule — unless the
        # named-identifier carve-out makes WEAK unreachable.
        if named_identifier:
            return RetrievalVerdict.INCONCLUSIVE, True, reasons
        return RetrievalVerdict.WEAK, True, reasons
    return RetrievalVerdict.INCONCLUSIVE, True, reasons


def decide(
    *,
    top: Ordering | None,
    runner_up: Ordering | None,
    coverage: float,
    calibration: CalibrationRecord,
    statistic_eligible: bool = True,
    named_identifier: bool = False,
    normalised_query: str = "",
    kept_terms: Sequence[str] = (),
    dropped_terms: Sequence[str] = (),
    extra_reasons: Sequence[Any] = (),
) -> VerdictDecision:
    """Apply floor + margin + coverage; WEAK overrides margin; WITHHELD is sayable."""
    reasons: list[Any] = list(extra_reasons)
    margin = _margin(top, runner_up)
    withheld_kwargs = {
        "top": top,
        "runner_up": runner_up,
        "margin": margin,
        "coverage": coverage,
        "calibration": calibration,
        "normalised_query": normalised_query,
        "kept_terms": kept_terms,
        "dropped_terms": dropped_terms,
    }

    if calibration.fitted_state is not FittedState.FITTED:
        reasons.append(VerdictReason.CALIBRATION_UNFITTED)
        return _withheld_decision(reasons=reasons, **withheld_kwargs)

    if not statistic_eligible or top is None:
        reasons.append(VerdictReason.STATISTIC_INELIGIBLE)
        if top is None:
            reasons.append(RetrievalEmptiness.NO_OVERLAP)
        return _withheld_decision(reasons=reasons, **withheld_kwargs)

    floor_ok = top.value >= ABSOLUTE_FLOOR
    margin_ok = margin is not None and margin >= MARGIN_THRESHOLD
    coverage_ok = coverage >= COVERAGE_FLOOR
    verdict, abstained, reasons = _fitted_verdict(
        floor_ok=floor_ok,
        margin_ok=margin_ok,
        coverage_ok=coverage_ok,
        named_identifier=named_identifier,
        reasons=reasons,
    )
    diagnostic = _diagnostic(
        normalised_query=normalised_query,
        kept_terms=kept_terms,
        dropped_terms=dropped_terms,
        top=top,
        runner_up=runner_up,
        margin=margin,
        coverage=coverage,
        abstained=abstained,
        calibration=calibration,
        reasons=reasons,
        verdict=verdict,
    )
    return VerdictDecision(verdict=verdict, diagnostic=diagnostic)


def _diagnostic(
    *,
    normalised_query: str,
    kept_terms: Sequence[str],
    dropped_terms: Sequence[str],
    top: Ordering | None,
    runner_up: Ordering | None,
    margin: int | None,
    coverage: float,
    abstained: bool,
    calibration: CalibrationRecord,
    reasons: Sequence[Any],
    verdict: RetrievalVerdict,
) -> VerdictDiagnostic:
    seen: set[Any] = set()
    unique: list[Any] = []
    for reason in reasons:
        marker = _reason_value(reason)
        if marker in seen:
            continue
        seen.add(marker)
        unique.append(reason)
    return VerdictDiagnostic(
        normalised_query=normalised_query,
        kept_terms=tuple(kept_terms),
        dropped_terms=tuple(dropped_terms),
        top=top,
        runner_up=runner_up,
        margin=margin,
        coverage=coverage,
        abstained=abstained,
        calibration_version=calibration.version,
        reasons=tuple(unique),
        verdict=verdict,
    )


def decide_for_scope(
    *,
    hits: Sequence[Mapping[str, Any]],
    asked_terms: Iterable[str],
    calibration: CalibrationRecord,
    workspace_slug: str = "",
    node_type: MemoryNodeType | str | None = None,
    other_workspace_hits: Sequence[Mapping[str, Any]] = (),
    other_type_hits: Sequence[Mapping[str, Any]] = (),
    leg_states: Mapping[str, MemoryStoreState] | None = None,
    named_identifier: bool = False,
    normalised_query: str = "",
    dropped_terms: Sequence[str] = (),
) -> VerdictDecision:
    """Scope-aware verdict: empty/cross-fill/errored legs abstain."""
    del workspace_slug, node_type  # named in the call for the contract tests
    asked = {str(t) for t in asked_terms}
    extra: list[Any] = []

    if leg_states:
        for state in leg_states.values():
            if state in {MemoryStoreState.UNCONFIGURED, MemoryStoreState.ERRORED}:
                extra.append(RetrievalEmptiness.STORE_UNAVAILABLE)
                break

    if not hits:
        extra.append(VerdictReason.EMPTY_SCOPE)
        if other_workspace_hits or other_type_hits:
            extra.append(RetrievalEmptiness.NO_OVERLAP)
        return decide(
            top=None,
            runner_up=None,
            coverage=0.0,
            calibration=calibration,
            statistic_eligible=False,
            named_identifier=named_identifier,
            normalised_query=normalised_query,
            kept_terms=tuple(sorted(asked)),
            dropped_terms=dropped_terms,
            extra_reasons=extra,
        )

    if RetrievalEmptiness.STORE_UNAVAILABLE in extra:
        raw = hits[0].get("ordering") or hits[0].get("overlap")
        top_ord = coerce_ordering(raw)
        return decide(
            top=top_ord,
            runner_up=None,
            coverage=1.0,
            calibration=calibration,
            statistic_eligible=False,
            named_identifier=named_identifier,
            normalised_query=normalised_query,
            kept_terms=tuple(sorted(asked)),
            dropped_terms=dropped_terms,
            extra_reasons=extra,
        )

    def _key(row: Mapping[str, Any]) -> Any:
        title = row.get("title")
        body = row.get("body")
        if title is not None or body is not None:
            return (
                (title or "").strip().casefold(),
                " ".join((body or "").split())[:200].casefold(),
            )
        return row.get("id")

    ranked = rank_distinct_entities(hits, content_key=_key)
    top = ranked[0].ordering if ranked else None
    runner = ranked[1].ordering if len(ranked) > 1 else None
    matched_anywhere: set[str] = set()
    for row in hits:
        lower = " ".join(
            [
                str(row.get("title") or ""),
                str(row.get("body") or ""),
                " ".join(row.get("tags") or []),
                " ".join(row.get("aliases") or []),
            ]
        ).lower()
        matched_anywhere |= {t for t in asked if t in lower}
    cov = coverage(asked=asked, matched=matched_anywhere)
    return decide(
        top=top,
        runner_up=runner,
        coverage=cov,
        calibration=calibration,
        named_identifier=named_identifier,
        normalised_query=normalised_query,
        kept_terms=tuple(sorted(asked)),
        dropped_terms=dropped_terms,
        extra_reasons=extra,
    )


def abstain_for_hard_negative(
    *,
    query: str,
    workspace_slug: str,
    calibration: CalibrationRecord,
) -> VerdictDecision:
    """Hard-negative contract: never CONFIDENT across registered workspaces."""
    del workspace_slug
    kept = tuple(sorted(tokenize(query)))
    return decide(
        top=make_ordering(0),
        runner_up=None,
        coverage=0.0,
        calibration=calibration,
        statistic_eligible=True,
        normalised_query=query.strip().lower(),
        kept_terms=kept,
        extra_reasons=(VerdictReason.HARD_NEGATIVE, VerdictReason.BELOW_ABSOLUTE_FLOOR),
    )


def diagnostic_from_search_result(result: Mapping[str, Any]) -> VerdictDiagnostic:
    """Build a VerdictDiagnostic for an agent_search / envelope payload."""
    query = str(result.get("query") or "")
    basis = result.get("basis")
    dropped: Sequence[str] = ()

    existing = result.get("verdict_diagnostic") or result.get("verdict")
    if type(existing) is VerdictDiagnostic:
        return existing

    hits: list[Mapping[str, Any]] = []
    for key in ("graph", "obsidian"):
        rows = result.get(key) or ()
        hits.extend(rows)

    asked = tokenize(query)
    kept = tuple(sorted(asked))
    leg_states: dict[str, MemoryStoreState] = {}
    emptiness = None
    if type(basis) is RetrievalBasis:
        leg_states = dict(basis.legs)
        emptiness = basis.emptiness
        dropped = tuple(basis.dropped_terms.keys())

    decision = decide_for_scope(
        hits=hits,
        asked_terms=asked,
        calibration=CALIBRATION,
        workspace_slug=str(result.get("workspace_slug") or ""),
        leg_states=leg_states or None,
        normalised_query=query.strip().lower(),
        dropped_terms=dropped,
    )
    reasons = list(decision.diagnostic.reasons)
    if emptiness is not None and emptiness is not RetrievalEmptiness.MATCHED:
        if emptiness not in reasons:
            reasons.append(emptiness)
    if not asked and RetrievalEmptiness.NO_TERMS not in reasons:
        reasons.append(RetrievalEmptiness.NO_TERMS)
    return VerdictDiagnostic(
        normalised_query=decision.diagnostic.normalised_query or query.strip().lower(),
        kept_terms=kept or decision.diagnostic.kept_terms,
        dropped_terms=dropped or decision.diagnostic.dropped_terms,
        top=decision.diagnostic.top,
        runner_up=decision.diagnostic.runner_up,
        margin=decision.diagnostic.margin,
        coverage=decision.diagnostic.coverage,
        abstained=decision.diagnostic.abstained,
        calibration_version=decision.diagnostic.calibration_version,
        reasons=tuple(reasons),
        verdict=decision.verdict,
    )
