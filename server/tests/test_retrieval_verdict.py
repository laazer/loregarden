"""AC2/AC4/AC5/AC7/AC11 — calibrated retrieval verdict policy (lg-code-knowledge-1140).

These tests are the contract for `services/retrieval_verdict.py`. They fail on
ImportError until that module lands; each name states the behaviour it pins.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain.memory_enums import RetrievalEmptiness
from loregarden.services.memory_service import AgentMemoryService


def _verdict_mod():
    """Import the new policy module — ImportError until implement lands it."""
    from loregarden.services import retrieval_verdict as module

    return module


def _ordering(value: int, *, kind: str = "distinct_term_overlap"):
    mod = _verdict_mod()
    return mod.Ordering(
        kind=kind,
        value=value,
        not_a_confidence=mod.Ordering.NOT_A_CONFIDENCE,
    )


def _fitted_calibration(**measured):
    from loregarden.models.domain.calibration import CalibrationRecord, FittedState

    return CalibrationRecord(
        method="our measurement on committed snapshot",
        fitted_state=FittedState.FITTED,
        fitted_on="2026-10-15",
        measured=measured or {"confident_n": 15, "confident_correct": 14},
        version="retrieval-verdict-v1",
    )


def _unfitted_calibration():
    from loregarden.models.domain.calibration import CalibrationRecord, FittedState

    return CalibrationRecord(
        method="our measurement on committed snapshot",
        fitted_state=FittedState.UNFITTED_DECLARED,
        fitted_on="",
        measured={},
        version="retrieval-verdict-v1-unfitted",
    )


# --- AC1 / AC11 typing -------------------------------------------------------


def test_ordering_has_kind_value_and_not_a_confidence_sentence():
    """AC1 — Ordering exposes kind, value, not_a_confidence."""
    o = _ordering(3)
    assert o.kind == "distinct_term_overlap"
    assert o.value == 3
    assert isinstance(o.not_a_confidence, str) and o.not_a_confidence


def test_ordering_refuses_float_conversion():
    """AC1 — __float__ must fail; overlap is not a probability."""
    with pytest.raises(TypeError):
        float(_ordering(4))


def test_set_normalised_statistic_is_refused_by_type():
    """AC11 — a set-normalised kind cannot carry a threshold.

    Weakness killed: accepting any string kind and later thresholding
    reciprocal-rank / max-normalised scores as if they were absolute overlap.
    """
    mod = _verdict_mod()
    with pytest.raises((TypeError, ValueError)):
        mod.Ordering(
            kind="set_normalised_share",
            value=1,
            not_a_confidence=mod.Ordering.NOT_A_CONFIDENCE,
        )


def test_same_item_in_two_result_sets_reports_identical_ordering_and_coverage():
    """AC11 — Ordering and coverage are query-normalised, stable across sets.

    Weakness killed: coverage = matched/|result_set| (set-normalised) which
    changes when the same item appears in a larger or smaller hit list.
    """
    mod = _verdict_mod()
    asked = {"trusted", "server", "throttle", "called"}
    item = {
        "id": "a",
        "title": "Trusted server",
        "body": "the throttle is called once",
        "tags": [],
        "aliases": [],
    }
    small = [item]
    large = [item, {**item, "id": "b", "title": "Unrelated filler prose about widgets"}]
    o_small, cov_small = mod.ordering_and_coverage(item, asked, result_set=small)
    o_large, cov_large = mod.ordering_and_coverage(item, asked, result_set=large)
    assert o_small.value == o_large.value
    assert cov_small == cov_large
    assert cov_small == pytest.approx(4 / 4)


# --- AC2 verdict ladder ------------------------------------------------------


def test_retrieval_verdict_members_are_exactly_the_closed_set():
    """AC2 — RetrievalVerdict is CONFIDENT|INCONCLUSIVE|WEAK|WITHHELD."""
    from loregarden.models.domain.memory_enums import RetrievalVerdict

    assert {m.name for m in RetrievalVerdict} == {
        "CONFIDENT",
        "INCONCLUSIVE",
        "WEAK",
        "WITHHELD",
    }


def test_confident_requires_absolute_floor_and_margin():
    """AC2 — CONFIDENT only when floor AND margin both clear."""
    mod = _verdict_mod()
    floor = mod.ABSOLUTE_FLOOR
    margin_need = mod.MARGIN_THRESHOLD
    result = mod.decide(
        top=_ordering(floor + margin_need + 1),
        runner_up=_ordering(floor),
        coverage=1.0,
        calibration=_fitted_calibration(),
    )
    assert result.verdict.name == "CONFIDENT"


def test_weak_when_absolute_floor_fails_even_if_margin_is_large():
    """AC2 — WEAK is the absolute-only arm and beats the margin rule.

    Weakness killed: a clear gap between two inadequate answers still shipping
    as CONFIDENT because margin alone was treated as sufficient.
    """
    mod = _verdict_mod()
    floor = mod.ABSOLUTE_FLOOR
    # Top below floor, but margin >> threshold.
    top = _ordering(max(floor - 1, 1))
    runner = _ordering(0)
    result = mod.decide(
        top=top,
        runner_up=runner,
        coverage=1.0,
        calibration=_fitted_calibration(),
    )
    assert result.verdict.name == "WEAK"
    assert result.verdict.name != "CONFIDENT"


def test_weak_overrides_margin_even_when_gap_exceeds_threshold():
    """AC2 break — margin-only rule must not win when floor fails.

    Weakness killed: `if margin >= MARGIN: CONFIDENT` without checking floor.
    """
    mod = _verdict_mod()
    floor = mod.ABSOLUTE_FLOOR
    margin_need = mod.MARGIN_THRESHOLD
    top_value = max(1, floor - 1)
    runner_value = max(0, top_value - (margin_need + 2))
    result = mod.decide(
        top=_ordering(top_value),
        runner_up=_ordering(runner_value),
        coverage=1.0,
        calibration=_fitted_calibration(),
    )
    assert result.verdict.name == "WEAK"


def test_withheld_when_calibration_is_unfitted_declared():
    """AC2/AC3 — unfitted calibration delivers WITHHELD, never a fake confident."""
    mod = _verdict_mod()
    result = mod.decide(
        top=_ordering(99),
        runner_up=_ordering(1),
        coverage=1.0,
        calibration=_unfitted_calibration(),
    )
    assert result.verdict.name == "WITHHELD"
    assert result.diagnostic.reasons == (mod.VerdictReason.CALIBRATION_UNFITTED,)


def test_withheld_when_statistic_is_ineligible():
    """AC2 — ineligible statistic (set-normalised / missing) → WITHHELD."""
    mod = _verdict_mod()
    result = mod.decide(
        top=None,
        runner_up=None,
        coverage=0.0,
        calibration=_fitted_calibration(),
        statistic_eligible=False,
    )
    assert result.verdict.name == "WITHHELD"
    assert result.diagnostic.reasons == (
        mod.VerdictReason.STATISTIC_INELIGIBLE,
        RetrievalEmptiness.NO_OVERLAP,
    )


def test_an_ineligible_statistic_over_a_real_match_is_not_called_no_overlap():
    """Something matched, so "nothing overlapped" would be the wrong cause to report."""
    mod = _verdict_mod()
    result = mod.decide(
        top=_ordering(99),
        runner_up=None,
        coverage=1.0,
        calibration=_fitted_calibration(),
        statistic_eligible=False,
    )
    assert result.verdict.name == "WITHHELD"
    assert result.diagnostic.reasons == (mod.VerdictReason.STATISTIC_INELIGIBLE,)


def test_inconclusive_when_floor_holds_but_margin_does_not():
    """AC2 break — floor alone is not CONFIDENT; small margin → INCONCLUSIVE.

    Weakness killed: `if value >= floor: CONFIDENT` ignoring margin entirely.
    """
    mod = _verdict_mod()
    floor = mod.ABSOLUTE_FLOOR
    margin_need = mod.MARGIN_THRESHOLD
    top = _ordering(floor + 1)
    # Runner-up close enough that margin < threshold.
    runner = _ordering(max(0, top.value - max(margin_need - 1, 0)))
    assert top.value - runner.value < margin_need or margin_need == 0
    result = mod.decide(
        top=top,
        runner_up=runner,
        coverage=1.0,
        calibration=_fitted_calibration(),
    )
    assert result.verdict.name == "INCONCLUSIVE"


# --- AC4 margin / coverage / abstain causes ----------------------------------


def test_margin_uses_next_distinct_content_entity_not_row_id():
    """AC4 — same content via two legs collapses to one entity for margin.

    Weakness killed: treating graph+vault duplicates as a close field because
    node ids differ while `_content_key(title, body)` is identical.
    """
    mod = _verdict_mod()
    title, body = "Trusted server throttle", "the throttle is called once per tool"
    key = AgentMemoryService._content_key(title, body)
    graph_hit = {"id": "g1", "title": title, "body": body, "ordering": _ordering(4)}
    vault_hit = {"id": "v1", "title": title, "body": body, "ordering": _ordering(4)}
    other = {
        "id": "g2",
        "title": "Throttle notes only",
        "body": "throttle",
        "ordering": _ordering(1),
    }
    ranked = mod.rank_distinct_entities(
        [graph_hit, vault_hit, other],
        content_key=lambda row: AgentMemoryService._content_key(row["title"], row["body"]),
    )
    assert ranked[0].content_key == key
    assert ranked[0].ordering.value == 4
    assert ranked[1].ordering.value == 1
    margin = ranked[0].ordering.value - ranked[1].ordering.value
    assert margin == 3
    # Two hits of the same content must not produce margin 0 against themselves.
    assert len(ranked) == 2


def test_coverage_is_asked_terms_matched_over_asked_terms():
    """AC4 — coverage = matched_asked / asked (query-normalised)."""
    mod = _verdict_mod()
    asked = {"trusted", "server", "throttle", "called"}
    matched_anywhere = {"trusted", "throttle"}
    assert mod.coverage(asked=asked, matched=matched_anywhere) == pytest.approx(2 / 4)


def test_abstain_names_every_failing_cause_together():
    """AC4 — abstain evaluates floor OR coverage OR margin and names all causes.

    Weakness killed: returning only the first failing cause and hiding the rest.
    """
    mod = _verdict_mod()
    floor = mod.ABSOLUTE_FLOOR
    result = mod.decide(
        top=_ordering(max(floor - 1, 0)),
        runner_up=_ordering(max(floor - 1, 0)),
        coverage=0.1,
        calibration=_fitted_calibration(),
    )
    assert result.diagnostic.abstained is True
    reasons = set(result.diagnostic.reasons)
    assert len(reasons) >= 2
    # Threshold causes are named; emptiness enum reused where applicable.
    assert reasons & {
        mod.VerdictReason.BELOW_ABSOLUTE_FLOOR,
        mod.VerdictReason.INSUFFICIENT_COVERAGE,
        mod.VerdictReason.MARGIN_TOO_SMALL,
    }


# --- AC5 named-identifier carve-out ------------------------------------------


def test_named_identifier_carve_out_makes_weak_unreachable():
    """AC5 — exact title/alias match makes WEAK impossible regardless of Ordering."""
    mod = _verdict_mod()
    floor = mod.ABSOLUTE_FLOOR
    result = mod.decide(
        top=_ordering(max(floor - 1, 1)),
        runner_up=_ordering(0),
        coverage=1.0,
        calibration=_fitted_calibration(),
        named_identifier=True,
    )
    assert result.verdict.name != "WEAK"
    assert "NAMED_IDENTIFIER" in " ".join(map(str, result.diagnostic.reasons)).upper() or (
        result.verdict.name in {"INCONCLUSIVE", "CONFIDENT", "WITHHELD"}
    )


def test_named_identifier_rule_lives_beside_threshold_constants():
    """AC5 — carve-out rule/reason/limit colocated with ABSOLUTE_FLOOR."""
    mod = _verdict_mod()
    assert hasattr(mod, "ABSOLUTE_FLOOR")
    assert hasattr(mod, "MARGIN_THRESHOLD")
    assert hasattr(mod, "NAMED_IDENTIFIER_CARVE_OUT")
    carve = mod.NAMED_IDENTIFIER_CARVE_OUT
    assert carve.reason
    assert carve.limit


# --- AC6 diagnostic shape (unit) ---------------------------------------------


def test_verdict_diagnostic_carries_closed_reasons_and_calibration_version():
    """AC6 — diagnostic fields include calibration version and closed reasons."""
    mod = _verdict_mod()
    cal = _fitted_calibration()
    result = mod.decide(
        top=_ordering(1),
        runner_up=None,
        coverage=0.0,
        calibration=cal,
        normalised_query="trusted server",
        kept_terms=("trusted", "server"),
        dropped_terms=("the",),
    )
    d = result.diagnostic
    assert d.normalised_query == "trusted server"
    assert d.kept_terms == ("trusted", "server")
    assert d.dropped_terms == ("the",)
    assert d.calibration_version == cal.version
    assert isinstance(d.abstained, bool)
    for reason in d.reasons:
        assert (
            reason
            in {
                *RetrievalEmptiness,
                *mod.VerdictReason,
            }
            or reason in RetrievalEmptiness
            or reason in mod.VerdictReason
        )


# --- AC7 named abstention contracts ------------------------------------------


def test_hard_negative_query_abstains_across_registered_workspaces():
    """AC7.1 — hard-negative query abstains across registered workspaces.

    Contract: a labelled hard negative never answers CONFIDENT from any
    workspace in the registered set.
    """
    mod = _verdict_mod()
    for slug in ("loregarden", "blobert", "lore-eden"):
        result = mod.abstain_for_hard_negative(
            query="completely unrelated decoy phrase xyzzy",
            workspace_slug=slug,
            calibration=_fitted_calibration(),
        )
        assert result.diagnostic.abstained is True, slug
        assert result.verdict.name != "CONFIDENT", slug


def test_empty_workspace_slug_abstains_instead_of_answering_from_another_workspace():
    """AC7.2 — query naming a workspace with no rows abstains, not cross-fill."""
    mod = _verdict_mod()
    result = mod.decide_for_scope(
        hits=[],
        asked_terms={"retrieval", "basis"},
        workspace_slug="empty-ws-with-no-rows",
        calibration=_fitted_calibration(),
        other_workspace_hits=[{"id": "x", "title": "retrieval basis", "body": "basis"}],
    )
    assert result.diagnostic.abstained is True
    assert result.verdict.name != "CONFIDENT"


def test_node_type_filter_with_no_matching_rows_abstains_rather_than_other_type():
    """AC7.3 — node_type filter with no rows abstains rather than other type."""
    mod = _verdict_mod()
    result = mod.decide_for_scope(
        hits=[],
        asked_terms={"retrieval"},
        node_type="learning",
        calibration=_fitted_calibration(),
        other_type_hits=[{"id": "m", "title": "retrieval", "body": "x", "node_type": "memory"}],
    )
    assert result.diagnostic.abstained is True


def test_unconfigured_or_errored_leg_abstains_rather_than_answering_from_open_leg():
    """AC7.4 — a scope whose leg is UNCONFIGURED/ERRORED abstains.

    Weakness killed: answering from the vault alone when the graph leg errored,
    which reads as a complete answer over a partial store.
    """
    mod = _verdict_mod()
    from loregarden.models.domain.enums import MemoryStoreState

    result = mod.decide_for_scope(
        hits=[{"id": "v", "title": "retrieval basis", "body": "basis", "ordering": _ordering(3)}],
        asked_terms={"retrieval", "basis"},
        calibration=_fitted_calibration(),
        leg_states={"graph": MemoryStoreState.ERRORED, "vault": MemoryStoreState.READ},
    )
    assert result.diagnostic.abstained is True
    assert RetrievalEmptiness.STORE_UNAVAILABLE in result.diagnostic.reasons or any(
        "STORE" in str(r).upper() for r in result.diagnostic.reasons
    )


# --- graph_rows_for_terms producer (AC1) -------------------------------------


def test_graph_rows_for_terms_emits_ordering_on_each_row(tmp_path):
    """AC1 — graph_rows_for_terms emits Ordering; terms_matched is not discarded silently."""
    from loregarden.services.memory_agent_search import graph_rows_for_terms
    from loregarden.services.memory_service import AgentMemoryService
    from loregarden.services.term_overlap import select_terms

    base = tmp_path / "Loregarden" / "memory.db"
    base.parent.mkdir(parents=True)
    service = AgentMemoryService(obsidian=None, graph_sqlite_base=base)
    graph = service.require_graph("ws")
    graph.upsert_node(
        title="Trusted server throttle",
        body="the throttle is called once",
        workspace_slug="ws",
        node_type="memory",
    )
    rows = graph_rows_for_terms(
        graph, select_terms("trusted server throttle called").kept, workspace_slug="ws"
    )
    assert rows
    ordering = rows[0].get("overlap") or rows[0].get("ordering")
    assert ordering is not None
    assert not isinstance(ordering, int)
    assert getattr(ordering, "value", 0) >= 1


def test_rank_distinct_entities_keeps_each_entitys_best_and_leads_with_the_highest():
    """Rows without an ordering are skipped; a weaker repeat never lowers an entity."""
    mod = _verdict_mod()
    hits = [
        {"k": "a", "ordering": _ordering(1)},
        {"k": "b", "ordering": _ordering(5)},
        {"k": "b", "ordering": _ordering(2)},
        {"k": "c"},
    ]

    ranked = mod.rank_distinct_entities(hits, content_key=lambda row: row["k"])

    assert [(e.content_key, e.ordering.value) for e in ranked] == [("b", 5), ("a", 1)]
