"""Bulk ticket import orchestration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import cast

from loregarden.models.domain import (
    Ticket,
    TicketDependency,
    TicketImportItem,
    TicketImportPreviewResponse,
    TicketImportResult,
    WorkItemType,
    Workspace,
)
from loregarden.services.hierarchy_service import validate_parent_assignment
from loregarden.services.tickets.ticket_import import (
    ImportSource,
    batch_external_ids,
    enrich_import_preview,
    fold_ref,
    parse_import_files,
    should_show_import_preview,
)
from loregarden.services.tickets.ticket_import_report import ImportFileReport
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import Session, select


def _index_spellings(external_to_id: dict[str, str], ticket: Ticket) -> None:
    """Make ``ticket`` findable by every id it answers to.

    A `parent_external_id` in an import file names the id that file knows, which
    is the ref the ticket was created under — and that lands in
    `legacy_external_id`, not `external_id`.

    Keyed by the folded spelling as well as the written one: `create_ticket`
    lower-cases a supplied id, so a dependency ref arriving as its file wrote
    it (`TC-1.2`) must still find the row (X2).
    """
    for spelling in (ticket.external_id, ticket.legacy_external_id):
        if spelling:
            external_to_id[spelling] = ticket.id
            external_to_id[fold_ref(spelling)] = ticket.id


def _record_provenance(source_path: str) -> Callable[[Ticket], None]:
    """Write the file a ticket was imported from, before its first commit.

    A factory, not a closure over the loop variable: capturing `item` late
    writes the last file's path onto every row, which a non-emptiness check on
    `source_ref` passes.
    """

    def write(ticket: Ticket) -> None:
        ticket.source_ref = source_path

    return write


def _import_sort_key(item: TicketImportItem) -> tuple[int, str, str]:
    order = {
        WorkItemType.INITIATIVE: 0,
        WorkItemType.MILESTONE: 1,
        WorkItemType.FEATURE: 2,
        WorkItemType.CAPABILITY: 3,
        WorkItemType.TASK: 4,
        WorkItemType.BUG: 4,
    }
    return (order.get(item.work_item_type, 99), item.source_label, item.title)


#: Sentinel from ``_resolve_parent_id`` — parent link is illegal; do not create.
_PARENT_REJECTED = object()


class _DependencyOutcome(Enum):
    """What `_resolve_dependencies` decided, carried on its own result.

    A named outcome rather than a sentinel object the caller type-checks: the
    three answers are the tri-state `_resolve_parent_id` describes in prose,
    and the dependent's fate turns on which one it is.
    """

    #: Every ref is answered; the prerequisites are ready to hand to create.
    READY = "ready"
    #: A still-pending item of this batch can satisfy a ref — try again later.
    DEFER = "defer"
    #: A prerequisite this batch named was not created, so the dependent must
    #: not land edge-less. Distinct from an `outside_workspace` ref, which
    #: blocks nothing.
    REJECTED = "rejected"


@dataclass
class _ImportRun:
    """Everything one `import_tickets` call carries across its rounds.

    A record rather than nine keyword arguments threaded through every round:
    the convergence loop mutates all of it, and a signature that long is read
    positionally at the call site.
    """

    #: Every id any item of this batch will answer to, folded.
    batch_ids: set[str]
    #: The subset of `batch_ids` not yet settled — created or refused. A ref
    #: only defers while a still-pending item could satisfy it, so the loop
    #: cannot spin on a ref nothing will ever supply.
    pending_ids: set[str]
    report: ImportFileReport
    external_to_id: dict[str, str] = field(default_factory=dict)
    created_ids: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def settle(self, item: TicketImportItem) -> None:
        self.pending_ids.discard(fold_ref(item.external_id))

    def fail(self, item: TicketImportItem, reason: str) -> None:
        label = item.source_label or item.title
        self.errors.append(f"{label}: {reason}")
        self.report.record_failure(item, reason)
        self.settle(item)


@dataclass
class _ResolvedDependencies:
    """What one item's `## Dependencies` lines resolved to.

    `unresolved` is one entry per LINE naming something this workspace does not
    hold — never an error (R8): `api/tickets.py` turns any error into HTTP 400
    for the whole batch, so 42 foreign markers as errors makes the criterion
    unsatisfiable.
    """

    outcome: _DependencyOutcome = _DependencyOutcome.READY
    prerequisites: list[Ticket] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)


class TicketImportService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def _workspace_ref_index(self, workspace_id: str) -> dict[str, str]:
        """Every id the workspace's existing tickets answer to, folded."""
        index: dict[str, str] = {}
        rows = self.session.exec(select(Ticket).where(Ticket.workspace_id == workspace_id)).all()
        for ticket in rows:
            _index_spellings(index, ticket)
        return index

    def preview(
        self,
        *,
        workspace_slug: str,
        files: list[ImportSource],
        mode: str = "smart",
    ) -> TicketImportPreviewResponse:
        ws = self.session.exec(select(Workspace).where(Workspace.slug == workspace_slug)).first()
        if not ws:
            error_response_data = {
                "tickets": [],
                "errors": [f"Workspace not found: {workspace_slug}"],
                "warnings": [],
                "total": 0,
                "by_type": {},
                "formats": [],
                "show_preview": False,
                "mode": mode,
            }
            if mode == "smart":
                error_response_data["studio_context"] = {"imported_tickets": []}
            return TicketImportPreviewResponse(**error_response_data)

        parsed = parse_import_files(files)
        enriched = enrich_import_preview(
            parsed.tickets,
            workspace_slug=workspace_slug,
            existing_ids=set(self._workspace_ref_index(ws.id)),
        )
        tickets = enriched.tickets

        response_data = {
            "tickets": tickets,
            "errors": parsed.errors,
            "warnings": [*parsed.warnings, *enriched.warnings],
            "total": len(tickets),
            "by_type": enriched.by_type,
            "formats": enriched.formats,
            "show_preview": should_show_import_preview(
                total=len(tickets), formats=enriched.formats
            ),
            "mode": mode,
            "dependency_line_count": enriched.dependency_line_count,
            "edge_count": enriched.edge_count,
            "outside_workspace_count": enriched.outside_workspace_count,
        }

        if mode == "smart":
            response_data["studio_context"] = {
                "imported_tickets": [item.model_dump() for item in tickets]
            }

        return TicketImportPreviewResponse(**response_data)

    def import_tickets(
        self,
        *,
        workspace_slug: str,
        tickets: list[TicketImportItem],
        parent_external_id: str = "",
    ) -> TicketImportResult:
        ws = self.session.exec(select(Workspace).where(Workspace.slug == workspace_slug)).first()
        if not ws:
            return TicketImportResult(
                created_count=0, ticket_ids=[], errors=[f"Workspace not found: {workspace_slug}"]
            )

        items = [_with_batch_parent(item, parent_external_id) for item in tickets]
        batch_ids = batch_external_ids(items)
        run = _ImportRun(
            batch_ids=batch_ids,
            pending_ids=set(batch_ids),
            report=ImportFileReport(items),
            external_to_id=self._workspace_ref_index(ws.id),
        )

        svc = TicketService(self.session)
        pending = sorted(items, key=_import_sort_key)

        for _ in range(len(pending) + 1):
            if not pending:
                break
            next_pending, progress = self._import_round(
                svc=svc,
                workspace_slug=workspace_slug,
                workspace_id=ws.id,
                pending=pending,
                run=run,
            )

            if not progress:
                for item in next_pending:
                    run.fail(item, self._no_progress_reason(item, run))
                break
            pending = next_pending

        return TicketImportResult(
            created_count=len(run.created_ids),
            ticket_ids=run.created_ids,
            errors=run.errors,
            edges_created=run.report.edges_created,
            unresolved_refs=run.report.unresolved_refs(),
            source_files=run.report.source_files(),
        )

    def _no_progress_reason(self, item: TicketImportItem, run: _ImportRun) -> str:
        """Why this item never got created, naming dependencies as well as parents.

        Both halves of a cycle have a perfectly good parent; what they cannot
        resolve is each other, and "could not resolve parent work item" reports
        a cause the operator cannot act on.
        """
        waiting = [
            dep.ref
            for dep in item.depends_on
            if fold_ref(dep.ref) not in run.external_to_id and fold_ref(dep.ref) in run.batch_ids
        ]
        if waiting:
            return f"could not resolve dependencies: {', '.join(waiting)}"
        return "could not resolve parent work item"

    def _import_round(
        self,
        *,
        svc: TicketService,
        workspace_slug: str,
        workspace_id: str,
        pending: list[TicketImportItem],
        run: _ImportRun,
    ) -> tuple[list[TicketImportItem], bool]:
        """Create every item whose parent and prerequisites resolve this round.

        Returns the items still waiting on something a still-pending item can
        supply, and whether anything was created — no progress means nothing
        new can enter the index, so the caller stops.
        """
        next_pending: list[TicketImportItem] = []
        created_before = len(run.created_ids)

        for item in pending:
            parent_id = self._resolve_parent_id(
                item,
                workspace_id=workspace_id,
                external_to_id=run.external_to_id,
                errors=run.errors,
            )
            if parent_id is False:
                next_pending.append(item)
                continue
            if parent_id is _PARENT_REJECTED:
                run.report.record_failure(item, "the parent work item could not be resolved")
                run.settle(item)
                continue

            resolved = self._resolve_dependencies(item, run=run)
            if resolved.outcome is _DependencyOutcome.DEFER:
                next_pending.append(item)
                continue
            if resolved.outcome is _DependencyOutcome.REJECTED:
                continue

            self._create_one(
                item,
                svc=svc,
                workspace_slug=workspace_slug,
                # The two sentinels are settled above, so what is left is the
                # parent's id or no parent at all.
                parent_id=cast("str | None", parent_id),
                resolved=resolved,
                run=run,
            )

        # Progress is "something was created", which is what lets a deferred
        # item resolve next round: nothing new in the index, nothing to retry.
        return next_pending, len(run.created_ids) > created_before

    def _create_one(
        self,
        item: TicketImportItem,
        *,
        svc: TicketService,
        workspace_slug: str,
        parent_id: str | None,
        resolved: _ResolvedDependencies,
        run: _ImportRun,
    ) -> None:
        """Create one item with its edges, and record what the file became."""
        try:
            created = svc.create_ticket(
                workspace_slug=(
                    None if item.work_item_type == WorkItemType.INITIATIVE else workspace_slug
                ),
                title=item.title,
                work_item_type=item.work_item_type,
                parent_ticket_id=parent_id,
                description=item.description,
                acceptance_criteria=item.acceptance_criteria,
                priority=item.priority,
                milestone=item.milestone,
                external_id=item.external_id,
                depends_on=resolved.prerequisites,
                on_insert=_record_provenance(item.source_path),
            )
        except ValueError as exc:
            # Recorded on the result, not swallowed: `run.fail` puts the
            # refusal in `errors` and marks the source file incomplete, which
            # is what `api/tickets.py` turns into a 400 for the batch.
            run.fail(item, str(exc))
            return

        run.created_ids.append(created.id)
        _index_spellings(run.external_to_id, created)
        run.settle(item)
        run.report.record_created(item, ticket_id=created.id, external_id=created.external_id)
        run.report.record_edges(
            item,
            written=self._stored_edge_count(created.id, resolved.prerequisites),
            expected=len(resolved.prerequisites),
        )
        run.report.record_unresolved(item, resolved.unresolved)

    def _stored_edge_count(self, ticket_id: str, prerequisites: list[Ticket]) -> int:
        """How many edges the database actually holds for this ticket.

        Read back rather than assumed: `add_dependency` runs after the ticket's
        commit, so reported and stored are two answers to one question and the
        result must carry the stored one (X3).
        """
        if not prerequisites:
            return 0
        wanted = {prerequisite.id for prerequisite in prerequisites}
        rows = self.session.exec(
            select(TicketDependency).where(TicketDependency.ticket_id == ticket_id)
        ).all()
        return len({row.depends_on_ticket_id for row in rows if row.depends_on_ticket_id in wanted})

    def _resolve_dependencies(
        self,
        item: TicketImportItem,
        *,
        run: _ImportRun,
    ) -> _ResolvedDependencies:
        """Mirror `_resolve_parent_id`'s tri-state over the dependency refs.

        Resolved prerequisites are handed to `create_ticket(depends_on=…)`, the
        one writer of an import's edges, and are PRE-VALIDATED here: a
        prerequisite this batch named but could not create must not leave a
        committed dependent with no edge (X3).
        """
        resolved = _ResolvedDependencies()
        seen: set[str] = set()
        for dep in item.depends_on:
            folded = fold_ref(dep.ref)
            if not folded:
                continue
            ticket_id = run.external_to_id.get(folded)
            if ticket_id:
                prerequisite = self.session.get(Ticket, ticket_id)
                if prerequisite is None:
                    run.fail(item, f"prerequisite {dep.ref} is no longer in the workspace")
                    return _ResolvedDependencies(outcome=_DependencyOutcome.REJECTED)
                # One relation, one row, however many lines name it.
                if prerequisite.id not in seen:
                    seen.add(prerequisite.id)
                    resolved.prerequisites.append(prerequisite)
                continue
            if folded in run.pending_ids:
                return _ResolvedDependencies(outcome=_DependencyOutcome.DEFER)
            if folded in run.batch_ids:
                run.fail(item, f"prerequisite {dep.ref} was not created")
                return _ResolvedDependencies(outcome=_DependencyOutcome.REJECTED)
            # Nothing here answers to it, and nothing in this batch will:
            # kept verbatim in the description, counted, and listed (R8).
            resolved.unresolved.append(dep.ref)
        return resolved

    def _resolve_parent_id(
        self,
        item: TicketImportItem,
        *,
        workspace_id: str,
        external_to_id: dict[str, str],
        errors: list[str],
    ) -> str | None | bool | object:
        parent: Ticket | None = None

        if item.parent_ticket_id:
            parent = self.session.get(Ticket, item.parent_ticket_id)
            if not parent:
                label = item.source_label or item.title
                errors.append(f"{label}: parent_ticket_id not found in workspace")
                return _PARENT_REJECTED
            # Null-workspace INITIATIVE parents may own a workspace-bound child.
            if parent.workspace_id is not None and parent.workspace_id != workspace_id:
                label = item.source_label or item.title
                errors.append(f"{label}: parent_ticket_id not found in workspace")
                return _PARENT_REJECTED
        elif item.parent_external_id:
            resolved = external_to_id.get(item.parent_external_id)
            if not resolved:
                return False
            parent = self.session.get(Ticket, resolved)
            if not parent:
                label = item.source_label or item.title
                errors.append(f"{label}: parent_external_id not found in workspace")
                return _PARENT_REJECTED
            if parent.workspace_id is not None and parent.workspace_id != workspace_id:
                label = item.source_label or item.title
                errors.append(f"{label}: parent_external_id not found in workspace")
                return _PARENT_REJECTED

        parent_type = parent.work_item_type if parent is not None else None
        try:
            validate_parent_assignment(item.work_item_type, parent_type)
        except ValueError as exc:
            label = item.source_label or item.title
            errors.append(f"{label}: {exc}")
            return _PARENT_REJECTED

        return parent.id if parent is not None else None


def _with_batch_parent(item: TicketImportItem, parent_external_id: str) -> TicketImportItem:
    """Apply the batch-level parent as a DEFAULT, never an override (R7).

    An item that names its own parent keeps it: the per-card parent an operator
    chose in the confirm modal must not be silently discarded for the batch.
    """
    default = parent_external_id.strip()
    if not default or item.parent_ticket_id or item.parent_external_id.strip():
        return item
    return item.model_copy(update={"parent_external_id": default})
