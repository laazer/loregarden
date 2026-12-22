"""AC-3c — EVERY writer of `tickets.archetype` refuses a non-initiative, from one predicate.

lg-construction-view-2895. AC-3a enumerates WHICH functions may assign the
column; it never asks WHAT they assign it to. This module asks the second
question, over the same enumeration, because the two writers are asymmetric in a
way that makes a wrong row permanent:

- AC-3's freeze makes `choose_archetype` return a stored value UNCHANGED
  forever, however the subtree grows.
- `set_archetype` — the only other writer, and the only operator-reachable one —
  refuses the same ticket with UX-3's sentence (b) BEFORE it could clear or
  correct that value.

So a non-initiative row written once by `choose_archetype` could never be taken
back by any code path that exists. The refusal at the WRITE boundary is
therefore the whole remedy, which is why this is a criterion of its own and why
the guard is tested as an ENUMERATION rather than as one path: a third writer
added later fails this module instead of quietly reopening the state.

WHY THE GUARD IS A LOOP OVER A SHARED LIST. `ARCHETYPE_WRITERS` lives in
`tests/archetype_shapes.py` and is read by AC-3a's source census and by this
module's `WRITER_CALLS`. A second hand-written list here would be exactly the
drift this criterion exists to prevent, one level up: AC-3a's census would learn
about a new writer while this suite kept passing over the two it knew.

THERE IS NOTHING TO REPAIR AT THIS COMMIT, and that is a measured claim rather
than an assumption:

- `tickets.archetype` is a NEW column, added by this ticket's own migration
  (`db/versions/initiative_archetype.py`), and that migration has NOT been
  applied to the live database — a worktree migration must not reach it
  (`db/shared_database_guard.py`), so no live row has the column yet.
- No production code calls `choose_archetype` at this commit: the transport that
  would is lg-construction-view-2896's, which is also why the asymmetry above
  was invisible until it was reasoned about. The only callers are
  `set_archetype`'s precondition check and these suites.

Once the migration lands, the read-only count that would find any row this guard
should have refused is:

    select count(*) from tickets where archetype is not null and work_item_type != 'initiative'

It must answer 0. Run it read-only (`mode=ro&immutable=1`); a non-zero answer is
a repair task, not a test failure, and would mean a writer reached live without
this guard.

WHAT A WRONG IMPLEMENTATION WOULD LOOK LIKE, and the row that kills each:

  guard inline in `set_archetype` only                 every row below
  guard that fires but AFTER the subtree read/assign   `..._before_it_reads_the_subtree`,
                                                       `..._before_it_reads_a_stored_value`
  guard comparing against MILESTONE only               `..._refuses_every_non_initiative_type`
  two raise sites, two wordings                        `..._byte_identical_across_writers`,
                                                       `..._sentence_exists_once_in_the_source`
  a guard that refuses everything                      `..._still_accept_an_initiative`
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path

import pytest
from loregarden.models.domain import (
    StructureArchetype,
    Ticket,
    WorkItemType,
)
from loregarden.services.archetype_choice import choose_archetype, set_archetype
from loregarden.services.seed import seed_database
from sqlmodel import Session
from tests.archetype_shapes import (
    ARCHETYPE_WRITERS,
    NOT_AN_INITIATIVE,
    NOT_AN_INITIATIVE_CLAUSE,
    StatementCounter,
    plant,
)

SOURCE_ROOT = Path(__file__).resolve().parents[1] / "loregarden"

CHOICE_MODULE = SOURCE_ROOT / "services" / "archetype_choice.py"

#: Every type a ticket can carry except the one that may hold an archetype. Read
#: from the enum rather than listed, so a seventh work item type is covered the
#: day it is added instead of the day someone remembers this list.
NON_INITIATIVE_TYPES = tuple(
    member for member in WorkItemType if member is not WorkItemType.INITIATIVE
)


def _call_choose(session: Session, ticket: Ticket) -> None:
    choose_archetype(session, ticket)


def _call_set(session: Session, ticket: Ticket) -> None:
    # A VALID archetype name, because UX-3's order puts (c) unknown name ahead
    # of (b): a typo here would make every row below pass on the wrong sentence.
    set_archetype(
        session,
        ticket,
        archetype=StructureArchetype.TOWER.value,
        actor="operator",
    )


#: The enumerated writers, each as a call. Keys are checked against
#: `ARCHETYPE_WRITERS` below, so this mapping cannot fall behind the census.
WRITER_CALLS: dict[str, Callable[[Session, Ticket], None]] = {
    "services/archetype_choice.py::choose_archetype": _call_choose,
    "services/archetype_choice.py::set_archetype": _call_set,
}

WRITER_IDS = sorted(WRITER_CALLS)


@pytest.fixture(autouse=True)
def _seeded(db_session: Session) -> None:
    seed_database(db_session)


def _milestone_with_pieces(session: Session, external_id: str) -> Ticket:
    """A MILESTONE carrying a real subtree: three assemblies and four leaves.

    Pieces, deliberately. A root with none would be refused by sentence (d)
    ("nothing to shape") as well, and the test could not say which condition
    answered — which is the whole content of a guard-ordering criterion.
    """
    planted = plant(
        session,
        external_id=external_id,
        assemblies={"A": ["a1"], "B": ["b1"], "C": ["c1"]},
        edges=(("c1", "a1"), ("c1", "b1")),
        root_type=WorkItemType.MILESTONE,
    )
    assert planted.initiative.work_item_type is WorkItemType.MILESTONE
    return planted.initiative


# --------------------------------------------------------------------------- #
# The enumeration itself — this module cannot fall behind AC-3a's census
# --------------------------------------------------------------------------- #


def test_every_enumerated_writer_is_exercised_here():
    # The mechanism AC-3c asks for: a third writer added to the census appears
    # here as a missing key and fails, rather than being guarded by nobody.
    assert set(WRITER_CALLS) == set(ARCHETYPE_WRITERS), sorted(
        set(WRITER_CALLS).symmetric_difference(ARCHETYPE_WRITERS)
    )
    # BREAK: an empty enumeration would make every parameterized row below
    # vacuous while the file still reported a column of passes.
    assert len(WRITER_CALLS) >= 2


# --------------------------------------------------------------------------- #
# The guard — every writer refuses, with the one sentence
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("writer", WRITER_IDS)
def test_every_writer_refuses_a_milestone_carrying_pieces(writer: str, db_session: Session):
    milestone = _milestone_with_pieces(db_session, f"lg-guard-{WRITER_IDS.index(writer)}")
    revision = milestone.revision
    with pytest.raises(ValueError) as refused:
        WRITER_CALLS[writer](db_session, milestone)
    assert str(refused.value) == NOT_AN_INITIATIVE.format(external_id=milestone.external_id)
    # Nothing was written: not the column, and not the bookkeeping either. A
    # guard that raises AFTER assigning would leave the row in exactly the state
    # no code path can take back.
    db_session.rollback()
    db_session.refresh(milestone)
    assert milestone.archetype is None
    assert milestone.revision == revision


@pytest.mark.parametrize("writer", WRITER_IDS)
def test_every_writer_refuses_a_milestone_with_no_pieces(writer: str, db_session: Session):
    # UX-3's order is (c), (b), (d), (a): "not an initiative" is answered BEFORE
    # "nothing to shape", so an empty milestone gets sentence (b) and not (d).
    # BREAK: a guard placed after the pieces check would answer (d) here, and
    # `choose_archetype` would answer TOWER for an empty milestone rather than
    # refusing it at all.
    planted = plant(
        db_session,
        external_id=f"lg-guard-empty-{WRITER_IDS.index(writer)}",
        assemblies={},
        root_type=WorkItemType.MILESTONE,
    )
    with pytest.raises(ValueError) as refused:
        WRITER_CALLS[writer](db_session, planted.initiative)
    assert str(refused.value) == NOT_AN_INITIATIVE.format(
        external_id=planted.initiative.external_id
    )


@pytest.mark.parametrize("work_item_type", [member.value for member in NON_INITIATIVE_TYPES])
def test_choose_archetype_refuses_every_non_initiative_type(
    work_item_type: str, db_session: Session
):
    # BREAK: a guard spelled `work_item_type is WorkItemType.MILESTONE` passes
    # the milestone rows above and writes an archetype onto a feature, a
    # capability, a task or a bug. The criterion says "not INITIATIVE", so every
    # other member is a row.
    planted = plant(
        db_session,
        external_id=f"lg-guard-type-{work_item_type}",
        assemblies={"A": ["a1"]},
        root_type=WorkItemType(work_item_type),
    )
    with pytest.raises(ValueError) as refused:
        choose_archetype(db_session, planted.initiative)
    assert str(refused.value) == NOT_AN_INITIATIVE.format(
        external_id=planted.initiative.external_id
    )
    db_session.rollback()
    db_session.refresh(planted.initiative)
    assert planted.initiative.archetype is None


def test_the_refusal_is_byte_identical_across_writers(db_session: Session):
    # The criterion's own words: the two writers "cannot drift into two
    # wordings". Asserting each against the template separately would pass with
    # two copies of the template in the source; this compares the two writers'
    # actual messages to each other, on ONE ticket, so a reworded copy fails
    # even if both copies are grammatical.
    milestone = _milestone_with_pieces(db_session, "lg-guard-identical")
    messages = []
    for writer in WRITER_IDS:
        with pytest.raises(ValueError) as refused:
            WRITER_CALLS[writer](db_session, milestone)
        messages.append(str(refused.value))
        db_session.rollback()
    assert len(set(messages)) == 1, messages
    assert messages[0] == NOT_AN_INITIATIVE.format(external_id=milestone.external_id)


# --------------------------------------------------------------------------- #
# `choose_archetype` refuses BEFORE it reads or assigns
# --------------------------------------------------------------------------- #


def test_choose_archetype_refuses_before_it_reads_the_subtree(db_session: Session):
    # "refuses before it READS" as a measurement rather than a reading of the
    # code: the extractor is `depth + 2` statements, so a guard placed after it
    # shows up as SELECTs issued before the refusal.
    milestone = _milestone_with_pieces(db_session, "lg-guard-before-read")
    db_session.refresh(milestone)
    with StatementCounter(db_session) as counted, pytest.raises(ValueError):
        choose_archetype(db_session, milestone)
    assert counted.selects == [], counted.selects


def test_choose_archetype_refuses_before_it_reads_a_stored_value(db_session: Session):
    # The repair asymmetry, as a row. A value already on a non-initiative row —
    # the state this guard exists to make unreachable — must NOT be handed back
    # as an answer: `choose_archetype` returns a stored value unchanged forever,
    # so reading before guarding is how a wrong row becomes permanent truth.
    milestone = _milestone_with_pieces(db_session, "lg-guard-stored")
    milestone.archetype = StructureArchetype.TOWER
    db_session.add(milestone)
    db_session.commit()
    db_session.refresh(milestone)
    with pytest.raises(ValueError) as refused:
        choose_archetype(db_session, milestone)
    assert str(refused.value) == NOT_AN_INITIATIVE.format(external_id=milestone.external_id)


# --------------------------------------------------------------------------- #
# ONE shared predicate, not two spellings
# --------------------------------------------------------------------------- #


def _sentence_sites() -> list[tuple[str, str]]:
    """(module, enclosing function) for every occurrence of sentence (b)'s clause.

    An f-string is a `JoinedStr` whose literal halves are `Constant`s, so the
    clause is found whether the sentence is interpolated inline or held in a
    module-level constant.
    """
    sites: list[tuple[str, str]] = []
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        source = path.read_text()
        if NOT_AN_INITIATIVE_CLAUSE not in source:
            continue
        tree = ast.parse(source)
        enclosing: dict[ast.AST, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                for child in ast.walk(node):
                    enclosing.setdefault(child, node.name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if NOT_AN_INITIATIVE_CLAUSE in node.value:
                    rel = path.relative_to(SOURCE_ROOT).as_posix()
                    sites.append((rel, enclosing.get(node, "<module>")))
    return sites


def test_the_sentence_exists_once_in_the_source():
    # BREAK: the behavioural rows above are satisfied by two `raise` sites
    # carrying the same text today, which is one edit away from two wordings.
    # One occurrence in the whole server source is what makes drift impossible
    # rather than merely absent.
    sites = _sentence_sites()
    assert len(sites) == 1, sites


def test_both_writers_raise_it_through_one_shared_predicate():
    # The criterion's "one shared predicate rather than two spellings of the
    # same comparison", pinned structurally so the behavioural rows cannot be
    # satisfied by copy-paste. The predicate is located by the unique home of
    # the sentence rather than by a name this test invents, so the implementer
    # chooses the name and this row still holds.
    (module, holder) = _sentence_sites()[0]
    source = (SOURCE_ROOT / module).read_text()
    tree = ast.parse(source)
    functions = {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    if holder == "<module>":
        # The sentence is a module-level constant; the predicate is the one
        # function that reads it.
        constants = [
            target.id
            for node in tree.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name) and NOT_AN_INITIATIVE_CLAUSE in ast.dump(node.value)
        ]
        assert len(constants) == 1, constants
        readers = [
            name
            for name, node in functions.items()
            if any(
                isinstance(child, ast.Name) and child.id == constants[0] for child in ast.walk(node)
            )
        ]
        assert len(readers) == 1, readers
        predicate = readers[0]
    else:
        predicate = holder
    # It is NOT one of the writers: a sentence raised inside `set_archetype` is
    # exactly the single-spelling-in-one-place state this criterion rejects,
    # because the other writer then has no way to reach it.
    assert predicate not in {"choose_archetype", "set_archetype"}, predicate
    # And both writers call it.
    for writer in ("choose_archetype", "set_archetype"):
        called = {
            child.func.id
            for child in ast.walk(functions[writer])
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
        }
        assert predicate in called, (writer, sorted(called))


def test_the_comparison_is_spelled_once_in_the_choice_module():
    # The other half of "one shared predicate": the predicate may be the only
    # place the comparison is written. Two `WorkItemType.INITIATIVE` sites in
    # this module is two spellings, whichever one raises.
    source = CHOICE_MODULE.read_text()
    assert source.count("WorkItemType.INITIATIVE") <= 1, source.count("WorkItemType.INITIATIVE")


# --------------------------------------------------------------------------- #
# Non-vacuity — the guard refuses non-initiatives, not everything
# --------------------------------------------------------------------------- #


def test_both_writers_still_accept_an_initiative(db_session: Session):
    # BREAK: `raise ValueError(sentence)` unconditionally passes every row
    # above. An initiative with pieces must still be chosen for and re-chosen.
    planted = plant(
        db_session,
        external_id="init-guard-accepts",
        assemblies={"A": ["a1"], "B": ["b1"], "C": ["c1"]},
        edges=(("c1", "a1"), ("c1", "b1")),
    )
    decided = choose_archetype(db_session, planted.initiative)
    assert decided.stored is True
    assert decided.archetype is StructureArchetype.BRIDGE
    db_session.refresh(planted.initiative)
    other = StructureArchetype.VILLAGE
    changed = set_archetype(
        db_session,
        planted.initiative,
        archetype=other.value,
        actor="operator",
    )
    assert changed.chosen is other
    assert changed.previous is StructureArchetype.BRIDGE
    db_session.refresh(planted.initiative)
    assert planted.initiative.archetype is other
