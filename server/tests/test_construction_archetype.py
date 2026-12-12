"""AC-2 — the dependency shape, and the deterministic classifier over it.

lg-construction-view-2895. The classifier is the half of this ticket that has
to be PURE: it takes a frozen record of eight counted signals and returns one
of three archetypes, and it reaches no database, no forecast and no graph. The
module's extractor is the only half that reads a `Session`, and the split is
asserted here rather than described, because a classifier that could reach a
`Session` is one that can be made to disagree with the fixture that pins it.

TWO TRAPS this suite is arranged around, both measured on the live database by
the plan stage rather than reasoned:

1. `is_integration_point` carries NO shape information. `ticket_work_model.py:35-48`
   backfilled it to mean "direct child of an initiative that has children", so
   its count equals the assembly count on live data (tinkercg 14/14,
   app-security 4/4, conv-workbench 1/1). A rule keyed on it labels all six
   non-empty initiatives Bridge while every test passes. The flag is read
   NOWHERE in the module, and that is asserted over the source.
2. The piece set is the PARENT SUBTREE, never `initiative_members`.
   `init-pre-tinkercg-3` has 0 subtree pieces against 97 member rows, and
   `layout.ts:355-357` already commits to the subtree reading. A membership row
   is planted in the extractor fixtures and must change no signal.

The NAMES this suite pins, since AC-2 states the fields and the chain but not
the Python spelling: `services.construction_archetype` exports
`DependencyShape` (frozen), `extract_dependency_shape(session, initiative)` and
`classify_archetype(shape)`, the last returning a record carrying `.archetype`,
`.shape` and `.rule`. The criterion writes the field names in the frontend's
camelCase (`nonEmptyAssemblies`); Python spells them snake_case, and
`CRITERION_FIELD_NAMES` below carries the mapping so the criterion stays
traceable to the code rather than being quietly renamed.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
from pathlib import Path

import pytest
from loregarden.models.domain import StructureArchetype
from loregarden.services.construction_archetype import (
    DependencyShape,
    classify_archetype,
    extract_dependency_shape,
)
from loregarden.services.seed import seed_database
from sqlmodel import Session
from tests.archetype_shapes import plant

MODULE = (
    Path(__file__).resolve().parents[1] / "loregarden" / "services" / "construction_archetype.py"
)

#: AC-2a's eight signals, in the criterion's own spelling, mapped to the
#: module's. A field renamed on one side without the other is a red row.
CRITERION_FIELD_NAMES = {
    "pieces": "pieces",
    "assemblies": "assemblies",
    "nonEmptyAssemblies": "non_empty_assemblies",
    "internalEdges": "internal_edges",
    "crossAssemblyEdges": "cross_assembly_edges",
    "crossRatio": "cross_ratio",
    "longestChain": "longest_chain",
    "convergence": "convergence",
}


@pytest.fixture(autouse=True)
def _seeded(db_session: Session) -> None:
    seed_database(db_session)


def shape(**overrides) -> DependencyShape:
    """A shape with every signal at its zero, overridden per test.

    Built this way on purpose: a test about rule 3 should name `longest_chain`
    and `non_empty_assemblies` and nothing else, so the reader can see which
    signals the rule is actually sensitive to.
    """
    base = {
        "pieces": 0,
        "assemblies": 0,
        "non_empty_assemblies": 0,
        "internal_edges": 0,
        "cross_assembly_edges": 0,
        "cross_ratio": 0.0,
        "longest_chain": 0,
        "convergence": 0,
    }
    return DependencyShape(**{**base, **overrides})


# --------------------------------------------------------------------------- #
# AC-2a — the frozen record, and what the module may not reach
# --------------------------------------------------------------------------- #


def test_shape_is_a_frozen_dataclass_carrying_the_eight_signals():
    assert dataclasses.is_dataclass(DependencyShape)
    fields = {f.name for f in dataclasses.fields(DependencyShape)}
    assert fields == set(CRITERION_FIELD_NAMES.values())
    # Frozen, so a caller cannot adjust a signal after the extractor measured it
    # and hand the classifier a shape no subtree has.
    with pytest.raises(dataclasses.FrozenInstanceError):
        shape(pieces=1).pieces = 2  # type: ignore[misc]


def test_the_classifier_takes_a_shape_and_no_session():
    parameters = list(inspect.signature(classify_archetype).parameters)
    assert len(parameters) == 1, parameters
    # And its own body names nothing session-shaped. Read off the source rather
    # than the signature: a default argument or a module-level helper call is
    # how a "pure" function reaches a database without changing its signature.
    tree = ast.parse(MODULE.read_text())
    (func,) = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == classify_archetype.__name__
    ]
    names = {node.id for node in ast.walk(func) if isinstance(node, ast.Name)} | {
        node.attr for node in ast.walk(func) if isinstance(node, ast.Attribute)
    }
    assert not names & {"Session", "session", "select", "exec"}, sorted(names)


def test_the_module_imports_nothing_from_the_forecasting_services():
    # Design §11 forbids coupling geometry to forecasting: `initiative_graph`,
    # `initiative_forecast` and `initiative_autopilot` blend pace, dates, lanes
    # and the critical path, and a classifier importing them would make an
    # archetype a function of a schedule.
    tree = ast.parse(MODULE.read_text())
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    forbidden = {
        "loregarden.services.initiative_graph",
        "loregarden.services.initiative_forecast",
        "loregarden.services.initiative_autopilot",
    }
    assert not imported & forbidden, sorted(imported & forbidden)


def test_the_module_never_reads_is_integration_point():
    # The trap in full: the flag is a backfilled constant whose count equals the
    # assembly count on live data, so a rule keyed on it is a rule keyed on
    # nothing — and every test would pass while AC-4's fixture went vacuous.
    # It is used as a convergence TARGET by the design's words, never counted.
    assert "is_integration_point" not in MODULE.read_text()


# --------------------------------------------------------------------------- #
# AC-2a — the extractor, over a real subtree
# --------------------------------------------------------------------------- #


def _bridge_subtree(session: Session):
    """Three non-empty assemblies, one empty one, and a convergent leaf.

    Edges, as (dependent waits for prerequisite):
      a2 -> a1   same assembly, internal, not cross
      c1 -> a1   cross (C under A)
      c1 -> b1   cross (C under B)
      a1 -> out1 one end OUTSIDE the subtree: not an internal edge
      out1 -> b2 the same, in the other direction
    """
    return plant(
        session,
        external_id="init-arch-bridge",
        assemblies={"A": ["a1", "a2"], "B": ["b1", "b2"], "C": ["c1"], "D": []},
        edges=(
            ("a2", "a1"),
            ("c1", "a1"),
            ("c1", "b1"),
            ("a1", "out1"),
            ("out1", "b2"),
        ),
        outside=("out1",),
        members=("out1",),
    )


def test_the_extractor_counts_the_parent_subtree_and_excludes_the_initiative(
    db_session: Session,
):
    planted = _bridge_subtree(db_session)
    measured = extract_dependency_shape(db_session, planted.initiative)
    # 4 assemblies + 5 leaves. NOT 10: the initiative row itself is excluded,
    # which is the difference between "the structure" and "the structure plus
    # the thing it is a structure of".
    assert measured.pieces == 9
    assert measured.assemblies == 4
    # D is a direct child with no descendant, which is the whole reason these
    # are two signals rather than one.
    assert measured.non_empty_assemblies == 3


def test_the_extractor_counts_an_internal_edge_as_both_ends_in_the_subtree(
    db_session: Session,
):
    planted = _bridge_subtree(db_session)
    measured = extract_dependency_shape(db_session, planted.initiative)
    # Three of the five planted edges have both ends inside; the two touching
    # `out1` have one end outside and are not this structure's edges.
    assert measured.internal_edges == 3
    assert measured.cross_assembly_edges == 2
    assert measured.cross_ratio == pytest.approx(2 / 3)


def test_the_extractor_counts_convergence_by_distinct_sibling_assemblies(
    db_session: Session,
):
    planted = _bridge_subtree(db_session)
    measured = extract_dependency_shape(db_session, planted.initiative)
    # `c1`'s internal prerequisites sit under A and under B; minus c1's own
    # assembly (C) that is two, so c1 converges. `a2`'s single prerequisite is
    # in its OWN assembly, so subtracting that assembly leaves nothing and a2
    # does not — which is the subtraction the criterion spells out.
    assert measured.convergence == 1


def test_the_extractor_counts_the_longest_chain_in_nodes(db_session: Session):
    planted = plant(
        db_session,
        external_id="init-arch-chain",
        assemblies={"A": ["a1", "a2", "a3", "a4"]},
        edges=(("a2", "a1"), ("a3", "a2"), ("a4", "a3")),
    )
    measured = extract_dependency_shape(db_session, planted.initiative)
    # FOUR, not three: the criterion counts NODES along the longest path of the
    # internal DAG, and a1-a2-a3-a4 is four nodes across three edges. Off by
    # one here moves every rule-3 answer on a narrow initiative.
    assert measured.longest_chain == 4
    assert measured.internal_edges == 3


def test_the_extractor_answers_zero_for_a_subtree_with_no_internal_edge(
    db_session: Session,
):
    planted = plant(
        db_session,
        external_id="init-arch-edgeless",
        assemblies={"A": ["a1"], "B": ["b1"]},
        edges=(("a1", "out1"),),
        outside=("out1",),
    )
    measured = extract_dependency_shape(db_session, planted.initiative)
    # BOTH zero cases, which the criterion names because both are otherwise
    # undefined and both occur on 2 of the 7 live initiatives. `cross_ratio` is
    # 0.0 and not a ZeroDivisionError or a NaN; `longest_chain` is 0 and not 1,
    # which a node count over an edgeless graph would otherwise give.
    assert measured.internal_edges == 0
    assert measured.cross_ratio == 0.0
    assert measured.longest_chain == 0
    assert measured.convergence == 0


def test_the_extractor_reads_the_subtree_and_never_initiative_members(
    db_session: Session,
):
    # The trap, as a measurement: an initiative with ZERO subtree pieces and a
    # membership row. Under membership this would be the second-largest live
    # initiative; under the subtree it is empty, and `layout.ts:355-357` has
    # already committed to the subtree reading.
    planted = plant(
        db_session,
        external_id="init-arch-members-only",
        assemblies={},
        outside=("out1", "out2"),
        members=("out1", "out2"),
    )
    measured = extract_dependency_shape(db_session, planted.initiative)
    assert measured == shape()


def test_the_extractor_reaches_a_piece_nested_below_an_assembly(db_session: Session):
    # Live data reaches depth 3 (8 of 580 pieces), so the subtree walk is not a
    # one-level children query. A walk that stopped at the assemblies would
    # report 2 pieces here and a `longest_chain` of 0.
    planted = plant(
        db_session,
        external_id="init-arch-deep",
        assemblies={"A": ["a1"]},
        below={"a1": ["a1x", "a1y"]},
        edges=(("a1x", "a1y"),),
    )
    measured = extract_dependency_shape(db_session, planted.initiative)
    assert measured.pieces == 4
    assert measured.assemblies == 1
    assert measured.non_empty_assemblies == 1
    assert measured.internal_edges == 1
    assert measured.longest_chain == 2
    # Both ends sit under the SAME assembly, two levels down, so this is not a
    # cross-assembly edge. An implementation that read "the piece's assembly"
    # as "its parent" would call a1x and a1y different assemblies and report 1.
    assert measured.cross_assembly_edges == 0


def test_the_extractor_gives_the_same_answer_twice(db_session: Session):
    planted = _bridge_subtree(db_session)
    first = extract_dependency_shape(db_session, planted.initiative)
    second = extract_dependency_shape(db_session, planted.initiative)
    assert first == second


# --------------------------------------------------------------------------- #
# AC-2b — the ordered chain, first match wins, total
# --------------------------------------------------------------------------- #


def test_rule_one_answers_tower_for_a_single_assembly():
    # A single column: nothing to spread and nothing to converge. Long chain and
    # a high cross ratio are both present and both ignored, because rule 1 is
    # first — which is what makes this a precedence test as well as a rule test.
    chosen = classify_archetype(
        shape(
            pieces=10,
            assemblies=1,
            non_empty_assemblies=1,
            internal_edges=9,
            cross_assembly_edges=9,
            cross_ratio=1.0,
            longest_chain=10,
            convergence=5,
        )
    )
    assert chosen.archetype is StructureArchetype.TOWER
    assert chosen.rule == 1


def test_rule_one_answers_tower_for_the_empty_shape():
    # Total over EVERY shape, the empty one included: `init-pre-tinkercg-3` has
    # 0 subtree pieces and the classifier still answers. What is deferred at
    # zero pieces is the WRITE (UX-4), never the answer.
    chosen = classify_archetype(shape())
    assert chosen.archetype is StructureArchetype.TOWER
    assert chosen.rule == 1


def test_rule_two_answers_bridge_for_converging_workstreams():
    # `init-planning-that-7`'s real signals (measured 2026-12-10).
    chosen = classify_archetype(
        shape(
            pieces=53,
            assemblies=4,
            non_empty_assemblies=4,
            internal_edges=40,
            cross_assembly_edges=13,
            cross_ratio=13 / 40,
            longest_chain=6,
            convergence=2,
        )
    )
    assert chosen.archetype is StructureArchetype.BRIDGE
    assert chosen.rule == 2
    # And this row is ALSO a precedence test: rule 3 would answer Tower here
    # (chain 6 >= 4 assemblies), so Bridge only survives because rule 2 is
    # checked first.
    assert chosen.shape.longest_chain >= chosen.shape.non_empty_assemblies


def test_rule_three_answers_tower_for_deep_and_narrow():
    # `init-always-on-2`'s real signals: no cross-assembly edge at all, so rule
    # 2 cannot fire, and chain 6 >= 5 non-empty assemblies.
    chosen = classify_archetype(
        shape(
            pieces=111,
            assemblies=7,
            non_empty_assemblies=5,
            internal_edges=27,
            longest_chain=6,
        )
    )
    assert chosen.archetype is StructureArchetype.TOWER
    assert chosen.rule == 3


def test_rule_four_answers_village_for_independent_assemblies():
    # `init-app-security-4`'s real signals, and the reason rule 2 needs
    # `convergence` as well as `cross_ratio`: the ratio here is 100% off a
    # SINGLE edge, so a rule keyed on the ratio alone would call this Bridge.
    chosen = classify_archetype(
        shape(
            pieces=56,
            assemblies=4,
            non_empty_assemblies=4,
            internal_edges=1,
            cross_assembly_edges=1,
            cross_ratio=1.0,
            longest_chain=2,
            convergence=0,
        )
    )
    assert chosen.archetype is StructureArchetype.VILLAGE
    assert chosen.rule == 4


def test_the_tie_on_init_hive_office_6_is_decided_by_rule_twos_threshold():
    # AC-2b's "tie", which has no meaning under a first-match chain and is read
    # as a shape whose signals point at two archetypes. `init-hive-office-6` is
    # a real one (measured 2026-12-10): convergence 1 says Bridge, chain
    # 12 >= 3 non-empty assemblies says Tower, and rule 2's ratio threshold
    # decides — 13/77 = 0.169 is below 0.25, so rule 2 does not fire and rule 3
    # answers.
    hive = shape(
        pieces=60,
        assemblies=3,
        non_empty_assemblies=3,
        internal_edges=77,
        cross_assembly_edges=13,
        cross_ratio=13 / 77,
        longest_chain=12,
        convergence=1,
    )
    chosen = classify_archetype(hive)
    assert chosen.archetype is StructureArchetype.TOWER
    assert chosen.rule == 3
    # Both halves of the tie are really present, so this is a precedence test
    # and not a shape that only ever pointed one way.
    assert hive.convergence >= 1
    assert hive.longest_chain >= hive.non_empty_assemblies
    assert hive.cross_ratio < 0.25
    # And the threshold is what decides it: nudge the ratio over 0.25 and the
    # SAME shape is a Bridge. Nothing else about the shape changed.
    assert (
        classify_archetype(dataclasses.replace(hive, cross_ratio=0.25)).archetype
        is StructureArchetype.BRIDGE
    )


def test_the_classifier_returns_the_signals_that_chose():
    # "Returning the archetype together with the signal values that chose it":
    # the shape handed in, not a fresh measurement. A re-measurement is how the
    # reported signals and the decision drift apart.
    handed = shape(pieces=4, assemblies=2, non_empty_assemblies=2, longest_chain=2)
    chosen = classify_archetype(handed)
    assert chosen.shape == handed


# --------------------------------------------------------------------------- #
# BREAK — the thresholds, one mutation at a time
# --------------------------------------------------------------------------- #


def test_rule_one_fires_at_exactly_one_non_empty_assembly_and_not_at_two():
    # `<= 1` against `< 1`: at one non-empty assembly rule 1 must fire, and the
    # shape is otherwise a Village, so a `< 1` spelling answers Village here.
    one = shape(pieces=5, assemblies=1, non_empty_assemblies=1, longest_chain=0)
    assert classify_archetype(one).archetype is StructureArchetype.TOWER
    assert classify_archetype(one).rule == 1
    # And at two it must NOT fire. Chain 1 < 2 assemblies, no convergence, so
    # the chain falls through to Village — which is only visible because rule 1
    # declined.
    two = shape(pieces=5, assemblies=2, non_empty_assemblies=2, longest_chain=1)
    assert classify_archetype(two).archetype is StructureArchetype.VILLAGE
    assert classify_archetype(two).rule == 4


def test_rule_two_fires_at_exactly_one_convergence_and_not_at_zero():
    # `>= 1` against `>= 2`. The shape is otherwise a Village (chain 2 < 4), so
    # a raised threshold answers Village and a lowered one cannot be seen.
    converging = shape(
        pieces=20,
        assemblies=4,
        non_empty_assemblies=4,
        internal_edges=8,
        cross_assembly_edges=4,
        cross_ratio=0.5,
        longest_chain=2,
        convergence=1,
    )
    assert classify_archetype(converging).archetype is StructureArchetype.BRIDGE
    assert (
        classify_archetype(dataclasses.replace(converging, convergence=0)).archetype
        is StructureArchetype.VILLAGE
    )


def test_rule_two_fires_at_exactly_a_quarter_cross_ratio_and_not_below():
    # `>= 0.25` against `> 0.25`. Both sides of the boundary, on one shape.
    at_threshold = shape(
        pieces=20,
        assemblies=4,
        non_empty_assemblies=4,
        internal_edges=8,
        cross_assembly_edges=2,
        cross_ratio=0.25,
        longest_chain=2,
        convergence=1,
    )
    assert classify_archetype(at_threshold).archetype is StructureArchetype.BRIDGE
    below = dataclasses.replace(at_threshold, cross_ratio=0.25 - 1e-9)
    assert classify_archetype(below).archetype is StructureArchetype.VILLAGE


def test_rule_three_fires_when_the_chain_equals_the_assembly_count():
    # `>=` against `>`. At equality rule 3 must fire; one below it must not, and
    # the shape then falls to Village, so both directions are visible.
    equal = shape(
        pieces=20, assemblies=4, non_empty_assemblies=4, internal_edges=5, longest_chain=4
    )
    assert classify_archetype(equal).archetype is StructureArchetype.TOWER
    assert classify_archetype(equal).rule == 3
    one_below = dataclasses.replace(equal, longest_chain=3)
    assert classify_archetype(one_below).archetype is StructureArchetype.VILLAGE
    assert classify_archetype(one_below).rule == 4


def test_the_classifier_is_total_over_a_grid_of_shapes():
    # Totality as an enumeration rather than a claim: every combination of the
    # four signals the rules read, including every zero and every boundary,
    # returns a real member and raises nothing.
    answered: set[StructureArchetype] = set()
    for non_empty in (0, 1, 2, 3, 4):
        for convergence in (0, 1, 2):
            for ratio in (0.0, 0.24, 0.25, 0.26, 1.0):
                for chain in (0, 1, 3, 4, 12):
                    chosen = classify_archetype(
                        shape(
                            pieces=max(non_empty, 1) * 3,
                            assemblies=non_empty,
                            non_empty_assemblies=non_empty,
                            internal_edges=0 if ratio == 0.0 else 8,
                            cross_assembly_edges=round(ratio * 8),
                            cross_ratio=ratio,
                            longest_chain=chain,
                            convergence=convergence,
                        )
                    )
                    assert chosen.archetype in set(StructureArchetype)
                    assert chosen.rule in {1, 2, 3, 4}
                    answered.add(chosen.archetype)
    # BREAK: a grid that only ever produced one answer would pass every row
    # above. All three must be reachable, which is also what keeps AC-4's
    # fixture from being the only place the chain is exercised.
    assert answered == set(StructureArchetype)


def test_the_classifier_gives_the_same_answer_twice():
    one = shape(
        pieces=60,
        assemblies=3,
        non_empty_assemblies=3,
        internal_edges=77,
        cross_assembly_edges=13,
        cross_ratio=13 / 77,
        longest_chain=12,
        convergence=1,
    )
    assert classify_archetype(one) == classify_archetype(one)


def test_the_enum_carries_three_members_and_no_unchosen():
    # AC-3a — three members, no fourth for "unchosen". The third state is the
    # column being NULL, because a `''` sentinel in a column typed by a StrEnum
    # is the stringly-typed vocabulary the `py-organization` gate targets.
    assert [member.value for member in StructureArchetype] == ["tower", "bridge", "village"]
