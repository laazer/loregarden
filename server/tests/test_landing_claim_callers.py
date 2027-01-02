"""AC7, the class: no path that starts a landing reaches the queue without the claim.

The reported instance is one retry of one MCP call. The class is "a path that
can start a landing and reaches the land-verify capacity queue without first
taking the per-ticket landing claim", and the census the spec artifact
6c328d4e-f4bf-4a78-a6a2-b7c78ee05518 took is two callers —
`mcp/ticket_ops_tools.py:171` (the 2026-12-25 retry) and `services/landing.py:140`
(the background landing, pid 75188). The triage note named only the first.

So the census is read from the SOURCE here, not copied into this file. A third
caller added next month fails `test_every_caller_of_land_ticket_is_driven_here`
with the path and line it was added at, which is the only way a conformance test
stays a conformance test rather than becoming two hard-coded cases.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from unittest import mock
from uuid import uuid4

import pytest
from loregarden.mcp.ticket_ops_tools import execute_ticket_ops_tool
from loregarden.models.domain import OrchestrationRunStatus
from loregarden.services import land_ticket as land_ticket_module
from loregarden.services.landing import land_before_done
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from sqlmodel import Session
from tests.factories import make_orchestration_run
from tests.landing_claim_helpers import LIVE_OTHER_PID, d1_refusal, foreign_claim
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.tree_publish_helpers import clear_process_state, make_workspace, tree_with_child_branch
from tests.worktree_helpers import at_terminal_stage, blocking_text, make_repo

#: The package the census walks, in the checkout this test file lives in.
#: `OWN_CHECKOUT_ROOT`, not `REPO_ROOT`: the census is about the code under test,
#: and following `LOREGARDEN_REPO_ROOT` would enumerate the primary checkout's
#: callers while asserting about this branch's guard (`tests/repo_paths.py`).
_PACKAGE = OWN_CHECKOUT_ROOT / "server" / "loregarden"

#: Where `land_ticket` is defined. Its own module is read like any other — a
#: recursive call would be a caller too — but the `def` line is not a call.
_SYMBOL = "land_ticket"

PUSH_ONLY = {"commit": True, "push": True, "open_pr": False}


@pytest.fixture(scope="module", autouse=True)
def _templates_built(tmp_path_factory, schema_template):
    """The repository and schema templates, built outside any test's own setup.

    Only function-scoped setup counts against the per-test ceiling
    (`tests/slow_test_ceiling.py`), so the once-per-process builds belong here
    rather than on whichever test happens to run first.
    """
    assert schema_template.exists()
    make_repo(tmp_path_factory.mktemp("repo-template"))


@pytest.fixture(autouse=True)
def _fresh_process_state():
    clear_process_state()
    yield
    clear_process_state()


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session, tmp_path):
    return make_workspace(session, make_repo(tmp_path), "landing-callers")


@pytest.fixture(name="child")
def child_fixture(session, workspace):
    """A child ticket with one commit on its branch, parked at its terminal stage."""
    repo = Path(workspace.repo_path)
    _, child, _ = tree_with_child_branch(session, workspace, repo, chain=PUSH_ONLY)
    at_terminal_stage(session, child)
    return child


def _enclosing_functions(tree: ast.Module) -> dict[int, str]:
    """Every line of the module mapped to the function it is inside.

    Built once per file, from the function spans, so a call's caller is named
    rather than reported as a bare line number nobody can route to.
    """
    spans: dict[int, str] = {}
    functions = [
        node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    # Widest first, so a nested function's own name wins over its enclosing one:
    # `ast.walk` is breadth-first by node, not by span, so writing in walk order
    # would name whichever happened to come last.
    for node in sorted(
        functions, key=lambda f: (f.end_lineno or f.lineno) - f.lineno, reverse=True
    ):
        for line in range(node.lineno, (node.end_lineno or node.lineno) + 1):
            spans[line] = node.name
    return spans


def _calls_in(path: Path, source: str) -> list[str]:
    """`<repo-relative path>::<function>` for every call of `land_ticket` in ``source``."""
    tree = ast.parse(source)
    enclosing = _enclosing_functions(tree)
    relative = path.relative_to(OWN_CHECKOUT_ROOT).as_posix()
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if name != _SYMBOL:
            continue
        found.append(f"{relative}::{enclosing.get(node.lineno, '<module>')}")
    return found


@pytest.fixture(scope="module", name="census")
def census_fixture() -> list[str]:
    """Every caller of `land_ticket` in the package, read from the source.

    The text is read and filtered before anything is parsed: `ast.parse` on
    every file in the package is seconds of work to answer a question a
    substring settles for all but a handful (`tests/slow_test_ceiling.py`).
    """
    callers: list[str] = []
    for path in sorted(_PACKAGE.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if f"{_SYMBOL}(" not in source:
            continue
        callers.extend(_calls_in(path, source))
    return sorted(set(callers))


def _drive_the_mcp_tool(session, ticket, workspace) -> tuple[bool, str]:
    """`loregarden_land_ticket`, the call the 2026-12-25 retry made."""
    payload = json.loads(
        execute_ticket_ops_tool(
            "loregarden_land_ticket",
            session,
            OrchestrationCallbackService(session),
            {"ticket_id": ticket.id},
        )
    )
    return payload["ok"], payload["detail"]


def _drive_the_pipeline(session, ticket, workspace) -> tuple[bool, str]:
    """`land_before_done`, the control plane's own background landing.

    Run from inside a RUNNING orchestration, as `_handle_agentless_stage` does,
    so the refusal takes the path a real terminal stage takes.
    """
    live = make_orchestration_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code=f"ORCH-{uuid4().hex[:8]}",
    )
    live.status = OrchestrationRunStatus.RUNNING
    session.add(live)
    session.commit()
    orch = OrchestrationService(session)
    instance, stages = orch._resolve_stages(ticket)  # noqa: SLF001 - the loop's own resolution
    derived = land_before_done(session, ticket, instance, stages, stage_key="done")
    session.refresh(ticket)
    # `blocking_text`, not `blocking_issues`: D1 plus `LAND_BLOCK_LEAD` is about
    # 188 characters against `BLOCKING_ISSUE_INLINE_LIMIT`'s 200, so a longer
    # branch name or a seven-digit pid files the words as an ERROR artifact
    # behind a pointer and leaves a teaser inline.
    return derived, blocking_text(session, ticket)


#: The census entry each driver stands for. A caller with no driver fails the
#: enumeration test below; a driver for a caller that no longer exists fails it
#: too, so a path deleted upstream cannot leave a test asserting about nothing.
DRIVERS = {
    "server/loregarden/mcp/ticket_ops_tools.py::_land_ticket": _drive_the_mcp_tool,
    "server/loregarden/services/landing.py::_land_unless_blocked": _drive_the_pipeline,
}


def test_every_caller_of_land_ticket_is_driven_here(census):
    """AC7. The census is the source's, and every entry in it is exercised below.

    This is the test a caller nobody listed fails. `services/landing.py:140` was
    absent from the triage note and found only by the plan stage; the next one
    will be found by this.
    """
    assert census, "the census found no caller of land_ticket at all"
    assert set(census) == set(DRIVERS), (
        "callers of land_ticket with no driver in DRIVERS (or drivers for callers that no "
        f"longer exist): {sorted(set(census) ^ set(DRIVERS))}"
    )


@pytest.mark.parametrize("caller", sorted(DRIVERS))
def test_a_caller_is_refused_while_a_live_foreign_pid_holds_the_claim(
    session, workspace, child, caller
):
    """AC7. Each entry point, refused by the row, with the verifier never reached.

    The claim is taken INSIDE `land_ticket` rather than at either call site, so
    this passes for both callers from one guard — and would fail for whichever
    one a guard written at a call site missed.
    """
    _, started_at = foreign_claim(session, child, workspace, pid=LIVE_OTHER_PID)
    refusal = d1_refusal(LIVE_OTHER_PID, started_at)

    with mock.patch.object(
        land_ticket_module, "land_verifier", wraps=land_ticket_module.land_verifier
    ) as verifier:
        ok, detail = DRIVERS[caller](session, child, workspace)

    assert ok is False, f"{caller} landed a ticket another process is landing"
    assert refusal in detail, f"{caller} did not report the holder: {detail!r}"
    assert verifier.call_count == 0, f"{caller} reached the land verifier"


def test_the_pipeline_refusal_keeps_both_facts_where_a_person_reads_them(session, workspace, child):
    """AC1 on the pipeline path: the words have to survive the block, not just be returned.

    `land_before_done` does not return the detail to anyone — it blocks the
    terminal stage with it — so the criterion is met only if the pid and the
    instant are still readable on the ticket afterwards. They are close to the
    edge: D1 plus `LAND_BLOCK_LEAD` is about 188 characters against
    `artifact_service.BLOCKING_ISSUE_INLINE_LIMIT`'s 200, so on a longer branch
    name the words move behind an artifact pointer and a test reading
    `blocking_issues` alone would see a teaser.
    """
    _, started_at = foreign_claim(session, child, workspace, pid=LIVE_OTHER_PID)

    _drive_the_pipeline(session, child, workspace)

    recorded = blocking_text(session, child)
    assert str(LIVE_OTHER_PID) in recorded, recorded
    assert started_at.isoformat(timespec="seconds") in recorded, recorded
