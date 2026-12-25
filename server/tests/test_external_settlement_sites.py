"""Every path that ends an external-harness run goes through one core (3507 AC10).

AC2 extracted `external_lease.settle_external_run` so the three callers that end
a stage checked out to a harness could not drift apart. Its own docstring opens
"Three callers" — and a fourth already existed when that sentence was written:
`run_cancellation.stop_with_orchestration`, reached from
`loregarden_complete_orchestration(status=cancelled)` via
`stop_children_of_cancelled`, where an external-harness row's NULL `agent_pid`
makes `run_detached_stop` return ALREADY_GONE and the bare
`complete_run(CANCELLED)` below it runs with the default
`advance_workflow=True`. On a parallel stage that routes the whole stage off one
lane's verdict, which is the exact harm the core exists to prevent.

Two sites of this shape were found in one afternoon by two readers, so AC10 is
written as the class: a test that enumerates the settlement sites **from the
source**, with every site classified and every exemption carrying its reason.
A site added later is unclassified and fails here, rather than being discovered
by whoever next loses a lane.

What this file does NOT prove, by construction: that a routed site behaves
correctly. A source test can be satisfied by moving a call. The behavioural half
lives with the other cancel-path behaviour —
`test_external_harness_cancel_settles.py::test_a_cancelled_orchestration_settles_its_members_without_routing_the_stage`
— as does the equivalence of the three original callers.

Scope of the scan, and the reachability claim behind it: `loregarden/services/`.
An external-harness AgentRun is opened by `external_harness._checked_out_run_view`
and never handed to an executor — nothing in `external_harness.py` schedules one
— so the `complete_run` sites under `loregarden/agents/executors/` hold a run
their own executor is driving and cannot hold a harness's row.
`test_no_executor_path_can_reach_a_harness_row` asserts that claim rather than
assuming it, so the exclusion fails the day a checkout starts dispatching.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

import pytest
from tests.source_ast import PACKAGE, parse_path

#: The package as this process imports it, which is the only copy whose
#: behaviour the rest of the suite is judging. Not a path built from the
#: checkout root: `REPO_ROOT` follows `LOREGARDEN_REPO_ROOT`, which the stage
#: gate inherits pointing at the primary checkout, where this branch's
#: `external_lease.py` does not exist (see `tests/repo_paths.py`).
SERVICES = PACKAGE / "services"

#: The settlement core itself. Not a site; the thing the sites must reach.
CORE = "runs/external_lease.py::settle_external_run"

#: Sites a row carrying `external_harness` can reach. Each must reference
#: `.external_harness` and call `settle_external_run` in its own body — either
#: routing the row to the core, or narrowing so the kind cannot arrive. A site
#: moved to `EXEMPT_SITES` needs a reason there, which is the honest way to
#: change this verdict.
MUST_ROUTE_SITES = {
    "runs/run_cancellation.py::request_cancel": (
        "The Stop press. AC3's arm, counted in AC2's three."
    ),
    "runs/run_cancellation.py::stop_with_orchestration": (
        "THE KNOWN FOURTH. Reached from loregarden_complete_orchestration(status=cancelled) "
        "-> stop_children_of_cancelled. A harness row has no agent_pid, so "
        "stop_detached_process returns ALREADY_GONE, which is in STOPPED_OUTCOMES, so the "
        "bare complete_run(CANCELLED) runs with the default advance_workflow=True and a "
        "parallel member routes its whole stage."
    ),
    "runs/run_cancellation.py::settle_stopped_before_start": (
        "The candidate fifth, of identical shape: a bare complete_run(CANCELLED) on a row "
        "that may carry external_harness. Raised from RunStoppedBeforeStart during a "
        "capacity wait, which a harness checkout may never reach — this test is what "
        "decides it, rather than a guess recorded as a fact."
    ),
    "runs/run_service.py::settle_expired_agent_runs": (
        "The lapse sweep. AC2's arm, counted in AC2's three."
    ),
    "runs/run_service.py::fail_interrupted_runs": (
        "Ticket- and stage-scoped, and it fires when someone re-checks the stage out — "
        "which is precisely how a harness returns to a stage it abandoned. Named by the "
        "plan as one of the two existing paths that CAN already settle a harness row, and "
        "it does so today with a bare complete_run at the default advance_workflow=True."
    ),
    "stopped_run_invariant.py::settle_stopped_runs": (
        "The stopped_runs_do_not_stay_in_flight repair selects any in-flight row carrying a "
        "cancel flag older than STOP_HONOURED_WITHIN. stop_with_orchestration sets that flag "
        "on a harness row before it settles it, so the repair's bare "
        "complete_run(CANCELLED) — default advance_workflow=True — is reachable for the kind "
        "whenever that settlement does not happen."
    ),
}

#: Sites a harness row cannot reach, or that are run-level by a stated decision.
#: The reason is the claim a reviewer checks; "it looked unrelated" is not one.
EXEMPT_SITES = {
    "parallel_stage.py::_fail_stamped_members": (
        "Run-level by decision, not by oversight: already advance_workflow=False, because "
        "settle_failed_handoff_run would put the stage back to PENDING — the opposite of the "
        "BLOCKED state a failure reports through. Pinned by its own test below so the "
        "exemption cannot quietly become a stage-routing call."
    ),
    "handoff_settle.py::settle_failed_handoff_run": (
        "The terminal-handoff run kind, reached only for a run whose command carries "
        "TERMINAL_HANDOFF_COMMAND_PREFIX. A harness run's command is '[external-harness] "
        "<harness>'. Correct as written for its own kind (out of scope), and "
        "advance_workflow=False."
    ),
    "runs/run_service.py::settle_dead_handoff_run": (
        "Same terminal-handoff kind, judged by handoff_accepted_at/handoff_pid, which a "
        "harness run records neither of. Widening it would merge two liveness policies that "
        "deliberately fail in different directions (out of scope)."
    ),
    "runs/run_service.py::settle_orphaned_agent_runs": (
        "A different question — the parent orchestration is already terminal — and that "
        "answer is right (out of scope). advance_workflow=False, so it routes no stage; only "
        "its docstring's claim about the exemption is corrected by this ticket."
    ),
    "runs/run_service.py::execute_agent_run_background": (
        "The background-thread boundary for a run this control plane dispatched. A harness "
        "row is never scheduled onto a thread here, which is the claim "
        "test_no_executor_path_can_reach_a_harness_row checks at the source."
    ),
    "orchestration_children.py::fail_in_flight_children": (
        "Reaps leftover children of a terminal orchestration at advance_workflow=False, and "
        "spares a verified-live or unknown pid by design (757). Same question as "
        "settle_orphaned_agent_runs, at the other end of the edge."
    ),
    "stages/stage_fanout_service.py::_fail_attempt_run": (
        "A fan-out attempt's own run, created and dispatched by stage_fanout_service; a "
        "harness checkout opens no attempt. advance_workflow=False."
    ),
    "stages/stage_fanout_service.py::_abort_launch": (
        "Undoes a half-built fan-out whose runs were started and never dispatched. Same "
        "kind as above, advance_workflow=False."
    ),
    "runs/run_resupervise.py::_complete": (
        "Re-supervision of a run whose process this control plane started and can find "
        "again; it already carries the parallel rule itself (advance_workflow=not parallel). "
        "A harness run has no process to re-supervise."
    ),
    "runs/provider_dispatch_hold.py::held_for_unavailable_provider": (
        "Pre-dispatch, for a run about to spawn on a provider marked unavailable. A harness "
        "run spawns nothing here. advance_workflow=False."
    ),
}


@dataclass(frozen=True)
class Site:
    """One `complete_run` call, and what its enclosing function does around it."""

    key: str
    lineno: int
    advance_workflow: str
    names_external_harness: bool
    calls_the_core: bool


def _enclosing(functions: list[ast.AST], call: ast.Call) -> str:
    """The innermost function the call sits in, by its own line span."""
    holding = [
        fn
        for fn in functions
        if fn.lineno <= call.lineno <= (getattr(fn, "end_lineno", None) or fn.lineno)  # type: ignore[attr-defined]
    ]
    holding.sort(key=lambda fn: fn.lineno)  # type: ignore[attr-defined]
    return holding[-1].name if holding else "<module>"  # type: ignore[attr-defined]


@pytest.fixture(scope="module", name="sites")
def sites_fixture(package_trees: dict) -> dict[str, Site]:
    """Every `complete_run` call site under services/, read once.

    Through `source_ast.package_trees`, so the parse is paid once per worker in
    session setup and shared with every other census rather than billed to this
    test's call (`slow_test_ceiling`). The substring skip is still worth its line:
    the tree holds about a thousand service modules and ten mention `complete_run`.
    """
    found: dict[str, Site] = {}
    for path, tree in sorted(package_trees.items()):
        if not path.is_relative_to(SERVICES):
            continue
        if "complete_run(" not in path.read_text(encoding="utf-8"):
            continue
        functions = [
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        by_name = {fn.name: fn for fn in functions}
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "complete_run"
            ):
                continue
            name = _enclosing(functions, node)
            body = by_name.get(name)
            advance = next(
                (ast.unparse(kw.value) for kw in node.keywords if kw.arg == "advance_workflow"),
                "<default:True>",
            )
            found[f"{path.relative_to(SERVICES).as_posix()}::{name}"] = Site(
                key=f"{path.relative_to(SERVICES).as_posix()}::{name}",
                lineno=node.lineno,
                advance_workflow=advance,
                names_external_harness=bool(body)
                and any(
                    isinstance(inner, ast.Attribute) and inner.attr == "external_harness"
                    for inner in ast.walk(body)
                ),
                calls_the_core=bool(body)
                and any(
                    isinstance(inner, ast.Call)
                    and (
                        getattr(inner.func, "id", "") == "settle_external_run"
                        or getattr(inner.func, "attr", "") == "settle_external_run"
                    )
                    for inner in ast.walk(body)
                ),
            )
    return found


# ---- the class invariant ------------------------------------------------


def test_the_census_names_every_settlement_site_in_the_source(sites: dict[str, Site]):
    """AC10's "a site added later fails it". The census is the whole source set.

    An unclassified site is the failure this criterion exists for: the fourth
    one was found by reading, not by a test, and the extraction's own docstring
    asserted a count that was already wrong. Classify a new site into
    MUST_ROUTE_SITES or EXEMPT_SITES with its reason — do not delete the key.
    """
    classified = set(MUST_ROUTE_SITES) | set(EXEMPT_SITES) | {CORE}
    unclassified = sorted(set(sites) - classified)
    assert unclassified == [], (
        "these complete_run sites are not in this file's census, so nothing says whether a "
        f"row carrying external_harness can reach them: {unclassified}"
    )
    vanished = sorted(classified - set(sites))
    assert vanished == [], (
        "the census names sites the source no longer has; a stale census passes while it "
        f"guards nothing: {vanished}"
    )


def test_every_site_a_harness_row_can_reach_routes_through_the_core(sites: dict[str, Site]):
    """AC10's first clause: never a bare complete_run for this kind.

    Both halves are required. `settle_external_run` alone could sit in a branch
    that the kind never reaches; an `external_harness` reference alone is a site
    that noticed the kind and still settled it itself.
    """
    bare = sorted(
        key
        for key in MUST_ROUTE_SITES
        if not (sites[key].names_external_harness and sites[key].calls_the_core)
    )
    assert bare == [], (
        "these settle a row that can carry external_harness without routing it through "
        f"external_lease.settle_external_run: {bare}. Each reaches complete_run with "
        "advance_workflow at its default, so a parallel member routes its whole stage off "
        "one lane"
    )


def test_the_core_is_not_counted_as_one_of_its_own_callers(sites: dict[str, Site]):
    """Mutation killer: satisfying the test above by calling the core from itself.

    `settle_external_run` calls `complete_run`; that is its job. A site that
    imports and re-enters the core instead of being replaced by it would satisfy
    both halves above, so the core's own site is held out of the census and
    asserted to be the only one in its module.
    """
    assert CORE in sites, "the settlement core no longer calls complete_run at all"
    in_core_module = [key for key in sites if key.startswith("runs/external_lease.py::")]
    assert in_core_module == [CORE], (
        f"the settlement core's module gained a second complete_run site: {in_core_module}"
    )


def test_every_exemption_states_a_reason(sites: dict[str, Site]):
    """An exemption with no reason is a grep nobody can change honestly (RA9)."""
    thin = sorted(key for key, reason in EXEMPT_SITES.items() if len(reason.strip()) < 60)
    assert thin == [], (
        f"these exemptions state no checkable reason: {thin}. A reviewer has to be able to "
        "disagree with the claim, not just with the verdict"
    )


def test_the_run_level_exemption_still_refuses_to_route_a_stage(sites: dict[str, Site]):
    """The one exemption whose reason IS its own source, pinned.

    `_fail_stamped_members` is exempt because it is already run-level
    (`advance_workflow=False`) by a decision recorded in its docstring. If that
    argument ever goes, the exemption's reason is gone with it and the site
    belongs in MUST_ROUTE_SITES — so the claim is asserted rather than trusted.
    """
    site = sites["parallel_stage.py::_fail_stamped_members"]
    assert site.advance_workflow == "False", (
        "the run-level exemption now routes the stage "
        f"(advance_workflow={site.advance_workflow}), so its stated reason no longer holds"
    )


def test_the_cores_stated_caller_count_matches_the_callers_that_exist():
    """AC10's second clause. The docstring's own count was wrong when written.

    "Three callers" was the sentence; a fourth already existed. A count in prose
    is a claim, and this is the only thing that can check it.
    """
    core = SERVICES / "runs" / "external_lease.py"
    assert core.exists(), (
        "the settlement core named by AC2 is not at services/runs/external_lease.py"
    )

    words = {
        "one": 1,
        "two": 2,
        "three": 3,
        "four": 4,
        "five": 5,
        "six": 6,
        "seven": 7,
        "eight": 8,
    }
    docstring = ast.get_docstring(parse_path(core)) or ""
    stated = [
        count
        for word, count in words.items()
        if f"{word} caller" in docstring.lower() or f"{word} callers" in docstring.lower()
    ]
    assert len(stated) == 1, (
        f"the core's docstring states {len(stated)} caller counts, not one: {docstring[:300]!r}"
    )

    # Call SITES, not modules: the fourth caller is a second site inside a module
    # that already calls the core, so a module count cannot see it arrive — which
    # is how "Three callers" stayed written while four existed.
    callers = []
    for path in sorted(SERVICES.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if path == core or "settle_external_run" not in text:
            continue
        for node in ast.walk(parse_path(path)):
            if isinstance(node, ast.Call) and "settle_external_run" in (
                getattr(node.func, "id", ""),
                getattr(node.func, "attr", ""),
            ):
                callers.append(f"{path.relative_to(SERVICES).as_posix()}:{node.lineno}")
    assert stated[0] == len(callers), (
        f"the core's docstring says {stated[0]} callers and {len(callers)} call sites exist: "
        f"{callers}. The sentence is what the next reader acts on, and it was already wrong "
        "once"
    )


def test_no_executor_path_can_reach_a_harness_row():
    """The reachability claim that lets this file scan services/ and not agents/.

    Thirteen `complete_run` sites live under `agents/executors/`, every one of
    them holding a run its own executor is driving. They are out of the census
    because a harness row is never dispatched — `external_harness.py` renders a
    stage prompt and opens a row, and schedules nothing. Asserted, not assumed:
    the day a checkout starts dispatching, this fails and the exclusion is
    re-opened rather than silently wrong.
    """
    source = (SERVICES / "external_harness.py").read_text(encoding="utf-8")
    dispatchers = [
        name
        for name in ("schedule_agent_run", "execute_agent_run_background", "executor.execute(")
        if name in source
    ]
    assert dispatchers == [], (
        f"external_harness.py now dispatches a run ({dispatchers}), so an external-harness "
        "row can reach the executor settlement sites under agents/executors/ and this "
        "file's scan no longer covers every path AC10 names"
    )
