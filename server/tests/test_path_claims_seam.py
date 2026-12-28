"""The shape of the path-claims seam itself: R2.6, R4.4 and R5.4 of spec `d06b6aa6`.

These are source-shape tests, and they exist for one failure mode the
behavioural tests cannot see: the typed result lands, every test about the type
passes, and a consumer keeps its `if not overlaps:` or its `return []`. The
destructive path is then open with a green suite over it.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest
from loregarden.agents import plan_context, sibling_claims_context
from loregarden.agents.executors import pre_dispatch_checks
from loregarden.services import (
    overlap_order_invariant,
    path_claims,
    sibling_claims_view,
    sibling_overlap_order,
    sibling_overlap_park,
)
from loregarden.services.operations import path_claim_operations

#: The readers whose result is a verdict beside its rows, never a sequence.
#: The ordering functions are in here because `pre_dispatch_checks` never calls
#: `sibling_overlaps` — it reads `OverlapOrdering`, which is why that type has
#: to carry the outcome at all (spec §0's correction to the plan).
READERS = frozenset(
    {
        "sibling_overlaps",
        "ticket_claims",
        "unordered_overlaps",
        "order_after_overlapping_siblings",
        "order_on_claim",
        "_order_overlaps",
    }
)

#: Every module on the seam, and the most `silent-ok:` / `py-silent: allow`
#: waivers it may carry after this change. Read at 16335a08b: two of the four
#: existing waivers are deleted (R5.4, R8.4) and `order_on_claim`'s is kept
#: because it runs after a committed claim and must not undo it (R12).
WAIVER_CEILING = {
    path_claims: 1,
    sibling_overlap_order: 1,
    sibling_claims_context: 0,
    pre_dispatch_checks: 0,
    sibling_claims_view: 0,
    sibling_overlap_park: 0,
    path_claim_operations: 0,
    plan_context: 0,
    overlap_order_invariant: 0,
}

#: The consumers that held four different policies on one `[]`, plus the fifth
#: neither the plan nor the spec names: `overlap_order_invariant`, which reads
#: the same `sibling_overlaps` and then DELETES a dependency edge. That is the
#: prune AC4 covers, on this seam, found by migrating the type.
CONSUMERS = (
    pre_dispatch_checks,
    sibling_claims_context,
    sibling_claims_view,
    path_claim_operations,
    sibling_overlap_order,
    overlap_order_invariant,
)


def _tree(module) -> ast.Module:
    return ast.parse(inspect.getsource(module))


def _with_parents(tree: ast.Module) -> ast.Module:
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            child.parent = node  # type: ignore[attr-defined]
    return tree


def _reader_calls(tree: ast.Module) -> list[ast.Call]:
    """Every call to one of the three readers, however its result is used."""
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        if name in READERS:
            calls.append(node)
    return calls


def _reader_results(tree: ast.Module) -> tuple[list[ast.AST], set[str]]:
    """The reader results used as a value, and the names they were bound to.

    A result reached through an attribute (``read.overlaps``, ``read.outcome``)
    is not a use of the result itself, so it is not reported.
    """
    direct: list[ast.AST] = []
    bound: set[str] = set()
    for call in _reader_calls(tree):
        parent = getattr(call, "parent", None)
        if isinstance(parent, ast.Attribute):
            continue
        if isinstance(parent, ast.Assign):
            bound |= {t.id for t in parent.targets if isinstance(t, ast.Name)}
            continue
        if isinstance(parent, (ast.AnnAssign, ast.NamedExpr)):
            target = parent.target
            if isinstance(target, ast.Name):
                bound.add(target.id)
            continue
        direct.append(call)
    return direct, bound


def _sequence_uses(tree: ast.Module, bound: set[str], direct: list[ast.AST]) -> list[str]:
    """Places a reader result is truth-tested, iterated, counted or compared."""
    found: list[str] = []
    candidates = [
        node
        for node in ast.walk(tree)
        if (isinstance(node, ast.Name) and node.id in bound) or node in direct
    ]
    for node in candidates:
        label = getattr(node, "id", "the reader result")
        parent = getattr(node, "parent", None)
        if isinstance(parent, ast.UnaryOp) and isinstance(parent.op, ast.Not):
            found.append(f"not {label} (line {node.lineno})")
        elif isinstance(parent, (ast.If, ast.IfExp, ast.While)) and parent.test is node:
            found.append(f"if {label} (line {node.lineno})")
        elif isinstance(parent, (ast.For, ast.comprehension)) and parent.iter is node:
            found.append(f"for … in {label} (line {node.lineno})")
        elif isinstance(parent, ast.Compare):
            found.append(f"{label} compared (line {node.lineno})")
        elif isinstance(parent, ast.BoolOp):
            found.append(f"{label} truth-tested (line {node.lineno})")
        elif isinstance(parent, ast.Call) and parent.func is not node:
            callee = getattr(parent.func, "id", "") or getattr(parent.func, "attr", "")
            if callee in {"len", "bool", "list", "tuple", "any", "all", "sorted"}:
                found.append(f"{callee}({label}) (line {node.lineno})")
    return found


@pytest.mark.parametrize("module", CONSUMERS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_no_consumer_treats_a_claims_read_as_a_sequence(module):
    """R4.4. Four consumers held four policies on one `[]` — dispatch the run,
    say nothing to the agent, raise a 500, answer an MCP envelope. A result
    that can still be truth-tested keeps all four of them reachable."""
    tree = _with_parents(_tree(module))
    direct, bound = _reader_results(tree)

    assert _reader_calls(tree), f"{module.__name__} calls no reader; has the seam moved?"
    assert _sequence_uses(tree, bound, direct) == []


@pytest.mark.parametrize("module", CONSUMERS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_every_consumer_branches_on_the_outcome_it_was_handed(module):
    """R4.4. Carrying the outcome and then not reading it is the same defect
    with a wider type."""
    source = inspect.getsource(module)

    assert ".outcome" in source


@pytest.mark.parametrize("module", CONSUMERS, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_no_consumer_derives_a_drop_count_by_arithmetic(module):
    """R2.6. The counts travel ON the result, recorded at the branch that
    dropped the claim. A consumer that subtracts what it got from what it asked
    for gets a number that is right only while nothing else can go wrong."""
    tree = _tree(module)

    subtracted_lengths = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Sub)
        and all(
            isinstance(side, ast.Call) and getattr(side.func, "id", "") == "len"
            for side in (node.left, node.right)
        )
    ]

    assert subtracted_lengths == []


def test_the_drops_are_read_where_they_are_disclosed():
    """R2.6. The three surfaces that disclose a drop read `.drops`; they do not
    reconstruct it. (`pre_dispatch_checks` discloses through the park's impact,
    which is built from the ordering's own drops.)"""
    for module in (sibling_claims_context, sibling_claims_view, path_claim_operations):
        assert ".drops" in inspect.getsource(module), module.__name__


@pytest.mark.parametrize(
    ("module", "ceiling"),
    list(WAIVER_CEILING.items()),
    ids=lambda v: v.__name__.rsplit(".", 1)[-1] if hasattr(v, "__name__") else str(v),
)
def test_no_seam_module_gains_a_silent_failure_waiver(module, ceiling):
    """R5.4. "No new `silent-ok:` marker appears in the diff", per module rather
    than as one total — a change that deletes one waiver and adds two elsewhere
    passes a total and fails this.

    Each remaining waiver is a claim a reviewer verifies, not a comment to read
    past: `order_on_claim`'s is the one this change keeps, and its reason is
    re-written to cite the park R5 adds, which is the first time that reason
    is true."""
    source = inspect.getsource(module)

    waivers = source.count("silent-ok:") + source.count("py-silent: allow")

    assert waivers <= ceiling


def test_serenas_drop_reasons_are_not_shipped():
    """AC2. OUTSIDE_REPOSITORY / ABSENT_FROM_DISK / IGNORED_PATH have no
    producer in this tree, so shipping them would be a vocabulary nothing can
    emit — and a cause that can never fire reads, to the next author, as a
    cause that never fires."""
    enums = Path(inspect.getfile(path_claims)).parent.parent / "models" / "domain"
    source = (enums / "path_claim_enums.py").read_text(encoding="utf-8")

    for serena_reason in ("OUTSIDE_REPOSITORY", "ABSENT_FROM_DISK", "IGNORED_PATH"):
        assert serena_reason not in source
