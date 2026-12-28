"""AC-3, UX-4 and UX-5 — persisting the choice, freezing it, and reading it once.

lg-construction-view-2895. Three claims, each of which is about WHEN rather
than WHAT:

- AC-3a — `tickets.archetype` is NULLABLE and holds a `StructureArchetype` or
  NULL. Not `NOT NULL DEFAULT ''`: UX-4 needs a third state, and a `''` sentinel
  in a column typed by a `StrEnum` makes every reader compare against a value
  absent from the enum, which is the stringly-typed vocabulary the
  `py-organization` gate targets. `block_kind: BlockKind | None`
  (`tables.py:238`) is this repository's precedent for "an enum value, or not
  yet". There is NO fourth enum member.
- AC-3b — the stored value is returned unchanged after the subtree gains pieces
  that would reclassify it. Shown, not assumed: the test asserts both that the
  stored answer holds AND that the classifier run directly over the new shape
  gives a different one, so the freeze is a measured difference rather than a
  tautology over a shape nothing would reclassify.
- UX-4 — the write happens the first time the subtree holds at least one piece
  and never before. The classifier stays TOTAL and still answers Tower at zero
  (AC-2b rule 1); what is deferred is the write. Reason: AC-3 then holds a value
  picked from no evidence against the initiative forever, and the operator has
  to spend an explicit re-choice to get the shape they would have had for free.
- UX-5 — `depth + 2` statements, at the live maximum and at a tenth of it.

THE TRAP a later stage must not walk into. `choose_archetype` WRITES on a read
path, so it must not be called from a read-strict operation
(`ReadOperationWrote`, `operations/spec.py`). This ticket adds no read operation
that calls it, the module docstring has to say so, and the row below asserts
that no read operation reaches it — because the transport that exposes the
archetype is lg-construction-view-2896's, and that is the stage that would wire
it into a read.

NAMES PINNED HERE, since AC-3 states the behaviour and not the spelling:
`services.archetype_choice` exports `choose_archetype(session, initiative)`
returning a record with `.archetype`, `.stored` and `.signals`, and
`set_archetype(session, initiative, archetype=..., actor=..., reason="")`
returning a record with `.ticket`, `.previous`, `.chosen` and `.summary`.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from loregarden.db.versions import REGISTRY
from loregarden.models.domain import (
    StructureArchetype,
    Ticket,
    UpdateTicketRequest,
)
from loregarden.services.archetype_choice import choose_archetype, set_archetype
from loregarden.services.construction_archetype import (
    classify_archetype,
    extract_dependency_shape,
)
from loregarden.services.operations import OPERATIONS, Effect
from loregarden.services.operations.ticket_writes import TicketUpdateArgs
from loregarden.services.seed import seed_database
from sqlmodel import Session
from tests.archetype_shapes import (
    ARCHETYPE_WRITERS,
    StatementCounter,
    extend,
    plant,
)

SOURCE_ROOT = Path(__file__).resolve().parents[1] / "loregarden"

CHOICE_MODULE = SOURCE_ROOT / "services" / "archetype_choice.py"

#: The migration list's tail at write time (`db/versions/drop_dead_feature_tables.py`).
TAIL_AT_WRITE_TIME = "20261210_drop_dead_feature_tables"


@pytest.fixture(autouse=True)
def _seeded(db_session: Session) -> None:
    seed_database(db_session)


# --------------------------------------------------------------------------- #
# AC-3a — the column, the schema surface, and who may write it
# --------------------------------------------------------------------------- #


def test_the_column_is_nullable_and_typed_by_the_enum():
    column = Ticket.__table__.columns["archetype"]
    assert column.nullable is True
    # No server default, and in particular no `''`: the third state is NULL.
    assert column.default is None
    assert column.server_default is None
    # Values are stored, not member names, as every enum column here is
    # (`models.domain.enums.str_enum_column`).
    assert set(column.type.enums) == {"tower", "bridge", "village"}


def test_a_fresh_ticket_carries_no_archetype(db_session: Session):
    planted = plant(db_session, external_id="init-choice-fresh", assemblies={})
    assert planted.initiative.archetype is None


def test_the_archetype_is_absent_from_both_patch_models():
    # UX-2 — re-choosing is an operation, never a `TicketPatch` field: a patch
    # field is reachable from every bulk ticket edit and every agent's
    # `loregarden_update_ticket` call, which is the opposite of "does not change
    # when pieces are added". The repository already rejected exactly this shape
    # for `is_conceptual`, in writing, at `schemas.py` and
    # `operations/conceptual.py:1-7`.
    assert "archetype" not in UpdateTicketRequest.model_fields
    assert "archetype" not in TicketUpdateArgs.model_fields
    # `TicketUpdateArgs` is `extra="ignore"`, which is WHY the MCP refusal in
    # `mcp/ticket_edit_tools.py` is load-bearing rather than belt-and-braces:
    # absence alone silently drops the key there.
    assert TicketUpdateArgs.model_config.get("extra") == "ignore"
    # `UpdateTicketRequest` forbids extras, so absence IS the refusal there.
    assert UpdateTicketRequest.model_config.get("extra") == "forbid"


#: The owner recorded for a write outside any function, and never a function's
#: own name: `<module>` is not a Python identifier.
_MODULE_OWNER = "<module>"

#: Hoisted out of the census loop below, because `isinstance(node, A | B)` builds
#: a fresh `types.UnionType` on EVERY call. Written inline this census ran 10.3s
#: over the package and 0.70s with these tuples, same answer (15x, measured
#: 2026-12-28); on CI the inline form took 5.29s against the 5.02s per-test
#: ceiling and failed the merge queue on PR #1619.
_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
_ASSIGN_NODES = (ast.Assign, ast.AugAssign, ast.AnnAssign)


def _archetype_writers_in(tree: ast.Module) -> set[str]:
    """Names of the outermost functions in ``tree`` that assign to `.archetype`.

    One descent carrying the owner down, rather than a node-to-name map built
    for every node of every function: the map was the whole cost, and only the
    handful of assignment nodes ever needed an owner. A nested function's write
    is still attributed to the OUTERMOST enclosing function, as the map's
    breadth-first `setdefault` did.
    """
    owners: set[str] = set()
    stack: list[tuple[ast.AST, str]] = [(tree, _MODULE_OWNER)]
    while stack:
        node, owner = stack.pop()
        if owner == _MODULE_OWNER and isinstance(node, _FUNCTION_NODES):
            owner = node.name
        if isinstance(node, _ASSIGN_NODES):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Attribute) and t.attr == "archetype" for t in targets):
                owners.add(owner)
        stack.extend((child, owner) for child in ast.iter_child_nodes(node))
    return owners


def test_only_archetype_choice_writes_the_column(package_trees):
    # The pattern is `test_block_settlement.BLOCK_WRITERS`: enumerate the
    # capability over the source rather than exercise one path, because the next
    # writer is the one nobody thinks about. The trees come from the session's
    # shared parse (`tests/source_ast.py`), so the per-test ceiling times the
    # census rather than a parse of the whole package.
    found: set[str] = set()
    for path, tree in sorted(package_trees.items()):
        rel = path.relative_to(SOURCE_ROOT).as_posix()
        found |= {f"{rel}::{owner}" for owner in _archetype_writers_in(tree)}
    # The set is `archetype_shapes.ARCHETYPE_WRITERS`, shared with AC-3c's guard
    # loop, so a third writer cannot be added to one list and forgotten in the
    # other.
    assert found == set(ARCHETYPE_WRITERS), sorted(found)


def test_no_other_module_names_the_column_in_an_update_payload():
    # BREAK: the census above reads attribute ASSIGNMENT, so a write through
    # `sqlmodel_update({"archetype": ...})` or a dict payload slips past it —
    # which is how `is_conceptual` would have reached a patch whitelist. So the
    # string is searched for in every module that is not one of the two the
    # criterion allows, outside the enum and table definitions that declare it.
    allowed = {
        "services/archetype_choice.py",
        "services/construction_archetype.py",
        "services/operations/archetype.py",
        "models/domain/tables.py",
        "models/domain/enums.py",
        "models/domain/schemas.py",
        "mcp/ticket_edit_tools.py",
        "mcp/tools.py",
        "mcp/tool_ids.py",
    }
    offenders = []
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        rel = path.relative_to(SOURCE_ROOT).as_posix()
        if rel in allowed or rel.startswith("db/versions/"):
            continue
        if '"archetype"' in path.read_text() or "'archetype'" in path.read_text():
            offenders.append(rel)
    assert offenders == [], offenders


def test_one_new_migration_adds_the_column_after_the_tail():
    adding = [
        entry
        for entry in REGISTRY.registered()
        if "archetype" in (entry.migrate.__module__ or "")
        or "archetype" in (entry.migrate.__doc__ or "")
    ]
    assert len(adding) == 1, [entry.id for entry in adding]
    # Chained after the list's tail AT WRITE TIME. A fork is allowed here (the
    # registry's own docstring says so, and `test_migration_forks_commute`
    # proves the siblings commute), so this asserts the tail it was written
    # against and not that it is the newest id in the tree.
    assert adding[0].after == TAIL_AT_WRITE_TIME
    # Append-only: the id is permanent once merged, and it is a new module under
    # `db/versions/` rather than an edit to an applied one.
    source = Path(
        SOURCE_ROOT / "db" / "versions" / f"{adding[0].migrate.__module__.rsplit('.', 1)[-1]}.py"
    )
    assert source.exists(), source


def test_no_read_strict_operation_reaches_choose_archetype():
    # The trap, as a row rather than a docstring. `choose_archetype` writes on a
    # read path, so a read-strict operation calling it raises
    # `ReadOperationWrote` at runtime — which means the failure surfaces to
    # whoever calls that operation rather than to whoever wired it in.
    reads = {
        operation_id
        for operation_id, operation in OPERATIONS.items()
        if operation.effect is Effect.READ
    }
    assert reads, "no read operations registered; this row would be vacuous"
    handlers = {OPERATIONS[operation_id].handler.__module__ for operation_id in reads}
    for module in handlers:
        path = SOURCE_ROOT / (module.removeprefix("loregarden.").replace(".", "/") + ".py")
        if not path.exists():
            continue
        assert "archetype_choice" not in path.read_text(), module


def test_the_module_docstring_says_it_must_not_be_called_from_a_read():
    # The written half of the trap, which `lg-construction-view-2896` is the
    # stage that would otherwise wire it into a read.
    doc = CHOICE_MODULE.read_text()
    assert "read" in doc.lower()
    tree = ast.parse(doc)
    module_doc = ast.get_docstring(tree) or ""
    assert "read" in module_doc.lower()
    assert "2896" in module_doc


# --------------------------------------------------------------------------- #
# UX-4 — the write waits for the first piece
# --------------------------------------------------------------------------- #


def test_choose_archetype_answers_tower_and_writes_nothing_at_zero_pieces(
    db_session: Session,
):
    # `init-pre-tinkercg-3`'s case: 0 subtree pieces against 97
    # `initiative_members` rows (measured read-only 2026-12-10). The membership
    # rows are planted, so this also shows the choice is not quietly rescued by
    # reading them.
    planted = plant(
        db_session,
        external_id="init-choice-empty",
        assemblies={},
        outside=("m1", "m2"),
        members=("m1", "m2"),
    )
    decided = choose_archetype(db_session, planted.initiative)
    assert decided.archetype is StructureArchetype.TOWER
    assert decided.stored is False
    assert decided.signals.pieces == 0
    db_session.refresh(planted.initiative)
    assert planted.initiative.archetype is None


def test_choose_archetype_writes_at_the_first_piece(db_session: Session):
    planted = plant(db_session, external_id="init-choice-first", assemblies={"A": ["a1"]})
    decided = choose_archetype(db_session, planted.initiative)
    assert decided.stored is True
    assert decided.signals.pieces == 2
    db_session.refresh(planted.initiative)
    assert planted.initiative.archetype is decided.archetype


def test_choose_archetype_stores_nothing_twice_and_reports_the_stored_value(
    db_session: Session,
):
    planted = plant(db_session, external_id="init-choice-idempotent", assemblies={"A": ["a1"]})
    first = choose_archetype(db_session, planted.initiative)
    revision = planted.initiative.revision
    second = choose_archetype(db_session, planted.initiative)
    assert second.archetype is first.archetype
    assert second.stored is True
    # BREAK: a lazy fill that bumped the revision on every read would make a
    # read path look like an edit on the ticket page and in the history.
    db_session.refresh(planted.initiative)
    assert planted.initiative.revision == revision


# --------------------------------------------------------------------------- #
# AC-3b — the freeze, shown rather than assumed
# --------------------------------------------------------------------------- #


def test_the_stored_archetype_survives_pieces_that_would_reclassify_it(
    db_session: Session,
):
    # A single assembly: rule 1 answers TOWER, and the write lands because there
    # is a piece.
    planted = plant(
        db_session,
        external_id="init-choice-frozen",
        assemblies={"A": ["a1", "a2"]},
    )
    first = choose_archetype(db_session, planted.initiative)
    assert first.archetype is StructureArchetype.TOWER
    assert first.stored is True

    # Now grow it into a Bridge: two more assemblies and a leaf converging on
    # prerequisites from two sibling assemblies, so the classifier run over the
    # NEW shape answers differently.
    extend(
        db_session,
        planted,
        assemblies={"B": ["b1"], "C": ["c1"]},
        edges=(("c1", "b1"), ("c1", "a1")),
    )

    reshaped = extract_dependency_shape(db_session, planted.initiative)
    reclassified = classify_archetype(reshaped)
    # BOTH halves, which is what makes this a freeze test rather than a
    # tautology: the classifier really does answer differently now...
    assert reclassified.archetype is not first.archetype
    # ...and `choose_archetype` still returns what was stored.
    decided = choose_archetype(db_session, planted.initiative)
    assert decided.archetype is first.archetype
    assert decided.stored is True
    db_session.refresh(planted.initiative)
    assert planted.initiative.archetype is first.archetype


# --------------------------------------------------------------------------- #
# UX-5 — one read of the parent subtree, spelled as `depth + 2` statements
# --------------------------------------------------------------------------- #


def _wide_subtree(session: Session) -> Ticket:
    """14 assemblies, 292 pieces, depth 2: the live maximum's shape."""
    leaves = [6, 6, 6, 7, 7, 9, 10, 12, 17, 19, 23, 27, 64, 65]
    assemblies = {f"A{i}": [f"a{i}-{j}" for j in range(count)] for i, count in enumerate(leaves)}
    planted = plant(session, external_id="init-ux5-wide", assemblies=assemblies)
    assert sum(leaves) + len(leaves) == 292
    return planted.initiative


def _narrow_subtree(session: Session) -> Ticket:
    """1 assembly, 10 pieces, depth 2: `init-conversation-workbench-5`'s shape."""
    planted = plant(
        session,
        external_id="init-ux5-narrow",
        assemblies={"A": [f"a{j}" for j in range(9)]},
    )
    return planted.initiative


def test_the_extractor_costs_the_same_statements_at_both_volumes(db_session: Session):
    wide = _wide_subtree(db_session)
    narrow = _narrow_subtree(db_session)
    # Both roots loaded BEFORE the measurement. Planting `narrow` commits, which
    # expires `wide` in the identity map, so the first attribute access inside
    # the counted block would reload it and add one SELECT to the wide run only
    # — an artifact of this fixture's order and not of the extractor, which is
    # what this row is about.
    db_session.refresh(wide)
    db_session.refresh(narrow)
    with StatementCounter(db_session) as counted_wide:
        extract_dependency_shape(db_session, wide)
    with StatementCounter(db_session) as counted_narrow:
        extract_dependency_shape(db_session, narrow)
    # EQUAL, for a 292-piece / 14-assembly subtree and a 10-piece / 1-assembly
    # one OF THE SAME DEPTH. That equality is what makes "no per-piece query and
    # no per-assembly query" a fact rather than a reading of the code: 292
    # against 10 pieces and 14 against 1 assembly would both show.
    assert len(counted_wide.selects) == len(counted_narrow.selects), (
        counted_wide.selects,
        counted_narrow.selects,
    )
    # And the spelling: `depth + 2` at depth 2 is 4 — one statement per frontier
    # level of the subtree walk selecting `(id, parent_ticket_id)` (the shape at
    # `services/ticket_dependencies.py:147-157`, reused), which yields
    # membership and tree shape in one pass, plus exactly one for the internal
    # `ticket_dependencies` rows. A single-statement recursive CTE would also
    # satisfy UX-5 and is not required, which is why this is an upper bound as
    # well as an equality.
    assert len(counted_wide.selects) <= 4


def test_set_archetype_reaches_the_subtree_through_the_same_extractor(
    db_session: Session,
):
    wide = _wide_subtree(db_session)
    choose_archetype(db_session, wide)
    db_session.refresh(wide)
    with StatementCounter(db_session) as counted:
        set_archetype(
            db_session,
            wide,
            # NOT the archetype `choose_archetype` just stored: a 14-assembly
            # subtree with no edges is a Village (rule 4), and re-choosing the
            # stored value is refusal (a). This row is about the statement count,
            # so it names the other answer and leaves the refusals to UX-3's.
            archetype=StructureArchetype.TOWER.value,
            actor="operator",
        )
    # The precondition check ("nothing to shape") is one subtree read, not a
    # per-assembly sweep. The write itself adds statements, so this is bounded
    # by the SELECTs rather than by every statement.
    assert len(counted.selects) <= 8, counted.selects
    # And it is the same extractor, which is what the criterion asks: a second
    # way to count a subtree is a second answer to disagree with the fixture.
    source = CHOICE_MODULE.read_text()
    assert "extract_dependency_shape" in source
