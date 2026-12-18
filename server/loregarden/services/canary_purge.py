"""A passing canary leaves no ticket behind: its checkout, its branches and its rows go.

Three steps, in an order that never strands anything:

1. **The checkouts.** Each canary ticket's active worktree goes through
   `retire_worktree`, the one removal gate, with the canary's premise set
   (`worktree_lifecycle.canary_keep_reason`): a live claimant still holds it,
   but not the receipt, since a canary's work never lands by design
   (`canary_guard`) and that gate would keep every one of them.
2. **The branches.** The tickets' own branches and the root's integration
   branch, through `branch_triage_service.delete_branch` with ``force`` (the
   commits are throwaway, and that function records an integration branch's
   removal in the branch-move ledger).
3. **The rows.** Every row that names the tickets, found by walking the schema's
   own foreign keys (`purge_ticket_rows`). `TicketService.delete_ticket` keeps
   a hand list of owned tables, and a ticket that ran a whole workflow has rows
   in a dozen tables that list does not name (worktrees, leases, criteria,
   claims), so it would refuse on the first foreign key it missed.

A step that fails stops the purge before the rows go: deleting the ticket while
its checkout is still on disk would orphan the checkout with no row naming it.
The failure is returned (`PurgeOutcome`), recorded on the canary row, and the
next reconciliation pass tries again.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass

from loregarden.db.session import driver_transaction_open
from loregarden.models.domain import (
    AgentRun,
    Ticket,
    Workspace,
    WorkspaceCanaryRun,
)
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.branch_triage_service import delete_branch
from loregarden.services.friction.orphans import drop_loops_without_evidence
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.target_branch import integration_branch_for
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.worktree_lifecycle import canary_keep_reason, retire_worktree
from loregarden.services.worktree_service import WorktreeService
from sqlalchemy import Column, ColumnClause, Integer, Table, literal_column, text, update
from sqlalchemy import delete as sql_delete
from sqlalchemy import select as sql_select
from sqlmodel import Session, SQLModel, col, select

#: Bound parameters per statement, well under SQLite's variable limit.
_CHUNK = 500
_TICKETS = "tickets"
_EVIDENCE = "friction_evidence"
#: SQLite's implicit row id: one identity for every table, whatever its key.
_ROWID: ColumnClause[int] = literal_column("rowid", Integer)


@dataclass(frozen=True)
class PurgeOutcome:
    ok: bool
    #: Why it did not finish; empty when it did.
    detail: str = ""


def canary_tickets(session: Session, run: WorkspaceCanaryRun) -> list[Ticket]:
    """The canary's tickets: its root and everything under it, or the feature alone."""
    seeds = [tid for tid in (run.canary_root_ticket_id, run.canary_ticket_id) if tid]
    found: dict[str, Ticket] = {}
    frontier = [t for t in (session.get(Ticket, tid) for tid in seeds) if t is not None]
    while frontier:
        for ticket in frontier:
            found[ticket.id] = ticket
        frontier = [
            child
            for child in session.exec(
                select(Ticket).where(
                    col(Ticket.parent_ticket_id).in_([t.id for t in frontier]),
                )
            ).all()
            if child.id not in found
        ]
    return list(found.values())


def _live_runs(session: Session, ticket_ids: list[str]) -> int:
    return len(
        session.exec(
            select(AgentRun.id).where(
                col(AgentRun.ticket_id).in_(ticket_ids),
                col(AgentRun.status).in_(UNFINISHED_RUN_STATUSES),
            )
        ).all()
    )


def _remove_checkouts(session: Session, repo_root: str, tickets: list[Ticket]) -> list[str]:
    service = WorktreeService(session, repo_path=repo_root)
    errors: list[str] = []
    for ticket in tickets:
        worktree = service.active_worktree_for_ticket(ticket.id)
        if worktree is None:
            continue
        retired = retire_worktree(session, service, worktree, keep_reason=canary_keep_reason)
        if retired.refusal is not None:
            errors.append(
                f"checkout {worktree.worktree_path} was not removed: "
                f"{retired.refusal.value} ({retired.detail})"
            )
    # A released checkout is still in `git worktree list` until pruned, and
    # `delete_branch` refuses a branch any listed worktree has checked out.
    pruned = run_git(["worktree", "prune"], cwd=repo_root, capture_output=True, text=True)
    if pruned.returncode != 0:
        errors.append(f"git worktree prune failed: {(pruned.stderr or '').strip()}")
    return errors


def _branches(root: Ticket | None, tickets: list[Ticket]) -> list[str]:
    names = [resolve_ticket_branch(ticket) for ticket in tickets]
    if root is not None:
        names.append(integration_branch_for(root))
    return list(dict.fromkeys(name for name in names if name))


def _remove_branches(
    session: Session, workspace: Workspace, root: Ticket | None, tickets: list[Ticket]
) -> list[str]:
    errors: list[str] = []
    for branch in _branches(root, tickets):
        try:
            deletion = delete_branch(session, workspace, branch, force=True)
        except ValueError as exc:
            errors.append(f"branch {branch} was not deleted: {exc}")
            continue
        if deletion.reason:
            errors.append(f"branch {branch} was not deleted: {deletion.reason} {deletion.detail}")
    return errors


def purge_canary(session: Session, run: WorkspaceCanaryRun) -> PurgeOutcome:
    """Remove a passed canary's checkouts, branches and ticket rows."""
    workspace = session.get(Workspace, run.workspace_id)
    if workspace is None:
        return PurgeOutcome(False, f"workspace {run.workspace_id} no longer exists")
    tickets = canary_tickets(session, run)
    if not tickets:
        return PurgeOutcome(True)
    ids = [ticket.id for ticket in tickets]
    live = _live_runs(session, ids)
    if live:
        return PurgeOutcome(False, f"{live} run(s) on the canary are still live")
    root = session.get(Ticket, run.canary_root_ticket_id) if run.canary_root_ticket_id else None
    repo_root = resolve_workspace_root(workspace)
    errors = _remove_checkouts(session, str(repo_root), tickets)
    if not errors:
        errors = _remove_branches(session, workspace, root, tickets)
    if errors:
        return PurgeOutcome(False, "; ".join(errors))
    purge_ticket_rows(session, ids)
    return PurgeOutcome(True)


# ---- rows ----------------------------------------------------------------


def _references() -> dict[str, list[tuple[Table, Column, Column]]]:
    """Referenced table name -> (referencing table, its column, the column it names)."""
    refs: dict[str, list[tuple[Table, Column, Column]]] = defaultdict(list)
    for table in SQLModel.metadata.sorted_tables:
        for fk in table.foreign_keys:
            refs[fk.column.table.name].append((table, fk.parent, fk.column))
    return refs


def _chunks(values: Iterable, size: int = _CHUNK) -> Iterable[list]:
    batch: list = []
    for value in values:
        batch.append(value)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


def _values(session: Session, table: Table, column: Column, rowids: set[int]) -> set:
    found: set = set()
    for batch in _chunks(rowids):
        found.update(
            session.connection()
            .execute(sql_select(table.c[column.name]).where(_ROWID.in_(batch)))
            .scalars()
        )
    found.discard(None)
    return found


def _rowids(session: Session, table: Table, column: Column, values: set) -> set[int]:
    found: set[int] = set()
    for batch in _chunks(values):
        found.update(
            session.connection()
            .execute(sql_select(_ROWID).select_from(table).where(table.c[column.name].in_(batch)))
            .scalars()
        )
    return found


@dataclass
class _Plan:
    deletes: dict[str, set[int]]
    #: (table, column, values): references to null out instead of deleting.
    nulls: list[tuple[Table, Column, set]]


def _plan(session: Session, ticket_ids: list[str]) -> _Plan:
    """Every row to delete, and every reference to clear, for ``ticket_ids``.

    - A row naming a canary ticket in its ``ticket_id`` is the ticket's own:
      deleted. `TicketService.delete_ticket` draws the same line.
    - A row naming a deleted row through a NOT NULL column cannot outlive it: deleted.
    - A row naming one through any other nullable column is somebody else's (a
      lane's ``current_run_id``, a chat's ``feature_ticket_id``, a survey's
      ``carrier_ticket_id``): the reference is cleared.
    - Another *ticket* is never deleted: a ticket filed from a canary run keeps
      its row with the reference cleared, and a NOT NULL one refuses the purge.
    """
    refs = _references()
    tickets = SQLModel.metadata.tables[_TICKETS]
    plan = _Plan(deletes=defaultdict(set), nulls=[])
    queue: deque[tuple[Table, set[int]]] = deque(
        [(tickets, _rowids(session, tickets, tickets.c.id, set(ticket_ids)))]
    )
    while queue:
        table, rowids = queue.popleft()
        new = rowids - plan.deletes[table.name]
        if not new:
            continue
        plan.deletes[table.name] |= new
        for child, column, referenced in refs[table.name]:
            values = _values(session, table, referenced, new)
            if not values:
                continue
            if child.name == _TICKETS:
                if not column.nullable:
                    raise ValueError(
                        f"tickets.{column.name} names a canary row and cannot be cleared"
                    )
                plan.nulls.append((child, column, values))
            elif not column.nullable or (table.name == _TICKETS and column.name == "ticket_id"):
                queue.append((child, _rowids(session, child, column, values)))
            else:
                plan.nulls.append((child, column, values))
    return plan


def purge_ticket_rows(session: Session, ticket_ids: list[str]) -> None:
    """Delete ``ticket_ids`` and every row the schema says belongs to them, atomically.

    Foreign keys are deferred to the commit (``PRAGMA defer_foreign_keys``, which
    SQLite resets at every commit or rollback), so the delete order inside the
    transaction does not matter and a row the plan missed fails the commit
    instead of being left dangling. Raises on that failure, rolled back.
    """
    if not ticket_ids:
        return
    session.flush()
    try:
        connection = session.connection()
        # pysqlite opens its transaction lazily, at the first DML, and the pragma
        # only lasts as long as the transaction it is set in: set outside one, it
        # is gone before the first DELETE.
        if not driver_transaction_open(connection):
            connection.exec_driver_sql("BEGIN")
        connection.execute(text("PRAGMA defer_foreign_keys = ON"))
        plan = _plan(session, ticket_ids)
        deleted = plan.deletes
        tickets = SQLModel.metadata.tables[_TICKETS]
        doomed_tickets = deleted.get(_TICKETS, set())
        for table, column, values in plan.nulls:
            for batch in _chunks(values):
                statement = update(table).where(table.c[column.name].in_(batch))
                if table is tickets:
                    statement = statement.where(_ROWID.not_in(list(doomed_tickets)))
                session.connection().execute(statement.values({column.name: None}))
        # A friction loop names no ticket, so the walk never reaches it: drop the
        # loops whose evidence this purge empties, or they outlive every filing.
        evidence = SQLModel.metadata.tables[_EVIDENCE]
        emptied_loops = _values(
            session, evidence, evidence.c.loop_id, deleted.get(_EVIDENCE, set())
        )
        for name, rowids in deleted.items():
            table = SQLModel.metadata.tables[name]
            for batch in _chunks(rowids):
                session.connection().execute(sql_delete(table).where(_ROWID.in_(batch)))
        drop_loops_without_evidence(session, emptied_loops)
        session.commit()
    except Exception:
        session.rollback()
        raise
    session.expire_all()
