"""A block reason is stored as its text, never as a terminal's colour codes.

lg-tickets-reach-2982: lmkr-execution-leaves-91's `blocking_issues` began with
lefthook's 24-bit gradient banner (`ESC[38;2;0;0;0m╭ESC[38;2;5;5;5m─…`), and the
rollup repeated it into the "Blocked under it" reason of two parents. The guard
(`db/block_text_guard.py`) is a mapper listener on insert and update, so every
ORM writer reaches it; the census below is what makes a new writer say so out loud, and
the bypass scan refuses the one kind of write the listener cannot see.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from pathlib import Path

_ASSIGN_NODES = (ast.Assign, ast.AugAssign, ast.AnnAssign)

import pytest
from loregarden.db.block_text_guard import strip_on_insert, strip_on_update
from loregarden.models.domain import (
    BlockKind,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.services.artifact_service import (
    BLOCKING_ISSUE_INLINE_LIMIT,
    block_ticket_for_unresolved_blocker,
)
from loregarden.services.block_text_invariant import BLOCK_REASONS_CARRY_NO_TERMINAL_CODES
from loregarden.services.invariants import run_invariant
from loregarden.services.tickets.ticket_rollup import BLOCKED_UNDER_NOTE, reconcile_all_parents
from sqlalchemy import event, text
from sqlmodel import Session
from tests.source_ast import PACKAGE, parse_path
from tests.test_block_repair import IMPLEMENT, ticket_fixture  # noqa: F401

#: A new writer of `blocking_issues` should fail the census at the commit that
#: adds it, not two stages later.
pytestmark = pytest.mark.registry

#: The words a reader needs, which must survive.
WORDS = "pytest failed: 3 tests in tests/test_x.py"
#: Those words as a CLI printed them: a gradient frame, bold red, a reset.
ANSI_REASON = (
    f"\x1b[38;2;0;0;0m╭\x1b[38;2;5;5;5m─\x1b[38;2;11;11;11m╮\x1b[m \x1b[1;31m{WORDS}\x1b[0m"
)

#: lmkr-execution-leaves-91's shape: lefthook's banner, one colour code per
#: box-drawing character, then the hook output that names the failure. Over the
#: inline limit, so the reason keeps an opening and points at the rest.
_GRADIENT = "".join(f"\x1b[38;2;{n};{n};{n}m─" for n in range(42))
LEFTHOOK_FAILURE = (
    f"\x1b[38;2;0;0;0m╭{_GRADIENT}\x1b[38;2;52;52;52m╮\x1b[m\n"
    "\x1b[38;2;0;0;0m│\x1b[m 🥊 lefthook  v2.1.10   hook:  \x1b[1mpre-commit\x1b[m "
    "\x1b[38;2;52;52;52m│\x1b[m\n"
    f"\x1b[38;2;0;0;0m╰{_GRADIENT}\x1b[38;2;52;52;52m╯\x1b[m\n"
    "\x1b[38;2;0;0;0m│\x1b[m  core.hooksPath is set locally\n"
    f"{WORDS}\n"
)


def _stored(session: Session, ticket_id: str) -> str:
    """The column as the database holds it, past the identity map."""
    return session.exec(  # type: ignore[call-overload]
        text("SELECT blocking_issues FROM tickets WHERE id = :id").bindparams(id=ticket_id)
    ).one()[0]


def _store_raw(session: Session, ticket: Ticket, value: str) -> None:
    """A row as it was before the guard: written past the ORM, as a migration might."""
    session.exec(  # type: ignore[call-overload]
        text("UPDATE tickets SET blocking_issues = :v WHERE id = :id").bindparams(
            v=value, id=ticket.id
        )
    )
    session.commit()
    session.expire(ticket)


def _workspace(session: Session) -> Workspace:
    workspace = Workspace(slug="ansi", name="ansi", repo_path="/nonexistent/ansi")
    session.add(workspace)
    session.commit()
    return workspace


def _plain_ticket(session: Session, workspace: Workspace, code: str, **fields: object) -> Ticket:
    ticket = Ticket.model_validate(
        {
            "external_id": code,
            "workspace_id": workspace.id,
            "title": code,
            "state": TicketState.BACKLOG,
            "work_item_type": WorkItemType.TASK,
            **fields,
        }
    )
    session.add(ticket)
    session.commit()
    return ticket


# ---- the writers, each fed an escape-laden reason ---------------------------


def _via_attribute_assignment(session: Session, ticket: Ticket) -> str:
    """Every `x.blocking_issues = …` in the census reaches the guard this way."""
    ticket.blocking_issues = ANSI_REASON
    session.add(ticket)
    session.commit()
    return ticket.id


def _via_constructor(session: Session, ticket: Ticket) -> str:
    born = Ticket(
        external_id="ansi-born-1",
        workspace_id=ticket.workspace_id,
        title="born blocked",
        work_item_type=WorkItemType.TASK,
        blocking_issues=ANSI_REASON,
    )
    session.add(born)
    session.commit()
    return born.id


def _via_sqlmodel_update(session: Session, ticket: Ticket) -> str:
    ticket.sqlmodel_update({"blocking_issues": ANSI_REASON})
    session.add(ticket)
    session.commit()
    return ticket.id


def _via_unresolved_blocker(session: Session, ticket: Ticket) -> str:
    block_ticket_for_unresolved_blocker(session, ticket, entry=ANSI_REASON, stage_key=IMPLEMENT)
    return ticket.id


def _via_unresolved_blocker_over_the_limit(session: Session, ticket: Ticket) -> str:
    """`record_blocking_issue`'s cut, where the escapes once spent the whole budget."""
    block_ticket_for_unresolved_blocker(
        session, ticket, entry=LEFTHOOK_FAILURE + "x" * 400, stage_key=IMPLEMENT
    )
    return ticket.id


def _via_rollup(session: Session, ticket: Ticket) -> str:
    """The propagation the ticket names: a child's raw reason into its parent's note.

    The child is written past the ORM, as the rows from before the guard were,
    so the rollup is really handed escapes to repeat.
    """
    parent = _plain_ticket(
        session,
        session.get(Workspace, ticket.workspace_id),  # type: ignore[arg-type]
        "ansi-parent-1",
        work_item_type=WorkItemType.FEATURE,
    )
    ticket.parent_ticket_id = parent.id
    ticket.state = TicketState.BLOCKED
    ticket.block_kind = BlockKind.WORK
    session.add(ticket)
    session.commit()
    _store_raw(session, ticket, ANSI_REASON)
    reconcile_all_parents(session)
    session.refresh(parent)
    assert parent.blocking_issues.startswith(BLOCKED_UNDER_NOTE), parent.blocking_issues
    return parent.id


#: The writers reachable with arguments. The rest of `BLOCKING_ISSUES_WRITERS`
#: assign the attribute on a ticket they were handed and flush it, which is
#: exactly what `_via_attribute_assignment` does, through the same listener.
REACHABLE_WRITERS: dict[str, Callable[[Session, Ticket], str]] = {
    "attribute assignment": _via_attribute_assignment,
    "Ticket(...) constructor": _via_constructor,
    "sqlmodel_update": _via_sqlmodel_update,
    "services/artifact_service.py:block_ticket_for_unresolved_blocker": _via_unresolved_blocker,
    "services/artifact_service.py:record_blocking_issue (over the limit)": (
        _via_unresolved_blocker_over_the_limit
    ),
    "services/tickets/ticket_rollup.py:reconcile_all_parents": _via_rollup,
}


@pytest.mark.parametrize(
    ("label", "write"), sorted(REACHABLE_WRITERS.items()), ids=sorted(REACHABLE_WRITERS)
)
def test_every_reachable_writer_stores_the_reason_without_escape_codes(
    db_session: Session, ticket: Ticket, label: str, write: Callable[[Session, Ticket], str]
):
    stored = _stored(db_session, write(db_session, ticket))

    assert "\x1b" not in stored, f"{label} stored escape codes: {stored!r}"
    assert "[38;2;" not in stored, f"{label} left a code's tail behind: {stored!r}"
    assert WORDS in stored or "lefthook" in stored, f"{label} lost the words: {stored!r}"


def test_a_reason_over_the_limit_keeps_words_not_its_frame(db_session: Session, ticket: Ticket):
    """AC3. Stripped after the cut, lmkr-execution-leaves-91 would have kept a row
    of box-drawing; the budget goes to the words the frame was drawn around."""
    stored = _stored(db_session, _via_unresolved_blocker_over_the_limit(db_session, ticket))

    assert len(stored) <= BLOCKING_ISSUE_INLINE_LIMIT
    assert "lefthook" in stored and "pre-commit" in stored and "core.hooksPath" in stored
    assert not re.search("[─-▟]", stored), stored


def test_loading_a_row_does_not_rewrite_it(db_session: Session, ticket: Ticket):
    """The guard is on flushes. A row from before it is the invariant's to repair,
    and reading it must not quietly dirty the session behind a reader."""
    _store_raw(db_session, ticket, ANSI_REASON)

    assert ticket.blocking_issues == ANSI_REASON
    assert ticket not in db_session.dirty


def test_the_guard_is_armed_on_every_session():
    """A listener nothing imports guards nothing."""
    session_source = (PACKAGE / "db" / "session.py").read_text(encoding="utf-8")

    assert "block_text_guard" in session_source
    assert event.contains(Ticket, "before_insert", strip_on_insert)
    assert event.contains(Ticket, "before_update", strip_on_update)


def test_the_guard_module_carries_a_ceiling_marker():
    source = (PACKAGE / "db" / "block_text_guard.py").read_text(encoding="utf-8")

    assert "# ceiling:" in source and "upgrade:" in source


# ---- the invariant: rows from before the guard -------------------------------


def test_the_invariant_repairs_a_row_from_before_the_guard_and_keeps_its_words(
    db_session: Session,
):
    workspace = _workspace(db_session)
    blocked = _plain_ticket(db_session, workspace, "ansi-old-1")
    clean = _plain_ticket(db_session, workspace, "ansi-clean-2", blocking_issues="plain words")
    # The live value's shape: cut mid-code, then the pointer appended to the cut.
    _store_raw(db_session, blocked, f"{ANSI_REASON} \x1b[38;2;23;… (see the Timeline)")

    violations = BLOCK_REASONS_CARRY_NO_TERMINAL_CODES.detect(db_session)
    assert [v.subject_id for v in violations] == [blocked.id]

    check = run_invariant(db_session, BLOCK_REASONS_CARRY_NO_TERMINAL_CODES)

    assert (check.found, check.repaired) == (1, 1)
    assert _stored(db_session, blocked.id) == f"╭─╮ {WORDS} … (see the Timeline)"
    assert _stored(db_session, clean.id) == "plain words"
    assert list(BLOCK_REASONS_CARRY_NO_TERMINAL_CODES.detect(db_session)) == []


# ---- the census ---------------------------------------------------------------

#: Every module under `loregarden/` that writes `blocking_issues`, by assigning
#: the attribute or by passing it on to a writer as a keyword. The listener
#: covers each one already; the list is what makes a new writer say so.
BLOCKING_ISSUES_WRITERS: dict[str, str] = {
    "agents/executors/bridge_cards.py": "assigns",
    "api/tickets.py": "passes on: route_workflow_stage, which assigns",
    "db/block_text_guard.py": "assigns: the guard itself, stripping what a flush writes",
    "db/closed_workflow_guard.py": "assigns",
    "mcp/ticket_ops_tools.py": "assigns",
    "services/approval_resolution.py": "assigns, and passes on to the stage router",
    "services/artifact_service.py": "assigns, through record_blocking_issue",
    "services/block_cause.py": "assigns: a block reason rebuilt from its error artifact",
    "services/block_classification.py": "assigns",
    "services/builtin_orchestrator.py": "assigns",
    "services/exit_action_approvals.py": "assigns",
    "services/external_harness.py": "reads it into a result model; stores nothing",
    "services/gates/gate_parked_sweep.py": "assigns",
    "services/parent_gate_budget.py": "assigns",
    "services/gates/gate_recovery.py": "passes on to the stage router",
    "services/operations/run_callbacks.py": "passes on: complete_stage, which assigns",
    "services/orchestration_callbacks.py": "assigns",
    "services/orchestration_run_start.py": "assigns",
    "services/orchestration_stage_lifecycle.py": "assigns",
    "services/parallel_provider_refusal.py": "assigns",
    "services/parallel_stage.py": "passes on to the stage router",
    "services/pull_request_park.py": "assigns: clears it as the ticket is parked on a PR",
    "services/queue_repair_settle.py": "assigns",
    "services/repair_brief.py": "passes on to the stage router",
    "services/requeue.py": "assigns",
    "services/runs/run_completion.py": "assigns, through record_blocking_issue",
    "services/runs/provider_dispatch_hold.py": "assigns, through record_blocking_issue",
    "services/runs/run_provider_recovery.py": "assigns",
    "services/runs/run_report_settlement.py": "assigns",
    "services/runs/run_rule_check_settlement.py": (
        "passes on: pause_for_person and apply_stage_route, which assign"
    ),
    "services/runs/run_scope_settlement.py": (
        "passes on: block_run_stage and apply_stage_route, which assign"
    ),
    "services/runs/run_service.py": "assigns, through record_blocking_issue",
    "services/runs/run_stage_block.py": "assigns, through record_blocking_issue (block_run_stage)",
    "services/scope_round.py": "assigns",
    "services/subtree_auto_run.py": "assigns",
    "services/tickets/ticket_detail_view.py": "reads it into the detail view; stores nothing",
    "services/tickets/ticket_rollup.py": "assigns",
    "services/tickets/ticket_state_service.py": (
        "assigns: derive's note holding a ticket from done, quoting its criteria"
    ),
    "services/unasked_awaits.py": "assigns",
    "services/unrun_gate_resume.py": "assigns: clears it as a parked gate is re-run",
    "services/workflow_routing.py": "assigns",
    "services/workflow_service.py": "assigns",
    "services/workflow_state.py": "reads it into the derivation; stores nothing",
}

_FIELD = "blocking_issues"


def _writes_the_field(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, _ASSIGN_NODES):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Attribute) and t.attr == _FIELD for t in targets):
                return True
        if isinstance(node, ast.Call) and any(kw.arg == _FIELD for kw in node.keywords):
            return True
    return False


def _sources_naming_the_field() -> dict[str, Path]:
    return {
        path.relative_to(PACKAGE).as_posix(): path
        for path in sorted(PACKAGE.rglob("*.py"))
        if _FIELD in path.read_text(encoding="utf-8")
    }


@pytest.mark.usefixtures("package_trees")
def test_the_writer_census_covers_every_module_that_writes_the_field():
    discovered = {
        relative
        for relative, path in _sources_naming_the_field().items()
        if _writes_the_field(parse_path(path))
    }

    unlisted = sorted(discovered - set(BLOCKING_ISSUES_WRITERS))
    assert not unlisted, (
        "These modules write blocking_issues and are not in BLOCKING_ISSUES_WRITERS: "
        f"{unlisted}. The guard is a mapper listener, so an ORM write is already "
        "stripped of escape codes; add the module and say how it writes."
    )
    gone = sorted(set(BLOCKING_ISSUES_WRITERS) - discovered)
    assert not gone, f"BLOCKING_ISSUES_WRITERS names modules that no longer write it: {gone}"


#: A write the mapper listener never sees: raw SQL naming the column in an
#: UPDATE or INSERT on tickets, or a bulk `update(...).values(blocking_issues=…)`.
_BYPASSES = (
    re.compile(
        r"(?is)\b(?:update\s+tickets|insert\s+into\s+tickets)\b.{0,600}?\bblocking_issues\b"
    ),
    re.compile(r"(?s)\.values\([^)]*\bblocking_issues\b"),
)


def test_no_module_writes_the_field_past_the_orm():
    """The ceiling the guard names, held at zero: a raw or bulk write would store
    escape codes the listener never saw."""
    bypassing = sorted(
        relative
        for relative, path in _sources_naming_the_field().items()
        if any(pattern.search(path.read_text(encoding="utf-8")) for pattern in _BYPASSES)
    )

    assert not bypassing, (
        f"These modules write blocking_issues past the ORM: {bypassing}. Route the write "
        "through the session, or strip it with core.terminal_text.strip_ansi first."
    )
