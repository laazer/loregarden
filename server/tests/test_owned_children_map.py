"""`owned_children_map`: the argument's own helper, and the prose at every site.

lg-work-model-3156. `runnable_start_hold(..., owned_children=)` takes whether the
ticket OWNS CHILDREN; `leaf_map()` returns `is_leaf`, its negation. Four doc
sites in `server/loregarden` teach the argument and every one equates it with
leaf-ness, so a reader who obeys the prose inverts the hold — visual_qa's
measurement pass did exactly that and reported 86 holds, every one a NON-leaf,
including a milestone with 46 children.

The census the doc test below is graded against was taken from the field, not
from the ticket's first draft (which counted two):

    grep -rn "owned_children" server --include="*.py"

  1. services/runnable_readiness.py:19-21   module docstring
  2. services/runnable_readiness.py:137-140 `runnable_start_hold` parameter doc
  3. services/tickets/ticket_detail_view.py:139-142 `ticket_summary` docstring
  4. services/tickets/ticket_summaries.py:150-152  `_summaries` inline comment

AC1's test ENUMERATES those sites from the source rather than listing them, so a
fifth site nobody named fails it too; `test_the_scan_reaches_the_census_sites`
is the anti-vacuity guard, because a scan that finds nothing reads exactly like
a tree with nothing wrong in it.

These tests live here and not in `test_runnable_start_hold.py` on purpose:
`owned_children_map` does not exist yet, and importing a missing symbol into
that module would turn its 40 passing tests — including the `leaf_map` polarity
pin AC4 requires to keep passing UNMODIFIED — into one collection error.

Break pass (step 2) notes are on the tests that carry them: each names the
smallest wrong implementation that would still pass the test above it.
"""

from __future__ import annotations

import ast
import io
import tokenize
from collections.abc import Iterator

_DOCSTRING_NODES = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)

import pytest
from loregarden.models.domain import StartHoldCode, Ticket, TicketState
from loregarden.services.initiative_done_ledger import done_ledger
from loregarden.services.initiative_graph import build_plan
from loregarden.services.initiative_service import load_plan_root
from loregarden.services.runnable_readiness import leaf_map, owned_children_map
from loregarden.services.tickets.ticket_summaries import SummaryFilters, ticket_summaries
from sqlmodel import Session
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.test_initiative_graph import (  # noqa: F401 - fixtures are used by name
    NOW,
    _agent_time,
    _initiative,
    _item,
    _milestone,
    workspaces_fixture,
)
from tests.test_runnable_start_hold import (  # noqa: F401 - fixtures are used by name
    CRITERIA,
    _brick,
    _finding_child,
    _seeded,
)

# ---- AC1: the doc class ----------------------------------------------------

#: The package the argument is taught in. AC1 is scoped to server/loregarden.
PACKAGE = OWN_CHECKOUT_ROOT / "server" / "loregarden"

#: The four sites of the census above, as the scan must name them.
CENSUS = (
    "services/runnable_readiness.py",
    "services/tickets/ticket_detail_view.py",
    "services/tickets/ticket_summaries.py",
)

#: Phrases that name leaf-ness as where the argument's value comes from.
LEAF_SOURCE = ("leaf_map", "leaf predicate", "leaf-ness", "leafness")

#: The inverse spelling: calling a `leaf_map` result the owned-children value.
OWNED_PREDICATE = ("owned-children predicate", "owned children predicate")

#: Either correction AC1 accepts: name the helper, or say it is the negation.
CORRECTED = ("negation", "owned_children_map")


def _paragraphs(text: str) -> list[str]:
    """Blank-line-separated blocks, so one corrected paragraph cannot cover another."""
    blocks, current = [], []
    for line in text.splitlines():
        if line.strip():
            current.append(line)
        elif current:
            blocks.append("\n".join(current))
            current = []
    if current:
        blocks.append("\n".join(current))
    return blocks


def _comment_runs(source: str) -> Iterator[tuple[int, str]]:
    """Each run of consecutive comment lines, tokenized so a `#` in a string is not one."""
    run: list[str] = []
    start = previous = 0
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type != tokenize.COMMENT:
            continue
        if run and token.start[0] == previous + 1:
            run.append(token.string)
        else:
            if run:
                yield start, "\n".join(run)
            run, start = [token.string], token.start[0]
        previous = token.start[0]
    if run:
        yield start, "\n".join(run)


def _doc_blocks(source: str) -> Iterator[tuple[int, str]]:
    """Every docstring paragraph and comment run in one module's source."""
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, _DOCSTRING_NODES):
            continue
        doc = ast.get_docstring(node)
        if doc:
            for paragraph in _paragraphs(doc):
                yield getattr(node, "lineno", 1), paragraph
    yield from _comment_runs(source)


@pytest.fixture(scope="module")
def teaching_blocks() -> list[tuple[str, int, str]]:
    """Every doc block in server/loregarden that mentions the argument, read once.

    The text of each file is read first and the files that cannot match are
    skipped before anything is parsed: 17 of ~400 modules hold the token.
    """
    found: list[tuple[str, int, str]] = []
    for path in sorted(PACKAGE.rglob("*.py")):
        source = path.read_text()
        if "owned_children" not in source:
            continue
        relative = path.relative_to(PACKAGE).as_posix()
        for line, block in _doc_blocks(source):
            lowered = block.lower()
            if "owned_children" in lowered or any(p in lowered for p in OWNED_PREDICATE):
                found.append((relative, line, block))
    return found


def test_the_scan_reaches_the_census_sites(teaching_blocks: list[tuple[str, int, str]]):
    """Anti-vacuity: zero flagged blocks must not be reachable by finding nothing.

    A scan whose extraction breaks (a tokenize error swallowed, a glob that
    matches no file, an ast walk that misses module docstrings) reports a clean
    tree, which reads exactly like a fixed one — the failure mode AC1's own
    inherited learning names. So the census paths are asserted to be REACHED
    before anything is asserted about what they say.
    """
    reached = {path for path, _, _ in teaching_blocks}

    assert set(CENSUS) <= reached, f"the scan never reached {set(CENSUS) - reached}"
    assert len(teaching_blocks) >= len(CENSUS)


def test_no_doc_block_calls_leaf_ness_the_owned_children_value(
    teaching_blocks: list[tuple[str, int, str]],
):
    """AC1: every site teaching `owned_children=` names the helper or the negation.

    Two spellings of the one defect, because the four census sites use both:
    naming `leaf_map` (or "the leaf predicate") as where the value comes from,
    and calling a `leaf_map` result "the owned-children predicate". Either is
    corrected by naming `owned_children_map` or by saying the value is the
    negation of `leaf_map`'s `is_leaf`.

    Enumerated from the source, so a fifth site nobody named fails here too.
    """
    offenders = []
    for path, line, block in teaching_blocks:
        lowered = block.lower()
        names_leaf_as_source = "owned_children" in lowered and any(
            phrase in lowered for phrase in LEAF_SOURCE
        )
        calls_a_leaf_the_owner = any(phrase in lowered for phrase in OWNED_PREDICATE)
        if (names_leaf_as_source or calls_a_leaf_the_owner) and not any(
            phrase in lowered for phrase in CORRECTED
        ):
            offenders.append(f"{path}:{line} — {' '.join(block.split())[:120]}")

    assert not offenders, "these blocks still equate leaf-ness with owned_children:\n" + "\n".join(
        offenders
    )


# ---- AC2: the helper is leaf_map's exact negation ---------------------------


def _parented(session: Session, parent: Ticket, child: Ticket) -> None:
    child.parent_ticket_id = parent.id
    session.add(child)
    session.commit()
    session.refresh(parent)
    session.refresh(child)


def test_owned_children_map_is_the_exact_negation_of_leaf_map(db_session: Session):
    """AC2: same key set, every value the negation, over the three shapes.

    The held-out finding is the shape that pulls the two candidate sources
    apart: it is a leaf under `discovered_work.owned_children` and a parent
    under `hierarchy_service.child_counts`, so a helper built from a second
    select instead of over `leaf_map`'s own result answers it differently.
    """
    childless = _brick(db_session, "ocm-childless", criteria=CRITERIA)
    parent = _brick(db_session, "ocm-parent", criteria=CRITERIA)
    _parented(db_session, parent, _brick(db_session, "ocm-child", criteria=CRITERIA))
    finding_parent = _brick(db_session, "ocm-finding-parent", criteria=CRITERIA)
    _finding_child(db_session, finding_parent, "ocm-finding-child")
    ids = [childless.id, parent.id, finding_parent.id]

    owners = owned_children_map(db_session, ids)
    leaves = leaf_map(db_session, ids)

    assert owners.keys() == leaves.keys()
    assert all(owners[i] is not leaves[i] for i in ids)
    assert owners == {childless.id: False, parent.id: True, finding_parent.id: False}


def test_owned_children_map_answers_every_requested_id(db_session: Session):
    """AC2 key-set clause: a caller's `.get(id, …)` default must be unreachable.

    Kills the implementation that builds the dict from the rows the query
    returned rather than from the ids it was asked about — under which an id
    with no row is absent, and `owners.get(id, True)` at a call site then
    suppresses a hold that is due. The polarity of that default is exactly the
    silent behaviour change the migration can ship.
    """
    present = _brick(db_session, "ocm-present", criteria=CRITERIA)
    ids = [present.id, "ocm-no-such-ticket"]

    owners = owned_children_map(db_session, ids)

    assert set(owners) == set(ids)
    assert owners == {present.id: False, "ocm-no-such-ticket": False}


def test_owned_children_map_of_no_ids_is_an_empty_map(db_session: Session):
    """Boundary: the empty page answers, and queries nothing.

    `_summaries` is reached with an empty list whenever a filter matches no
    row, so an implementation that chunks with `in_([])` or indexes the first
    id must not raise there.
    """
    assert owned_children_map(db_session, []) == {}


# ---- AC3: no hand-written negation at either batched caller -----------------


def _held_codes(summary) -> list[StartHoldCode]:
    return list(summary.start_hold.codes) if summary.start_hold else []


def test_the_summaries_page_holds_the_criteria_less_child_and_not_its_parent(
    db_session: Session,
):
    """AC3: `tickets/ticket_summaries._summaries`, driven through its real entry.

    This is visual_qa's exact symptom: an inverted migration reports the hold on
    the PARENT (a non-leaf) and clears it on the childless row. Behavioural and
    unmocked — the read model is built from the real session — so an
    interaction assertion cannot stand in for it.
    """
    parent = _brick(db_session, "ocm-page-parent", criteria=CRITERIA)
    child = _brick(db_session, "ocm-page-child", criteria=[])
    _parented(db_session, parent, child)

    rows = {
        row.id: row
        for row in ticket_summaries(db_session, SummaryFilters(workspace="loregarden"))
        if row.id in {parent.id, child.id}
    }

    assert _held_codes(rows[child.id]) == [StartHoldCode.NO_CRITERIA]
    assert rows[parent.id].start_hold is None


def test_the_plan_graph_holds_the_criteria_less_leaf_and_not_its_parent(
    db_session: Session, workspaces
):
    """AC3: `initiative_graph._apply_start_holds`, driven through `build_plan`.

    The parent owning a held child is the 46-children row in the report: an
    inverted migration holds it and lets the leaf through, which the two
    assertions below catch in opposite directions. The parent is a work item
    and not the milestone because `_nodes` plans a container as its contents,
    so a milestone with anything under it is no node of this graph.
    """
    here, _ = workspaces
    initiative = _initiative(db_session)
    milestone = _milestone(db_session, here, "ocm-graph-milestone", initiative)
    parent = _item(db_session, here, milestone, "ocm-graph-parent")
    child = _item(db_session, here, parent, "ocm-graph-child", acceptance_criteria=[])

    graph = build_plan(db_session, load_plan_root(db_session, initiative.id), now=NOW).graph

    assert graph.nodes[child.id].start_hold is not None
    assert graph.nodes[child.id].start_hold.codes == [StartHoldCode.NO_CRITERIA]
    assert graph.nodes[parent.id].start_hold is None


@pytest.mark.parametrize(
    "path",
    [
        "services/initiative_graph.py",
        "services/tickets/ticket_summaries.py",
    ],
)
def test_neither_batched_caller_hand_writes_the_negation(path: str):
    """AC3's other half: the helper is USED, not merely added beside the old line.

    Kills the migration that ships `owned_children_map` and leaves
    `owned_children=not leaves.get(id, True)` where it was — which passes every
    behavioural test above, since the hand-written negation is correct today.
    The defect this ticket is about is the next caller writing it from scratch.
    """
    source = (PACKAGE / path).read_text()

    assert "owned_children_map" in source
    assert "not leaves.get(" not in source


# ---- AC4: leaf_map's polarity is unchanged ----------------------------------


def test_leaf_map_still_answers_is_leaf_and_the_helper_answers_its_negation(
    db_session: Session,
):
    """AC4: `leaf_map` keeps returning is_leaf — True for a childless ticket.

    Pinned here as well as at `test_runnable_start_hold.py:336` because the
    tempting fix is to flip `leaf_map` and delete the helper, which type-checks
    and silently inverts both of its leaf-consuming callers.
    """
    childless = _brick(db_session, "ocm-polarity", criteria=CRITERIA)

    assert leaf_map(db_session, [childless.id]) == {childless.id: True}
    assert owned_children_map(db_session, [childless.id]) == {childless.id: False}


def test_the_done_ledger_still_counts_the_leaf_and_not_its_parent(db_session: Session, workspaces):
    """AC4: `build_done_ledger` keeps consuming `leaf_map` as leaves, call site unchanged.

    The ledger buckets only leaves. Flip `leaf_map`'s polarity and it counts
    the parent instead of the leaf under it — the same total, a different row,
    which is why the count alone would not catch it and the row itself is
    asserted.
    """
    here, _ = workspaces
    initiative = _initiative(db_session)
    milestone = _milestone(db_session, here, "ocm-ledger-milestone", initiative)
    parent = _item(db_session, here, milestone, "ocm-ledger-parent", state=TicketState.DONE)
    item = _item(db_session, here, parent, "ocm-ledger-item", state=TicketState.DONE)

    ledger = done_ledger(
        db_session, build_plan(db_session, load_plan_root(db_session, initiative.id), now=NOW)
    )

    assert ledger.total == 1
    assert [i.id for i in ledger.done_not_landed] == [item.id]
