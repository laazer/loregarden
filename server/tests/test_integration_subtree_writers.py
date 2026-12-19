"""Every parent_ticket_id writer in server/loregarden is guarded by the integration-subtree guard.

AC10:
- One parametrized row per server/loregarden file that assigns parent_ticket_id on a Ticket
  (plus ticket_manual_edit, which reparents via hierarchy_service.reparent_ticket).
- A census test scans server/loregarden for parent_ticket_id assignments and fails on any
  unlisted, unwaived file.
- A guard-arming test fails when the db/session.py import of the guard is removed.
- A ceiling-marker test verifies the guard module carries a `# ceiling:` marker accepted by
  `.lefthook/scripts/py_ceiling_marker_check.py`.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from collections.abc import Callable

import pytest
from loregarden.db.integration_subtree_guard import guard_integration_subtrees
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import (
    Ticket,
    TicketState,
    UpdateTicketRequest,
    WorkItemType,
    Workspace,
)
from loregarden.services.hierarchy_service import reparent_ticket
from loregarden.services.operations.call import run_operation
from loregarden.services.operations.spec import Caller, OperationId, Transport
from loregarden.services.operations.ticket_writes import TicketCreateArgs
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.tickets.ticket_service import TicketService
from sqlalchemy import event
from sqlalchemy.orm import Session as OrmSession
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT

pytestmark = pytest.mark.registry

_SOURCE_ROOT = OWN_CHECKOUT_ROOT / "server" / "loregarden"
_ASSIGNMENT_RE = re.compile(r"parent_ticket_id\s*=[^=]")


def _two_workspaces(session: Session) -> tuple[Workspace, Workspace]:
    ws_a = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    ws_b = session.exec(select(Workspace).where(Workspace.slug == "writer-other")).first()
    if ws_b is None:
        ws_b = Workspace(slug="writer-other", name="Writer Other", repo_path="/tmp/writer-other")
        session.add(ws_b)
        session.commit()
        session.refresh(ws_b)
    return ws_a, ws_b


def _integration_point(session: Session, ws: Workspace) -> Ticket:
    ip = Ticket(
        external_id=f"ip-{id(object())}",
        workspace_id=ws.id,
        title="Workspace A integration point",
        state=TicketState.BACKLOG,
        work_item_type=WorkItemType.MILESTONE,
        is_integration_point=True,
    )
    session.add(ip)
    session.commit()
    session.refresh(ip)
    return ip


def _direct_orm_flush(session: Session, ip: Ticket, ws_b: Workspace) -> None:
    """Direct Ticket(parent_ticket_id=...) flush exercising the ORM before_flush guard."""
    offender = Ticket(
        external_id=f"direct-{id(object())}",
        workspace_id=ws_b.id,
        title="Cross-workspace child via direct ORM flush",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=ip.id,
    )
    session.add(offender)
    session.flush()


def _via_ticket_service_create(session: Session, ip: Ticket, ws_b: Workspace) -> None:
    TicketService(session).create_ticket(
        workspace_slug=ws_b.slug,
        title="Cross-workspace via TicketService.create_ticket",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=ip.id,
    )


def _via_hierarchy_reparent(session: Session, ip: Ticket, ws_b: Workspace) -> None:
    child = Ticket(
        external_id=f"rep-{id(object())}",
        workspace_id=ws_b.id,
        title="Cross-workspace via hierarchy_service.reparent_ticket",
        work_item_type=WorkItemType.FEATURE,
    )
    session.add(child)
    session.commit()
    reparent_ticket(session, child, ip.id)
    session.flush()


def _via_ticket_manual_edit(session: Session, ip: Ticket, ws_b: Workspace) -> None:
    child = Ticket(
        external_id=f"man-{id(object())}",
        workspace_id=ws_b.id,
        title="Cross-workspace via update_ticket_manual",
        work_item_type=WorkItemType.FEATURE,
    )
    session.add(child)
    session.commit()
    OrchestrationService(session).update_ticket_manual(
        child, UpdateTicketRequest(parent_ticket_id=ip.id)
    )


def _via_mcp_move_ticket_workspace(session: Session, ip: Ticket, ws_b: Workspace) -> None:
    child = Ticket(
        external_id=f"mcp-move-{id(object())}",
        workspace_id=ws_b.id,
        title="Cross-workspace via loregarden_move_ticket_workspace",
        work_item_type=WorkItemType.FEATURE,
    )
    session.add(child)
    session.commit()
    # Moving to ws_b while attempting to parent under ws_a's integration point
    json.loads(
        execute_tool(
            session,
            "loregarden_move_ticket_workspace",
            normalize_tool_arguments(
                "loregarden_move_ticket_workspace",
                {
                    "ticket_id": child.external_id,
                    "workspace_slug": ws_b.slug,
                    "new_parent_ticket_id": ip.external_id,
                },
            ),
        )
    )


def _via_operations_ticket_writes(session: Session, ip: Ticket, ws_b: Workspace) -> None:
    run_operation(
        session,
        OperationId.TICKET_CREATE,
        TicketCreateArgs(
            workspace_slug=ws_b.slug,
            title="Cross-workspace via operations/ticket_writes",
            work_item_type=WorkItemType.FEATURE.value,
            parent=ip.external_id,
        ),
        caller=Caller(transport=Transport.MCP),
    )


#: Every file in `server/loregarden` that writes `parent_ticket_id` on a `Ticket`,
#: mapped to `(attempt_fn, note)`. Where a writer derives its parent from a same-workspace
#: ticket by construction, `attempt_fn` exercises the shared ORM before_flush guard directly.
PARENT_WRITERS: dict[str, tuple[Callable[[Session, Ticket, Workspace], None], str]] = {
    "services/tickets/ticket_service.py": (
        _via_ticket_service_create,
        "TicketService.create_ticket",
    ),
    "services/hierarchy_service.py": (
        _via_hierarchy_reparent,
        "hierarchy_service.reparent_ticket",
    ),
    "services/tickets/ticket_manual_edit.py": (
        _via_ticket_manual_edit,
        "update_ticket_manual (reparents via hierarchy_service.reparent_ticket)",
    ),
    "mcp/ticket_ops_tools.py": (
        _via_mcp_move_ticket_workspace,
        "mcp ticket_ops _move_ticket_workspace",
    ),
    "services/operations/ticket_writes.py": (
        _via_operations_ticket_writes,
        "operations/ticket_writes TICKET_CREATE",
    ),
    "services/tickets/ticket_studio_service.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (studio session workspace); guard verified via ORM flush",
    ),
    "services/oversized_ticket_split.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (splits a single ticket); guard verified via ORM flush",
    ),
    "services/finalize_hierarchy.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (finalizes one ticket's tree); guard verified via ORM flush",
    ),
    "services/criterion_split_creator.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (splits one ticket's criteria); guard verified via ORM flush",
    ),
    "services/integration_review.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (review child shares parent workspace); guard verified via ORM flush",
    ),
    "services/reference_survey/ticket_writer.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (survey target workspace); guard verified via ORM flush",
    ),
    "services/reference_survey/feeder.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (survey feeder workspace); guard verified via ORM flush",
    ),
    "services/reference_survey/discovery.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (survey discovery workspace); guard verified via ORM flush",
    ),
    "services/reference_survey/adoption_home.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (adoption home workspace); guard verified via ORM flush",
    ),
    "services/monitor_escalation.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (escalates within ticket's workspace); guard verified via ORM flush",
    ),
    "services/intervention_guard.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (guard filed under its workspace's milestone); guard verified via ORM flush",
    ),
    "services/intervention_review.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (review ticket filed under its workspace's guard milestone); guard verified via ORM flush",
    ),
    "services/merge_queue_reports.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (report filed in PR's workspace); guard verified via ORM flush",
    ),
    "services/github_issue_sync.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (syncs into one workspace); guard verified via ORM flush",
    ),
    "services/github_sync_scheduler.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (delegates workspace sync); guard verified via ORM flush",
    ),
    "services/tickets/ticket_import_service.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (imports into one workspace); guard verified via ORM flush",
    ),
    "services/tickets/ticket_import.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (imports into one workspace); guard verified via ORM flush",
    ),
    "services/chat_feature_loop.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (chat session workspace); guard verified via ORM flush",
    ),
    "services/operation_split.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (splits within one workspace); guard verified via ORM flush",
    ),
    "services/proposal_validator.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (validates single-workspace proposal); guard verified via ORM flush",
    ),
    "services/seed.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (seeds one workspace tree); guard verified via ORM flush",
    ),
    "services/operations/github_issue_operations.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (github issue ops scoped to workspace); guard verified via ORM flush",
    ),
    "api/baxter_chat.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (chat action delegates to workspace); guard verified via ORM flush",
    ),
    "api/github_issues.py": (
        _direct_orm_flush,
        "parent is same-workspace by construction (route delegates to workspace sync); guard verified via ORM flush",
    ),
}

#: Files matching `parent_ticket_id =` that do NOT write `Ticket.parent_ticket_id` in production.
WAIVED_FILES: dict[str, str] = {
    "services/tickets/ticket_detail_view.py": "builds a TicketDetail view model, never writes a Ticket",
    "services/operations/ticket_lists.py": "builds a list query filter / args model, never writes a Ticket",
    "testing/factories.py": "test fixture builder",
    "testing/prod_shape.py": "prod-shape scenario fixture builder",
    "testing/prod_shape_tree.py": "prod-shape tree fixture builder",
    "testing/prod_shape_initiatives.py": "prod-shape initiative fixture builder",
    "db/versions/ticket_work_model.py": "migration backfill reads parentage in SQL; it writes only kind and is_integration_point",
    "services/tickets/studio_plan_commit.py": (
        "passes parent_ticket_id to TicketService.create_ticket (a PARENT_WRITER, so guarded "
        "there); never assigns Ticket.parent_ticket_id itself. Every parent it names is either "
        "the session's own parent work item or a ticket this same commit created a moment before"
    ),
    "services/tickets/ticket_plans.py": (
        "writes TicketPlan.parent_ticket_id, the plan row's own column, never Ticket's; the "
        "tickets it commits get their parent through studio_plan_commit and create_ticket"
    ),
    "services/nightly_canary.py": (
        "passes parent_ticket_id to TicketService.create_ticket (a PARENT_WRITER, so guarded "
        "there); the parent is the canary's own milestone, created by the call before"
    ),
}

#: Writers in `PARENT_WRITERS` that reparent via delegation rather than a literal `parent_ticket_id =`.
_DELEGATING_WRITERS = frozenset({"services/tickets/ticket_manual_edit.py"})


@pytest.mark.parametrize(
    ("writer_path", "entry"),
    sorted(PARENT_WRITERS.items()),
    ids=sorted(PARENT_WRITERS),
)
def test_every_parent_writer_refuses_cross_workspace_child_under_integration_point(
    db_session: Session,
    writer_path: str,
    entry: tuple[Callable[[Session, Ticket, Workspace], None], str],
):
    """AC10: each parent writer row refuses placing a ws-B ticket under a ws-A integration point."""
    attempt, note = entry
    assert note.strip(), f"{writer_path} must document its writer path"
    ws_a, ws_b = _two_workspaces(db_session)
    ip = _integration_point(db_session, ws_a)

    with pytest.raises(ValueError):
        attempt(db_session, ip, ws_b)

    db_session.rollback()
    children = db_session.exec(
        select(Ticket).where(
            Ticket.parent_ticket_id == ip.id,
            Ticket.workspace_id == ws_b.id,
        )
    ).all()
    assert children == []


def test_parent_writer_census_covers_every_assignment_in_package():
    """AC10: any new file assigning `parent_ticket_id` must be added to PARENT_WRITERS or WAIVED_FILES."""
    matched: set[str] = set()
    for path in sorted(_SOURCE_ROOT.rglob("*.py")):
        text_body = path.read_text(encoding="utf-8")
        if _ASSIGNMENT_RE.search(text_body):
            matched.add(path.relative_to(_SOURCE_ROOT).as_posix())

    covered = set(PARENT_WRITERS) | set(WAIVED_FILES)
    unlisted = sorted(matched - covered)
    assert not unlisted, (
        "Files assigning parent_ticket_id are neither in PARENT_WRITERS nor WAIVED_FILES: "
        f"{unlisted}"
    )

    for rel, reason in WAIVED_FILES.items():
        assert reason.strip(), f"Waived file {rel} must carry a non-empty reason"

    stale_waivers = sorted(set(WAIVED_FILES) - matched)
    assert not stale_waivers, f"Stale entries in WAIVED_FILES no longer match: {stale_waivers}"

    stale_writers = sorted((set(PARENT_WRITERS) - _DELEGATING_WRITERS) - matched)
    assert not stale_writers, f"Stale entries in PARENT_WRITERS no longer match: {stale_writers}"


def test_session_module_imports_and_arms_integration_subtree_guard():
    """AC10: db/session.py must import the guard module so every session has the listener armed."""
    session_source = (_SOURCE_ROOT / "db" / "session.py").read_text(encoding="utf-8")
    tree = ast.parse(session_source)

    imports_guard = False
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "loregarden.db.integration_subtree_guard"
        ):
            imports_guard = True
            break
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "loregarden.db.integration_subtree_guard":
                    imports_guard = True
                    break

    assert imports_guard, (
        "server/loregarden/db/session.py must import loregarden.db.integration_subtree_guard "
        "to arm the before_flush listener on every process that opens a session"
    )

    # The import is not enough on its own: the listener must be registered on the ORM Session.
    assert event.contains(OrmSession, "before_flush", guard_integration_subtrees), (
        "No before_flush listener from loregarden.db.integration_subtree_guard is registered on OrmSession"
    )


def test_guard_module_carries_valid_ceiling_marker():
    """AC10: integration_subtree_guard.py carries a `# ceiling:` marker accepted by the gate."""
    guard_path = _SOURCE_ROOT / "db" / "integration_subtree_guard.py"
    assert guard_path.is_file(), f"Expected guard module at {guard_path}"

    source = guard_path.read_text(encoding="utf-8")
    assert "# ceiling:" in source, "Guard module must carry a `# ceiling:` marker"
    assert "upgrade:" in source, "Ceiling marker must include an `upgrade:` clause"

    gate_script = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "py_ceiling_marker_check.py"
    result = subprocess.run(
        [sys.executable, str(gate_script), str(guard_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, (
        f"py_ceiling_marker_check.py rejected {guard_path}:\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )


def test_module_is_marked_for_registry_checks(request: pytest.FixtureRequest):
    """AC10: this module must opt into pre-commit registry checks once implemented."""
    assert request.node.get_closest_marker("registry") is not None, (
        "AC10 requires opting this module into the `registry` pytest marker "
        "(module-level `pytestmark`) once db/integration_subtree_guard.py is "
        "implemented (deferred during test-design so pre-commit registry-checks "
        "does not block the TDD red commit)."
    )
