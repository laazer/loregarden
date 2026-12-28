"""AC-4 — the seven live initiatives' shapes, and the classifier run over them.

lg-construction-view-2895. This module is the fixture that keeps the classifier
honest against the data it was designed for. It holds SHAPE RECORDS — counts
and edge measures — and never database rows, so it runs in milliseconds, in CI,
with no live database anywhere near it.

HOW THE NUMBERS WERE MEASURED. Read-only, against `data/loregarden.db`, on
2026-12-10, by the plan stage of this ticket (artifact `4a904525`). Nothing in
this module writes, and nothing in it opens the live database: the measurement
happened once and its result is the table below.

RE-MEASURE RATHER THAN COPY. A later stage that re-measures and disagrees with
a row has found that THE TABLE IS STALE, not that the rule is wrong: record the
new numbers, re-date this docstring, and say which rows moved. Never adjust a
threshold to reproduce a figure here — the thresholds are AC-2b's and the
fixture exists to be broken by a changed rule, which is the opposite of being
tuned to one.

UX-5 — THE VOLUMES, so a later re-measure can see them move. Subtree pieces per
initiative, largest first: 292, 111, 60, 56, 53, 10, 0. Assemblies alongside:
14, 7, 3, 4, 4, 1, 0. The maximum is `init-tinkercg-build-1` at 292 pieces
across 14 assemblies, tree depth 2. At that volume the extractor and the
operation each stay ONE READ of the parent subtree, spelled as a statement count
of `depth + 2`: one statement per frontier level of the subtree walk selecting
`(id, parent_ticket_id)` — the shape at `services/ticket_dependencies.py:147-157`,
reused rather than reinvented, which yields membership and tree shape in one
pass — plus exactly one for the internal `ticket_dependencies` rows. That is 4
statements at the live maximum and 5 at depth 3. The statement count itself is
tested in `test_archetype_choice.py`; what this module carries is the volume the
count is claimed at.

WHAT EACH ROW IS SENSITIVE TO, which is AC-4's own requirement that the module
name it. Measured as mutations of the real chain, in
`test_a_mutated_threshold_turns_a_row_red` below:

  init-conversation-workbench-5  rule 1's `<= 1`   (its 1 non-empty assembly)
  init-app-security-4            rule 2's `>= 1`   (100% cross ratio, 0 convergence)
  init-hive-office-6             rule 2's `>= 0.25` (the real tie, at 0.169)
  init-planning-that-7           rule 2's `>= 0.25` (at 0.325)
  init-always-on-2               rule 3's SIGNAL   (chain against NON-EMPTY, not all, assemblies)
  init-tinkercg-build-1          none in isolation (rule 2 fires on it under every mutation tried)
  init-pre-tinkercg-3            none              (the empty shape; rule 1 answers it at `<= 0` too)

AND THE GAP, disclosed rather than left for a reader to assume away. Three
single-threshold mutations change NO row of this fixture, because no live
initiative sits on the boundary they move:

  rule 1 loosened to `<= 2`      no live initiative has exactly 2 non-empty assemblies
  rule 2 raised to `>= 2`        the only initiative at convergence 1 (hive) is already
                                 refused by the ratio, so the convergence bound is slack
  rule 3's `>=` turned into `>`  the only initiative at chain == non-empty assemblies is
                                 tinkercg (14 == 14), which rule 2 decides before rule 3
                                 is reached

So AC-4's "mutating any single threshold turns at least one row red" is true for
each NAMED threshold under at least one mutation, and false for those three
directions. The three are covered instead by the synthetic boundary rows in
`test_construction_archetype.py`
(`test_rule_one_fires_at_exactly_one_non_empty_assembly_and_not_at_two`,
`test_rule_two_fires_at_exactly_one_convergence_and_not_at_zero`,
`test_rule_three_fires_when_the_chain_equals_the_assembly_count`), which is
where a boundary no live initiative stands on belongs. `test_the_live_fixture_does_not_cover_these_mutations`
pins the gap, so it narrows when live data grows onto one of those boundaries
rather than being rediscovered.
"""

from __future__ import annotations

import dataclasses

from loregarden.models.domain import StructureArchetype
from loregarden.services.construction_archetype import DependencyShape, classify_archetype

#: When the table below was measured, read-only, against the live database.
MEASURED_ON = "2026-12-10"


@dataclasses.dataclass(frozen=True)
class LiveShapeRow:
    """One live initiative's measured shape, its expected answer, and its fate."""

    external_id: str
    shape: DependencyShape
    archetype: StructureArchetype
    #: Which of AC-2b's four rules answers it, first match wins.
    rule: int
    #: Whether `choose_archetype` WRITES the answer. UX-4: the archetype is
    #: persisted the first time the subtree holds at least one piece, and never
    #: before, so an initiative with 0 subtree pieces stores nothing even though
    #: the classifier still answers Tower for it.
    stored: bool
    #: Tree depth, which is what UX-5's `depth + 2` statement count is read at.
    depth: int


def _shape(
    *,
    pieces: int,
    assemblies: int,
    non_empty_assemblies: int,
    internal_edges: int,
    cross_assembly_edges: int,
    longest_chain: int,
    convergence: int,
) -> DependencyShape:
    """The row's measures, with `cross_ratio` DERIVED rather than typed again.

    Derived on purpose: a hand-typed ratio is a second place for the same fact
    and the one a transcription error hides in — and the 0-edge case, which 2 of
    the 7 initiatives are, is exactly where that error reads as plausible.
    """
    return DependencyShape(
        pieces=pieces,
        assemblies=assemblies,
        non_empty_assemblies=non_empty_assemblies,
        internal_edges=internal_edges,
        cross_assembly_edges=cross_assembly_edges,
        cross_ratio=0.0 if internal_edges == 0 else cross_assembly_edges / internal_edges,
        longest_chain=longest_chain,
        convergence=convergence,
    )


#: The seven live initiatives, measured `MEASURED_ON`. Largest subtree first.
LIVE_SHAPES: tuple[LiveShapeRow, ...] = (
    LiveShapeRow(
        external_id="init-tinkercg-build-1",
        shape=_shape(
            pieces=292,
            assemblies=14,
            non_empty_assemblies=14,
            internal_edges=257,
            cross_assembly_edges=111,
            longest_chain=14,
            convergence=19,
        ),
        archetype=StructureArchetype.BRIDGE,
        rule=2,
        stored=True,
        depth=2,
    ),
    LiveShapeRow(
        external_id="init-always-on-2",
        shape=_shape(
            pieces=111,
            assemblies=7,
            non_empty_assemblies=5,
            internal_edges=27,
            cross_assembly_edges=0,
            longest_chain=6,
            convergence=0,
        ),
        archetype=StructureArchetype.TOWER,
        rule=3,
        stored=True,
        depth=3,
    ),
    LiveShapeRow(
        external_id="init-hive-office-6",
        shape=_shape(
            pieces=60,
            assemblies=3,
            non_empty_assemblies=3,
            internal_edges=77,
            cross_assembly_edges=13,
            longest_chain=12,
            convergence=1,
        ),
        archetype=StructureArchetype.TOWER,
        rule=3,
        stored=True,
        depth=2,
    ),
    LiveShapeRow(
        external_id="init-app-security-4",
        shape=_shape(
            pieces=56,
            assemblies=4,
            non_empty_assemblies=4,
            internal_edges=1,
            cross_assembly_edges=1,
            longest_chain=2,
            convergence=0,
        ),
        archetype=StructureArchetype.VILLAGE,
        rule=4,
        stored=True,
        depth=3,
    ),
    LiveShapeRow(
        external_id="init-planning-that-7",
        shape=_shape(
            pieces=53,
            assemblies=4,
            non_empty_assemblies=4,
            internal_edges=40,
            cross_assembly_edges=13,
            longest_chain=6,
            convergence=2,
        ),
        archetype=StructureArchetype.BRIDGE,
        rule=2,
        stored=True,
        depth=2,
    ),
    LiveShapeRow(
        external_id="init-conversation-workbench-5",
        shape=_shape(
            pieces=10,
            assemblies=1,
            non_empty_assemblies=1,
            internal_edges=0,
            cross_assembly_edges=0,
            longest_chain=0,
            convergence=0,
        ),
        archetype=StructureArchetype.TOWER,
        rule=1,
        stored=True,
        depth=2,
    ),
    LiveShapeRow(
        # UX-4's row, and the one AC-4 names explicitly: 0 subtree pieces
        # against 97 `initiative_members` rows. The classifier ANSWERS Tower by
        # rule 1; nothing is written. Both halves are recorded, because a row
        # carrying only the answer would read as a stored Tower and that is the
        # state UX-4 exists to prevent.
        external_id="init-pre-tinkercg-3",
        shape=_shape(
            pieces=0,
            assemblies=0,
            non_empty_assemblies=0,
            internal_edges=0,
            cross_assembly_edges=0,
            longest_chain=0,
            convergence=0,
        ),
        archetype=StructureArchetype.TOWER,
        rule=1,
        stored=False,
        depth=0,
    ),
)


def test_the_real_classifier_answers_every_live_shape_as_recorded():
    for row in LIVE_SHAPES:
        chosen = classify_archetype(row.shape)
        assert (row.external_id, chosen.archetype, chosen.rule) == (
            row.external_id,
            row.archetype,
            row.rule,
        )


def test_init_pre_tinkercg_3_answers_tower_and_stores_nothing():
    (row,) = [r for r in LIVE_SHAPES if r.external_id == "init-pre-tinkercg-3"]
    # BOTH facts, as AC-4 requires of this row.
    assert classify_archetype(row.shape).archetype is StructureArchetype.TOWER
    assert classify_archetype(row.shape).rule == 1
    assert row.stored is False
    assert row.shape.pieces == 0
    # And it is the ONLY unwritten row: every other live initiative holds at
    # least one subtree piece, so UX-4's deferral is about one real initiative
    # rather than a condition nothing meets.
    assert [r.external_id for r in LIVE_SHAPES if not r.stored] == ["init-pre-tinkercg-3"]
    assert all(r.shape.pieces >= 1 for r in LIVE_SHAPES if r.stored)


def test_the_fixture_reaches_all_three_archetypes():
    # Non-vacuity, and the reason the trap about `is_integration_point` matters:
    # a rule keyed on that flag labels all six non-empty initiatives Bridge, and
    # this row is what refuses a fixture in which every answer is the same.
    answered = [row.archetype for row in LIVE_SHAPES]
    assert set(answered) == set(StructureArchetype)
    assert sorted(answered.count(a) for a in set(StructureArchetype)) == [1, 2, 4]


def test_the_fixture_is_dated_and_carries_the_ux_5_volumes():
    assert MEASURED_ON == "2026-12-10"
    assert len(LIVE_SHAPES) == 7
    volumes = [row.shape.pieces for row in LIVE_SHAPES]
    assert volumes == [292, 111, 60, 56, 53, 10, 0]
    assert [row.shape.assemblies for row in LIVE_SHAPES] == [14, 7, 3, 4, 4, 1, 0]
    # The maximum is the volume UX-5's one-read claim is made at.
    assert max(volumes) == 292
    assert max(row.shape.assemblies for row in LIVE_SHAPES) == 14
    # And the docstring carries them, so a re-measure that edits the table and
    # forgets the prose is a red row rather than a stale paragraph.
    doc = __doc__ or ""
    assert "292, 111, 60, 56, 53, 10, 0" in doc
    assert "14, 7, 3, 4, 4, 1, 0" in doc
    assert MEASURED_ON in doc
    assert "depth + 2" in doc


def test_the_zero_edge_rows_carry_both_zero_signals():
    edgeless = [row for row in LIVE_SHAPES if row.shape.internal_edges == 0]
    # Two of the seven, which is why the criterion names both zero cases: the
    # ratio and the chain are otherwise undefined on 2 of 7 real initiatives.
    assert {row.external_id for row in edgeless} == {
        "init-conversation-workbench-5",
        "init-pre-tinkercg-3",
    }
    for row in edgeless:
        assert row.shape.cross_ratio == 0.0
        assert row.shape.longest_chain == 0


# --------------------------------------------------------------------------- #
# AC-4 — threshold sensitivity, measured as mutations of the real chain
# --------------------------------------------------------------------------- #


def _mutant(
    shape: DependencyShape,
    *,
    rule_one_bound: int = 1,
    convergence_bound: int = 1,
    ratio_bound: float = 0.25,
    rule_three_strict: bool = False,
    rule_three_reads_all_assemblies: bool = False,
) -> StructureArchetype:
    """AC-2b's chain with one threshold moved, for the sensitivity rows only.

    A deliberate restatement of the chain, and the only one in this suite: a
    mutation test needs a knob the real function does not expose. Every other
    row here runs `classify_archetype` itself, so this copy cannot stand in for
    the rule — it can only disagree with it, which is the whole job.
    """
    if shape.non_empty_assemblies <= rule_one_bound:
        return StructureArchetype.TOWER
    if shape.convergence >= convergence_bound and shape.cross_ratio >= ratio_bound:
        return StructureArchetype.BRIDGE
    against = shape.assemblies if rule_three_reads_all_assemblies else shape.non_empty_assemblies
    if shape.longest_chain > against if rule_three_strict else shape.longest_chain >= against:
        return StructureArchetype.TOWER
    return StructureArchetype.VILLAGE


def test_the_mutant_chain_agrees_with_the_real_one_when_unmutated():
    # The control. Without it a mutant that disagreed everywhere — a typo in the
    # copy above — would look like perfect sensitivity.
    for row in LIVE_SHAPES:
        assert (row.external_id, _mutant(row.shape)) == (row.external_id, row.archetype)


def test_a_mutated_threshold_turns_a_row_red():
    # Each named threshold, with the mutation the live fixture catches and the
    # row that catches it. Named rather than counted, so a later re-measure that
    # moves a row can see which claim it moved.
    cases = [
        ("rule 1's <= 1", {"rule_one_bound": 0}, "init-conversation-workbench-5"),
        ("rule 2's >= 1", {"convergence_bound": 0}, "init-app-security-4"),
        ("rule 2's >= 0.25, lowered", {"ratio_bound": 0.15}, "init-hive-office-6"),
        ("rule 2's >= 0.25, raised", {"ratio_bound": 0.35}, "init-planning-that-7"),
        (
            "rule 3's signal",
            {"rule_three_reads_all_assemblies": True},
            "init-always-on-2",
        ),
    ]
    for label, mutation, expected_red in cases:
        reddened = [
            row.external_id
            for row in LIVE_SHAPES
            if _mutant(row.shape, **mutation) != row.archetype
        ]
        assert reddened, f"{label} changed no row of the live fixture"
        assert expected_red in reddened, (label, reddened)


def test_the_live_fixture_does_not_cover_these_mutations():
    # The gap, pinned so it narrows rather than being rediscovered. Each of
    # these changes NO row, because no live initiative stands on the boundary it
    # moves — the reasons are in this module's docstring, and the synthetic
    # boundary rows in `test_construction_archetype.py` cover all three.
    #
    # When live data grows onto one of these boundaries this row goes red, which
    # is the correct direction: the fixture got stronger and the docstring's
    # disclosure is now wrong.
    uncovered = [
        ("rule 1 loosened to <= 2", {"rule_one_bound": 2}),
        ("rule 2 raised to >= 2", {"convergence_bound": 2}),
        ("rule 3's >= turned into >", {"rule_three_strict": True}),
    ]
    for label, mutation in uncovered:
        reddened = [
            row.external_id
            for row in LIVE_SHAPES
            if _mutant(row.shape, **mutation) != row.archetype
        ]
        assert reddened == [], (
            f"{label} now turns {reddened} red: the live fixture covers it, so remove it "
            "from this list and from the module docstring's disclosure"
        )
