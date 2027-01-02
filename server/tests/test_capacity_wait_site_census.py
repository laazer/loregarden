"""Every blocking capacity wait is inside the lane yield — AC2 of lg-carry-product-3560.

The defect lives at EVERY call site of the waiting primitive, not at the one that
was sighted: the sighting named one site, the plan named two, and the spec's
census (artifact 134935ff-b5b0-4a37-b8a3-9ead3fcfa256) measured five. The worst
of them by measured time was in neither — 595 `gates …` host leases waited >=60s
in the 30 days to 2027-01-01, mean 894s, max 5,416s, every one of them holding
an execution lane while the run did nothing.

So coverage is held by an ENUMERATION rather than by a fix per site. This census
walks the package for every call of the three blocking primitives
(`capacity_line.wait_while_line_moves`, `capacity_line.retry_while_pool_moves`,
`run_wait_log.wait_in_line`) and refuses any that is not classified below. A
sixth waiter added later in a lane-holding module and not wrapped reddens this
test until somebody says which class it is in; a per-site fix would mean a sixth
site silently needs a sixth fix, which is the shape that produced the finding.

Each classification is a claim a reviewer checks by reading the named function.
The test checks that every call site carries one, that the table names nothing
the tree no longer has, and — for the sites that claim the yield — that the call
really is lexically inside a `with lane_yielded(...)` block rather than merely
asserted to be.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.source_ast import repo_relative_posix

#: The primitives that block a thread until capacity is granted or the line
#: stalls. `_wait_in_line` private helpers are not listed: they are wrappers in
#: the tree, and their own call of one of these is what this census sees.
BLOCKING_WAITERS = frozenset({"wait_while_line_moves", "retry_while_pool_moves", "wait_in_line"})

#: The call is lexically inside `with lane_yielded(...)`: the lane is given back
#: for the duration of the wait and taken back on every exit. Verified here, not
#: claimed — see `_yield_guards`.
YIELDED_HERE = "YIELDED_HERE"
#: The call delegates to a waiter that is itself `YIELDED_HERE`, so the region is
#: covered once rather than at each caller. The target must appear in this table
#: under `YIELDED_HERE` or this classification fails.
YIELDED_BY_ITS_WAITER = "YIELDED_BY_ITS_WAITER"
#: The thread that blocks here holds no execution lane, so it double-books
#: nothing. A reason is required.
HOLDS_NO_LANE = "HOLDS_NO_LANE"
#: Holds a lane and is deliberately NOT covered. A reason is required, and the
#: ticket's `out_of_scope` must carry the same one.
RULED_OUT = "RULED_OUT"
#: The definition itself, or the module that owns the primitive.
DEFINITION = "DEFINITION"

#: The waiter each `YIELDED_BY_ITS_WAITER` site delegates to, keyed the same way
#: as `CENSUS`, so the chain is checked rather than assumed.
DELEGATES_TO = {
    "loregarden/services/runs/run_capacity.py:_wait_in_line:wait_in_line": (
        "loregarden/services/runs/run_wait_log.py:wait_in_line:wait_while_line_moves"
    ),
    (
        "loregarden/services/stages/stage_docker_capacity.py:docker_capacity_for_stage:wait_in_line"
    ): ("loregarden/services/runs/run_wait_log.py:wait_in_line:wait_while_line_moves"),
}

#: Every call site of a blocking waiter in the package, keyed
#: `path:enclosing function:primitive`, with its class and — where one is
#: required — the reason.
#:
#: The primitive is part of the key because `acquire_gate_capacity` holds two of
#: them: the top-level wait this ticket covers (C4) and the child's retry it
#: rules out (C5). Keyed on the function alone they would be one entry, and the
#: arm measured at 595 lane-holding waits a month would be classified by the arm
#: beside it.
#:
#: The census ids (C1-C5) are the spec artifact's
#: (134935ff-b5b0-4a37-b8a3-9ead3fcfa256).
CENSUS: dict[str, tuple[str, str]] = {
    # C1 — the parent host lease. The sighting: orch_e1014c, 9th in line, 64
    # minutes, slot 5 of 6. 177 waits >=60s in 30 days, mean 786s, max 4,160s.
    "loregarden/services/orchestration_capacity.py:acquire_or_find_parent:wait_while_line_moves": (
        YIELDED_HERE,
        "",
    ),
    # C2 — an agent run's own top-level host claim, when it has no parent to
    # draw on. 190 waits >=60s in 30 days, mean 693s, max 4,034s.
    "loregarden/services/runs/run_capacity.py:_wait_in_line:wait_in_line": (
        YIELDED_BY_ITS_WAITER,
        "",
    ),
    # C3 — the stage's docker footprint. Pool DOCKER, not HOST: a read filtered
    # on pool == HOST misses this arm entirely.
    "loregarden/services/stages/stage_docker_capacity.py:docker_capacity_for_stage:wait_in_line": (
        YIELDED_BY_ITS_WAITER,
        "",
    ),
    # C2 and C3's shared waiter: one region, covered once.
    "loregarden/services/runs/run_wait_log.py:wait_in_line:wait_while_line_moves": (
        YIELDED_HERE,
        "",
    ),
    # C4 — the gate's top-level host claim, reached with no parent lease from
    # gate_runner, land_verification._holding and named_tests. The worst arm
    # measured, and the one both earlier stages missed.
    "loregarden/services/gates/gate_capacity.py:acquire_gate_capacity:wait_while_line_moves": (
        YIELDED_HERE,
        "",
    ),
    # C5 — the gate CHILD's retry. Holds a lane for up to the same 1,800s, and
    # is deliberately not covered: the run there already holds a GRANTED parent
    # lease, so it is a holder re-asking for an increment rather than a claim
    # queueing for capacity, and a refused child leaves no durable row to key a
    # discriminator on. Named as a follow-up candidate in the ticket's
    # out_of_scope, not fixed here.
    "loregarden/services/gates/gate_capacity.py:acquire_gate_capacity:retry_while_pool_moves": (
        RULED_OUT,
        "a granted parent lease is already held and the child takes no place in line; "
        "a refused child leaves no row, so covering it would force the in-process flag "
        "the design rejected",
    ),
    # Not in the class and not reached by this census: `capacity_run`'s
    # pre-push wrapper polls the ledger itself rather than through one of these
    # primitives, and a shell process holds no execution lane to give back.
    # 1,393 pre-push host waits of >=60s in 30 days are that, correctly
    # untouched. `HOLDS_NO_LANE` stays defined for the next such site.
}

#: Classes whose entry must carry a written reason.
NEEDS_A_REASON = frozenset({HOLDS_NO_LANE, RULED_OUT})

_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef)


def _called_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _enclosing_function(path: list[ast.AST]) -> str:
    """The innermost def around a call, or "" at module level."""
    for parent in reversed(path):
        if isinstance(parent, _SCOPES):
            return parent.name
    return ""


#: The two ways into the yield region, both defined in `capacity/lane_yield.py`.
#: `wait_without_a_lane(session, run_id, lambda: wait(...))` runs the wait inside
#: `with lane_yielded(...)` and additionally hands back a lease the wait was
#: granted when no lane can be had again — so a call passed to it is as enclosed
#: as one written under the `with`, and more completely handled. The name is not
#: taken on trust: `test_wait_without_a_lane_really_enters_the_yield_region`
#: below checks its body against the syntax, exactly as this file checks the
#: sites'.
ENTRY_POINTS = ("lane_yielded", "wait_without_a_lane")


def _yield_guards(path: list[ast.AST]) -> bool:
    """Whether this call runs inside the yield region.

    Either lexically under `with lane_yielded(...)`, or passed to
    `wait_without_a_lane(...)`, which is the same region plus the lease
    hand-back. A wait written under neither parks a lane for its whole duration,
    which is the defect.
    """
    for parent in path:
        if isinstance(parent, ast.Call) and _called_name(parent) == "wait_without_a_lane":
            return True
        if not isinstance(parent, (ast.With, ast.AsyncWith)):
            continue
        for item in parent.items:
            expr = item.context_expr
            if isinstance(expr, ast.Call) and _called_name(expr) in ENTRY_POINTS:
                return True
    return False


class _Sites(ast.NodeVisitor):
    """Every blocking-waiter call in one module, with whether the yield wraps it."""

    def __init__(self, relative: str) -> None:
        self.relative = relative
        #: `path:function:primitive` -> whether `lane_yielded` encloses the call.
        self.found: dict[str, bool] = {}
        self._path: list[ast.AST] = []

    def generic_visit(self, node: ast.AST) -> None:
        self._path.append(node)
        super().generic_visit(node)
        self._path.pop()

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802 - ast's own spelling
        primitive = _called_name(node)
        if primitive in BLOCKING_WAITERS:
            key = f"{self.relative}:{_enclosing_function(self._path)}:{primitive}"
            # Two calls of the same primitive in one function are covered only
            # if both are: `and`, so a wrapped call beside a bare one does not
            # vouch for it.
            self.found[key] = self._yielded(node) and self.found.get(key, True)
        self.generic_visit(node)

    def _yielded(self, node: ast.Call) -> bool:
        return _yield_guards([*self._path, node])


def _census(trees: dict[Path, ast.Module]) -> dict[str, bool]:
    sites: dict[str, bool] = {}
    for path, tree in trees.items():
        relative = repo_relative_posix(path).removeprefix("server/")
        visitor = _Sites(relative)
        visitor.visit(tree)
        sites.update(visitor.found)
    return sites


def test_every_blocking_capacity_wait_is_classified(package_trees) -> None:
    """A waiter added in a lane-holding module and not wrapped fails here.

    This is AC2's enumeration. It is what makes the coverage a property of the
    tree rather than of whoever last read the call graph — the spec's census
    found two sites the plan had not, measured at 595 lane-holding waits a month
    between them.
    """
    found = _census(package_trees)

    unclassified = sorted(key for key in found if key not in CENSUS)

    assert unclassified == [], (
        "these blocking capacity waits are not in the census: "
        f"{unclassified}. Run the wait through `wait_without_a_lane(...)` and classify it "
        f"{YIELDED_HERE}/{YIELDED_BY_ITS_WAITER}, or give a written reason under "
        f"{HOLDS_NO_LANE}/{RULED_OUT} in CENSUS."
    )


def test_the_census_names_nothing_the_tree_no_longer_has(package_trees) -> None:
    """A stale entry is a site that silently stopped being checked."""
    found = _census(package_trees)

    stale = sorted(key for key in CENSUS if key not in found)

    assert stale == [], f"CENSUS names call sites that no longer exist: {stale}"


def test_every_site_claiming_the_yield_is_really_inside_it(package_trees) -> None:
    """The claim is checked against the syntax, not taken.

    A classification that only recorded an intention would pass while the wait
    still parked a lane — which is the defect, exactly as the plan and the
    ui-design stage both recording the same wrong discriminator was.
    """
    found = _census(package_trees)

    unwrapped = sorted(
        key
        for key, (kind, _reason) in CENSUS.items()
        if kind == YIELDED_HERE and not found.get(key, False)
    )

    assert unwrapped == [], (
        f"classified {YIELDED_HERE} but neither `with lane_yielded(...)` nor "
        f"`wait_without_a_lane(...)` encloses the call: {unwrapped}"
    )


def test_every_delegating_site_names_a_waiter_that_yields() -> None:
    """`YIELDED_BY_ITS_WAITER` is only true if the waiter it names is covered."""
    delegating = {key for key, (kind, _) in CENSUS.items() if kind == YIELDED_BY_ITS_WAITER}

    assert delegating <= set(DELEGATES_TO), (
        f"these sites claim a waiter covers them but name none: {sorted(delegating - set(DELEGATES_TO))}"
    )
    for site in sorted(delegating):
        target = DELEGATES_TO[site]
        assert CENSUS.get(target, ("", ""))[0] == YIELDED_HERE, (
            f"{site} delegates to {target}, which is not classified {YIELDED_HERE}"
        )


def test_every_uncovered_site_gives_a_written_reason() -> None:
    """A site that holds a lane and is not covered must say why, in words.

    `RULED_OUT` with an empty reason is how C5 would have become invisible
    rather than decided.
    """
    silent = sorted(
        key
        for key, (kind, reason) in CENSUS.items()
        if kind in NEEDS_A_REASON and len(reason.strip()) < 20
    )

    assert silent == [], f"these sites are uncovered with no written reason: {silent}"


def test_the_census_covers_the_five_measured_arms() -> None:
    """The spec's class, restated as the shape of the table rather than as prose.

    Four arms are covered and one is ruled out. A future edit that quietly drops
    an arm to `HOLDS_NO_LANE` has to change this count too.
    """
    covered = {
        key for key, (kind, _) in CENSUS.items() if kind in (YIELDED_HERE, YIELDED_BY_ITS_WAITER)
    }
    ruled_out = {key for key, (kind, _) in CENSUS.items() if kind == RULED_OUT}

    # C1, C2, C3, C4, plus the one shared waiter C2 and C3 both reach.
    assert len(covered) == 5, sorted(covered)
    assert len(ruled_out) == 1, sorted(ruled_out)
    assert any("gate_capacity" in key for key in covered), (
        "C4, the worst-measured arm, must be covered: 595 waits of >=60s in 30 days"
    )
    assert any("stage_docker_capacity" in key for key in covered), (
        "C3 is pool DOCKER, not HOST — a pool == HOST filter drops it"
    )


def test_wait_without_a_lane_really_enters_the_yield_region(package_trees) -> None:
    """The second entry point is checked against its own syntax, not its name.

    `_yield_guards` accepts a wait passed to `wait_without_a_lane`. That is only
    true while that function's body is itself `with lane_yielded(...)`; rename
    the helper's internals and every site above would go on claiming a coverage
    it no longer has — the same "a classification that recorded an intention"
    failure this file exists to refuse.
    """
    tree = next(
        tree
        for path, tree in package_trees.items()
        if repo_relative_posix(path).endswith("loregarden/services/capacity/lane_yield.py")
    )
    body = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "wait_without_a_lane"
    )

    enters = [
        item.context_expr
        for node in ast.walk(body)
        if isinstance(node, (ast.With, ast.AsyncWith))
        for item in node.items
        if isinstance(item.context_expr, ast.Call)
        and _called_name(item.context_expr) == "lane_yielded"
    ]

    assert enters, "wait_without_a_lane no longer enters `with lane_yielded(...)`"
