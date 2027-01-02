"""A new work ticket says what shows it is done, whichever path creates it.

130 of the 515 bugs filed in December 2026 had no acceptance criterion, and every
one was held from starting with nobody asked to write one. So the one function
every caller creates through refuses them, and the exceptions are a closed list.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import loregarden
import pytest
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import Ticket, WorkItemType
from loregarden.services.acceptance_criteria import (
    CriteriaOwed,
    MissingCriteriaError,
    missing_criteria_reason,
)
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import func, select

CONTAINERS = {WorkItemType.MILESTONE, WorkItemType.INITIATIVE}


@pytest.mark.parametrize("kind", list(WorkItemType))
@pytest.mark.parametrize("given", [None, [], ["", "   "]])
def test_every_type_but_a_container_needs_a_criterion(kind, given):
    assert bool(missing_criteria_reason(kind, given)) is (kind not in CONTAINERS)
    assert missing_criteria_reason(kind, ["it works"]) == ""
    assert missing_criteria_reason(kind, given, is_conceptual=True) == ""


def _milestone(session) -> Ticket:
    return TicketService(session).create_ticket(
        workspace_slug="loregarden", title="Parent", work_item_type=WorkItemType.MILESTONE
    )


def _count(session) -> int:
    return session.exec(select(func.count()).select_from(Ticket)).one()


def test_a_refused_ticket_is_not_created_and_the_refusal_says_what_to_add(db_session):
    parent = _milestone(db_session)
    before = _count(db_session)

    with pytest.raises(MissingCriteriaError, match="bug needs at least one acceptance criterion"):
        TicketService(db_session).create_ticket(
            workspace_slug="loregarden",
            title="Found in passing",
            work_item_type=WorkItemType.BUG,
            parent_ticket_id=parent.id,
        )

    assert _count(db_session) == before


def test_the_agent_tool_refuses_then_takes_the_same_ticket_with_a_criterion(db_session):
    parent = _milestone(db_session)
    args = {
        "workspace_slug": "loregarden",
        "title": "Found in passing",
        "work_item_type": "bug",
        "parent": parent.external_id,
    }

    def create(**extra) -> dict:
        normalized = normalize_tool_arguments("loregarden_create_ticket", {**args, **extra})
        return json.loads(execute_tool(db_session, "loregarden_create_ticket", normalized))

    with pytest.raises(MissingCriteriaError):
        create()
    made = create(acceptance_criteria=["The list scrolls to its last row."])

    assert db_session.get(Ticket, made["id"]).acceptance_criteria_json != "[]"


def test_the_app_is_told_why_as_a_400(client):
    workspace = "loregarden"
    parent = client.post(
        "/api/tickets",
        json={"workspace_slug": workspace, "title": "P", "work_item_type": "milestone"},
    ).json()
    refused = client.post(
        "/api/tickets",
        json={
            "workspace_slug": workspace,
            "title": "No criteria",
            "work_item_type": "feature",
            "parent_ticket_id": parent["id"],
        },
    )

    assert refused.status_code == 400
    assert "at least one acceptance criterion" in refused.text


def _owed_by_module() -> dict[str, set[str]]:
    root = Path(loregarden.__file__).parent
    owed: dict[str, set[str]] = {}
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg == "criteria_owed":
                    name = str(path.relative_to(root))
                    owed.setdefault(name, set()).add(ast.unparse(keyword.value))
    return owed


def test_only_these_may_file_a_ticket_whose_criteria_come_later():
    # A new entry is a decision: it files tickets nothing will start until
    # somebody writes a criterion, so say who that is in `CriteriaOwed`.
    assert _owed_by_module() == {
        "services/chat_feature_loop.py": {"CriteriaOwed.OPERATOR_ACCEPTS_FIRST"},
        "services/github_issue_sync.py": {"CriteriaOwed.GITHUB_ISSUE"},
        "services/reference_survey/adoption_home.py": {"CriteriaOwed.CHILDREN_CARRY_IT"},
    }
    assert len(CriteriaOwed) == 3


def test_a_row_built_past_the_service_is_checked_too():
    # `finalize_hierarchy` builds its own rows; the seed is a fixed tree. Any other
    # module constructing a `Ticket` would skip the refusal.
    root = Path(loregarden.__file__).parent
    builders = {
        str(path.relative_to(root))
        for path in (root / "services").rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "Ticket"
    }
    assert builders == {
        "services/finalize_hierarchy.py",
        "services/seed.py",
        "services/tickets/ticket_service.py",
    }
    assert "require_criteria(" in (root / "services/finalize_hierarchy.py").read_text()
