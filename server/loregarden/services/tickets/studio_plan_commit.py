"""Commit a Ticket Studio plan draft: cross-workspace, edged, and resumable.

``commit_session`` used to create every item with the session's own workspace
slug and write no dependency, relation or document at all. A plan decomposed
from a brief is none of those things: its items live in four workspaces, it
carries 236 edges (33 of them onto tickets that predate the plan), and it
records a planning-document index.

Two properties decide the shape of everything here.

**Nothing before, exactly the plan after.** Every edge target is resolved before
a single row is created. A resolver that raises at item 60 of 129 leaves 59 real
tickets and a DRAFT session — a half-plan is worse than no plan, because the
retry duplicates it (R2/R3). So the refusals all happen up front, together, and
a draft carrying one creates nothing.

**A ledger, not a transaction.** ``TicketService.create_ticket`` commits per
ticket under ``_create_ticket_lock``, and making the whole commit transactional
is far outside this ticket. The answer is a ``ref → created external_id`` ledger
persisted as each item and each edge lands, in that item's own transaction: an
interrupted commit can be re-run, creates nothing twice, and skips what the
ledger already holds. Because each write is its own commit, a concurrent
``GET /sessions/{id}`` sees committed progress — which is what the literal counts
in UI-STATE-INFLIGHT and UI-STATE-ERROR are read from (PLAN-COMMIT-RESUMABLE c).
The session leaves DRAFT only once the ledger covers every selected item AND
every edge, so a commit that creates all the tickets and then dies on the edges
never reads as committed.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Protocol

from loregarden.models.domain import (
    Ticket,
    TicketStudioCommitResult,
    TicketStudioDraftItem,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.ticket_studio_schemas import TicketStudioPlanDocument
from loregarden.services.artifact_kind_owners import WRITER_OWNED_KINDS
from loregarden.services.draft_hierarchy import topo_sort_draft_items
from loregarden.services.integration_review import ensure_reviews_for_tickets
from loregarden.services.tickets.studio_plan_edges import find_edge_violations
from loregarden.services.tickets.ticket_dependencies import (
    TicketDependencyService,
    load_wait_graph,
    resolve_prerequisites,
)
from loregarden.services.tickets.ticket_documents import (
    DEFAULT_DOCUMENT_KIND,
    MAX_DOCUMENT_CHARS,
    write_document,
)
from loregarden.services.tickets.ticket_relations import TicketRelationService
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.workflow_service import WorkflowService
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlmodel import Session, select

#: The ledger key for the milestone a parentless non-milestone root is given. It
#: is not a draft ref, so it cannot collide with one, and a resume must skip it
#: like any other created row.
SYNTHETIC_MILESTONE_KEY = "__synthetic_root_milestone__"

#: Who the plan's edges and documents are recorded as having been written by,
#: unless the caller names itself.
COMMITTED_BY = "ticket-studio"


class PlanRow(Protocol):
    """The row a plan is committed from: a Ticket Studio session or a chat's ticket plan.

    Only what the commit reads and the ledger it writes. Leaving DRAFT is the
    caller's, because each row says "committed" in its own words.
    """

    id: str
    title: str
    brief: str
    parent_ticket_id: str | None
    commit_ledger_json: str
    updated_at: datetime


_DEPENDS_ON = "depends_on"
_RELATED_TO = "related_to"


def _document_row_body(document: TicketStudioPlanDocument) -> str:
    """The body the document row WOULD carry, asked once for both callers.

    `write_documents` passes `summary or title` and `write_document` refuses a
    body that is blank after `strip()`. The pre-commit mirror has to ask its
    refusals on this exact expression or the two drift: a summary of `"   "` is
    truthy, so the title fallback never applies and the mirror read a body the
    writer never sees (lg-carry-product-3342).
    """
    return document.summary or document.title


class CommitLedger(BaseModel):
    """``ref → created external_id`` plus the edges landed, and both denominators.

    A model rather than a hand-checked dict, so one `model_validate` answers every
    question about a stored column this file has to read back on each panel poll.
    Readers take it as a plain dict (`commit_ledger` on the session view), which is
    what the client's `TicketStudioCommitLedger` is typed as.
    """

    model_config = ConfigDict(extra="ignore")

    #: Draft ref → the external id the commit created for it.
    items: dict[str, str] = Field(default_factory=dict)
    #: Edge keys already written; see `_edge_key`.
    edges: list[str] = Field(default_factory=list)
    #: `doc:{ref}` for each index entry already recorded, so a resume does not
    #: write a second version of a document the first pass landed.
    documents: list[str] = Field(default_factory=list)
    total_items: int = 0
    total_edges: int = 0


def empty_ledger() -> dict:
    """The shape every reader expects, including before a commit starts.

    Absent is not the same as empty: the panel reads counts off this on every
    poll, so a session that has never been committed answers with zeros rather
    than with nothing.
    """
    return CommitLedger().model_dump()


def load_ledger(session_row: PlanRow) -> dict:
    """The stored ledger, defaulting every key a reader needs.

    Tolerant of a blank or corrupt column on purpose: every session row written
    before this change carries ``""`` there, and this read is on the studio
    panel's poll — a raise here takes the whole panel down, not one session.
    """
    try:
        return CommitLedger.model_validate_json(session_row.commit_ledger_json or "{}").model_dump()
    except ValidationError:
        # silent-ok: a row written before this column existed carries "" or junk;
        # "no commit has run" is the honest reading of it, and the next commit
        # overwrites it wholesale.
        return empty_ledger()


def _edge_key(field: str, ref: str, target: str) -> str:
    return f"{field}:{ref}->{target}"


def _plan_edges(items: list[TicketStudioDraftItem]) -> list[tuple[str, str, str]]:
    """(field, waiter ref, target) for every edge the selected draft carries, once.

    Deduplicated per (field, ref, target) so a draft repeating one edge does not
    make ``total_edges`` a figure ``len(edges)`` can never reach — which would
    leave the session gated on "the ledger covers every edge" forever.
    """
    seen: set[tuple[str, str, str]] = set()
    edges: list[tuple[str, str, str]] = []
    for item in items:
        for field, targets in ((_DEPENDS_ON, item.depends_on), (_RELATED_TO, item.related_to)):
            for raw in targets:
                target = raw.strip()
                if not target:
                    continue
                entry = (field, item.ref, target)
                if entry in seen:
                    continue
                seen.add(entry)
                edges.append(entry)
    return edges


class PlanCommit:
    """One commit (or resume) of one session's plan draft.

    Holds the session, the ledger and the ref → ticket id map that the item pass
    builds and the edge pass reads. Built per call; nothing here outlives it.
    """

    def __init__(
        self,
        session: Session,
        session_row: PlanRow,
        *,
        home_workspace: Workspace,
        parent_ticket: Ticket | None,
        selected: list[TicketStudioDraftItem],
        full_draft: list[TicketStudioDraftItem],
        plan_workspaces: list[str],
        documents: list[TicketStudioPlanDocument],
        committed_by: str = COMMITTED_BY,
    ) -> None:
        self.session = session
        self.row = session_row
        self.workspace = home_workspace
        self.parent_ticket = parent_ticket
        self.selected = selected
        self.full_draft = full_draft
        self.plan_workspaces = plan_workspaces
        self.documents = documents
        self.committed_by = committed_by
        self.tickets = TicketService(session)
        self.ledger = load_ledger(session_row)
        self.ref_to_id: dict[str, str] = {}
        self.created_ids: list[str] = []
        self.breakdown: dict[str, int] = {}
        self.root_ticket_id: str | None = session_row.parent_ticket_id
        self._external_targets: dict[str, Ticket] = {}

    # --- refusals, all of them before anything is created ---------------------

    def refuse_invalid_draft(self) -> None:
        """Every violation this commit can see, at once, before anything is created.

        `find_edge_violations` is the pure, draft-only half. The rest need the
        database or the session, and each one of them used to surface only once
        the write it governs was reached -- which is the half-landed state
        PLAN-COMMIT-RESUMABLE (a) exists to make impossible, not a lesser
        version of it.
        """
        violations = self.violations()
        if violations:
            raise ValueError(
                "This plan cannot be committed until these are fixed:\n"
                + "\n".join(f"- {violation}" for violation in violations)
            )

    def violations(self) -> list[str]:
        """What `refuse_invalid_draft` refuses, as a list, for a caller that reports it."""
        violations = find_edge_violations(self.selected, known_workspace_slugs=self.plan_workspaces)
        violations.extend(self._unselected_edge_targets())
        violations.extend(self._cross_workspace_parent_links())
        violations.extend(self._unresolvable_workspaces())
        violations.extend(self._document_violations())
        return violations

    def _unselected_edge_targets(self) -> list[str]:
        """Edges pointing at a draft item the operator did not select.

        Dropping the edge loses something that was approved; creating the item
        creates a ticket nobody approved. Refusing is the only honest third
        option, and it is cheap to fix — select the item or drop the edge.
        """
        selected_refs = {item.ref for item in self.selected}
        unselected = {item.ref for item in self.full_draft if item.ref not in selected_refs}
        return [
            f"{ref}: {field} names '{target}', a draft item that is not selected for this commit"
            for field, ref, target in _plan_edges(self.selected)
            if target in unselected
        ]

    def _cross_workspace_parent_links(self) -> list[str]:
        """Items whose workspace disagrees with their parent's.

        `ticket_service._validated_parent` allows no cross-workspace parent link
        (an initiative, which binds to no workspace, is the one exception), so a
        draft carrying one dies PART WAY through creating the plan — measured on a
        real run: ten rows existed before the refusal. PLAN-COMMIT-RESUMABLE (a)
        wants it reported here instead, with every other violation, while nothing
        has been created. The plan's own shape is the fix: a milestone's children
        stay in its workspace, and work in another workspace goes under that
        workspace's own milestone, linked by an edge.
        """
        by_ref = {item.ref: item for item in self.selected}
        violations: list[str] = []
        for item in self.selected:
            parent = by_ref.get(item.parent_ref or "")
            if parent is None or parent.work_item_type == WorkItemType.INITIATIVE:
                continue
            if item.work_item_type == WorkItemType.INITIATIVE:
                continue
            here = self._workspace_slug_for(item)
            there = self._workspace_slug_for(parent)
            if here != there:
                violations.append(
                    f"{item.ref}: lands in '{here}' but its parent {parent.ref} lands in "
                    f"'{there}'; a parent link may not cross a workspace — put it under "
                    f"a milestone in '{here}' and link the two with an edge instead"
                )
        return violations

    def _unresolvable_workspaces(self) -> list[str]:
        """Plan workspaces that name no row in this database.

        `plan_workspaces` is validated when it is SET, not at commit time, and
        `find_edge_violations` only checks an item's slug against that stored
        set -- so a workspace deleted or renamed between the two makes
        `TicketService.create_ticket` raise `UnknownWorkspaceSlug` part way
        through the item pass, from the same cause and with the same half-landed
        result as any other late refusal. Resolved here, once, over the slugs the
        selected items will actually land in.
        """
        wanted = {
            slug for slug in (self._workspace_slug_for(item) for item in self.selected) if slug
        }
        if not wanted:
            return []
        known = {
            row.slug
            for row in self.session.exec(select(Workspace).where(Workspace.slug.in_(wanted))).all()
        }
        return [
            f"workspace '{slug}' is in this plan but names no workspace in this database; "
            "it was removed or renamed after the plan's workspaces were set"
            for slug in sorted(wanted - known)
        ]

    def _document_violations(self) -> list[str]:
        """Index entries `write_document` would refuse, and ones it would not see.

        `kind`, `title`, `summary` and `ticket_ref` all come from the scoper's
        own reply -- `parse_scope_documents` passes the model's strings straight
        through -- and `write_documents` runs AFTER every item and every edge has
        landed. So a reply naming a writer-owned kind ("evidence" is an ordinary
        word for a planning document) created the whole plan and THEN raised:
        `finish` never ran, the session stayed in DRAFT, and every resume raised
        at the same entry, with the surface's document table read-only so the
        operator could not drop it. Each refusal below is `write_document`'s own,
        asked on the value the row WOULD carry (it normalizes its kind before it
        asks, so this does too), plus the one that writer cannot make: a
        `ticket_ref` naming nothing in this commit, which used to be skipped in
        silence and so lost an approved document with no word to anybody.
        """
        selected_refs = {item.ref for item in self.selected}
        violations: list[str] = []
        for document in self.documents:
            label = f"document '{document.ref or document.title or '(unnamed)'}'"
            kind = document.kind.strip() or DEFAULT_DOCUMENT_KIND
            if kind in WRITER_OWNED_KINDS:
                violations.append(
                    f"{label}: kind '{kind}' is owned by {WRITER_OWNED_KINDS[kind]} and is "
                    "refused from a plan; name an ordinary document kind instead"
                )
            if not document.title.strip():
                violations.append(
                    f"{label}: a document needs a title; it is the key later versions are "
                    "filed under"
                )
            body = _document_row_body(document)
            if not body.strip():
                violations.append(
                    f"{label}: a document needs a body; to retire one, write a version saying so"
                )
            if len(body) > MAX_DOCUMENT_CHARS:
                violations.append(
                    f"{label}: its summary is {len(body)} characters and the document limit "
                    f"is {MAX_DOCUMENT_CHARS}; shorten it or split it"
                )
            if document.ticket_ref not in selected_refs:
                violations.append(
                    f"{label}: ticket_ref names '{document.ticket_ref}', which is not an item "
                    "selected for this commit; point it at one, or deselect the document"
                )
        return violations

    def pre_resolve_edge_targets(self) -> None:
        """Resolve every edge target that is not a draft ref, before creating a row.

        ``resolve_prerequisites`` takes a UUID or an external id, which is why it
        is the named resolver: 33 of the reference's 236 edges point at tickets
        that already existed. It raises ``TicketNotFound`` (a ValueError) naming
        the first that resolves to nothing, so the commit refuses here rather
        than at item 60.
        """
        draft_refs = {item.ref for item in self.selected}
        outside = [
            target for _, _, target in _plan_edges(self.selected) if target not in draft_refs
        ]
        for target in dict.fromkeys(outside):
            # One ref at a time so the refusal names the target that failed, not
            # whichever one `resolve_prerequisites` reached first in a batch.
            resolved = resolve_prerequisites(self.session, [target])
            if not resolved:
                raise ValueError(
                    f"Edge target '{target}' names no ticket in this database. Fix it in "
                    "the draft; nothing has been created."
                )
            self._external_targets[target] = resolved[0]

    # --- the ledger -----------------------------------------------------------

    def begin_ledger(self) -> None:
        """Write the denominators before the first create.

        "60 of 129" needs its total while the commit runs, not after it, and the
        in-flight read is taken from another Session — so the totals have to be
        committed, not held in memory.
        """
        self.ledger["total_items"] = len(self.selected) + (
            1 if self._needs_synthetic_milestone() else 0
        )
        self.ledger["total_edges"] = len(_plan_edges(self.selected))
        self._persist_ledger()

    def _persist_ledger(self) -> None:
        self.row.commit_ledger_json = json.dumps(self.ledger)
        self.row.updated_at = datetime.now(timezone.utc)
        self.session.add(self.row)
        self.session.commit()

    def _record_item(self, ref: str, ticket: Ticket) -> None:
        self.ledger["items"][ref] = ticket.external_id
        self._persist_ledger()
        self.ref_to_id[ref] = ticket.id
        self.created_ids.append(ticket.id)
        self.breakdown[ticket.work_item_type.value] = (
            self.breakdown.get(ticket.work_item_type.value, 0) + 1
        )

    def _already_created(self, ref: str) -> Ticket | None:
        """The row a previous pass created for ``ref``, found through the ledger.

        An item in the ledger is skipped even when the operator edited its title
        in between: it exists, and the stale edit is theirs to resolve on the
        real ticket. Re-creating it is the duplicate the ledger exists to prevent.
        """
        external_id = self.ledger["items"].get(ref)
        if not external_id:
            return None
        return self.session.exec(select(Ticket).where(Ticket.external_id == external_id)).first()

    # --- creating the items ----------------------------------------------------

    def _needs_synthetic_milestone(self) -> bool:
        if self.row.parent_ticket_id:
            return False
        return any(
            not item.parent_ref
            and item.work_item_type not in (WorkItemType.MILESTONE, WorkItemType.INITIATIVE)
            for item in self.selected
        )

    def _synthetic_milestone_id(self) -> str:
        """The milestone a parentless non-milestone root hangs off.

        Only milestones and initiatives may be parentless, so a draft rooted on a
        feature needs one. Ledgered like any other created row.
        """
        existing = self._already_created(SYNTHETIC_MILESTONE_KEY)
        if existing:
            self.ref_to_id[SYNTHETIC_MILESTONE_KEY] = existing.id
            return existing.id
        if SYNTHETIC_MILESTONE_KEY in self.ref_to_id:
            return self.ref_to_id[SYNTHETIC_MILESTONE_KEY]
        milestone = self.tickets.create_ticket(
            workspace_slug=self.workspace.slug,
            title=self.row.title or "Untitled scope",
            work_item_type=WorkItemType.MILESTONE,
            description=self.row.brief,
            created_by=self.committed_by,
        )
        self._record_item(SYNTHETIC_MILESTONE_KEY, milestone)
        if self.root_ticket_id is None:
            self.root_ticket_id = milestone.id
        return milestone.id

    def _parent_id_for(self, item: TicketStudioDraftItem) -> str | None:
        if item.parent_ref:
            parent_id = self.ref_to_id.get(item.parent_ref)
            if not parent_id:
                raise ValueError(f"Unresolved parent_ref for {item.ref}")
            return parent_id
        if self.row.parent_ticket_id:
            return self.row.parent_ticket_id
        if item.work_item_type in (WorkItemType.MILESTONE, WorkItemType.INITIATIVE):
            return None
        return self._synthetic_milestone_id()

    def _workspace_slug_for(self, item: TicketStudioDraftItem) -> str | None:
        """The workspace this item lands in: its own slug, or the session's.

        An initiative lands in none — not in the session's workspace as a
        fallback, which is what made the old commit single-workspace.
        """
        if item.work_item_type == WorkItemType.INITIATIVE:
            return None
        return item.workspace_slug or self.workspace.slug

    def create_items(self) -> None:
        """Create every selected item, parents first, skipping what the ledger holds."""
        for item in topo_sort_draft_items(self.selected):
            existing = self._already_created(item.ref)
            if existing is not None:
                self.ref_to_id[item.ref] = existing.id
                continue
            parent_id = self._parent_id_for(item)
            created = self.tickets.create_ticket(
                workspace_slug=self._workspace_slug_for(item),
                title=item.title,
                work_item_type=item.work_item_type,
                parent_ticket_id=parent_id,
                description=item.description,
                acceptance_criteria=item.acceptance_criteria,
                priority=item.priority,
                created_by=self.committed_by,
            )
            apply_draft_workflow(self.session, created, item.workflow_template_slug)
            self._record_item(item.ref, created)
            if self.root_ticket_id is None and parent_id is None:
                self.root_ticket_id = created.id

    # --- writing the edges -------------------------------------------------------

    def _target_id(self, target: str) -> str:
        if target in self.ref_to_id:
            return self.ref_to_id[target]
        ticket = self._external_targets.get(target)
        if ticket is None:
            raise ValueError(f"Edge target '{target}' could not be resolved at write time")
        return ticket.id

    def write_edges(self) -> None:
        """Write each edge once, skipping the ones the ledger already holds.

        Replaying a landed edge is invisible in this tree — ``add_dependency``
        and ``add_relation`` are both idempotent — which is exactly why the skip
        is ledger-driven rather than trusted to the writers.

        The wait graph is loaded once here, after ``create_items`` and so over a
        world containing every ticket this commit creates, and handed to every
        edge: one read for the batch instead of a walk of the whole graph per
        edge, which was 34,132 of this commit’s 40,802 SQL statements
        (lg-carry-product-3348). Not in ``__init__``: `ticket_plans.propose_plan`
        and `update_plan_draft` build a ``PlanCommit`` solely to call
        ``violations()``, on every proposal and every draft edit, writing nothing.
        """
        landed = set(self.ledger["edges"])
        dependencies = TicketDependencyService(self.session)
        relations = TicketRelationService(self.session)
        waits = load_wait_graph(self.session)
        for field, ref, target in _plan_edges(self.selected):
            key = _edge_key(field, ref, target)
            if key in landed:
                continue
            waiter_id = self.ref_to_id[ref]
            target_id = self._target_id(target)
            if field == _DEPENDS_ON:
                dependencies.add_dependency(
                    waiter_id, target_id, created_by=self.committed_by, graph=waits
                )
            else:
                relations.add_relation(waiter_id, target_id, created_by=self.committed_by)
            self.ledger["edges"].append(key)
            self._persist_ledger()

    # --- the document index --------------------------------------------------------

    def write_documents(self) -> None:
        """Record the approved index against the tickets the commit just created.

        Index only: the bodies are deliberately out of scope (24 × up to 122k
        chars inside ``draft_json`` is ~400KB on every session poll). A document
        needs a body, so the approved summary is the body of this first version;
        ``write_document`` versions by (ticket, kind, title), so the real body
        lands as version 2 when it is written.
        """
        landed = set(self.ledger["documents"])
        for document in self.documents:
            key = f"doc:{document.ref}"
            if key in landed:
                continue
            # `refuse_invalid_draft` has already refused a ticket_ref naming no
            # selected item, so this resolves or the commit has a real defect
            # worth raising over rather than a document worth dropping quietly.
            ticket = self.session.get(Ticket, self.ref_to_id[document.ticket_ref])
            if ticket is None:
                raise ValueError(
                    f"document '{document.ref}' is recorded against {document.ticket_ref}, "
                    "whose ticket this commit created and cannot read back"
                )
            write_document(
                self.session,
                ticket,
                title=document.title,
                body=_document_row_body(document),
                kind=document.kind,
                summary=document.summary,
            )
            self.ledger["documents"].append(key)
            self._persist_ledger()

    # --- finishing ------------------------------------------------------------------

    def finish(self) -> TicketStudioCommitResult:
        """Report the plan created, but only once the ledger covers every item and every edge.

        The caller leaves DRAFT on the strength of this returning: a raise here is
        a plan that is not fully created, and must still read as one.
        """
        covered_items = len(self.ledger["items"]) >= self.ledger["total_items"]
        covered_edges = len(self.ledger["edges"]) >= self.ledger["total_edges"]
        if not (covered_items and covered_edges):
            raise ValueError(
                f"The plan is not fully created: {len(self.ledger['items'])} of "
                f"{self.ledger['total_items']} items and {len(self.ledger['edges'])} of "
                f"{self.ledger['total_edges']} edges. Resume to finish; nothing is created twice."
            )

        # Every feature/milestone with children gets its integration-review child,
        # post-commit on real tickets. Counted after the ledger: a review is the
        # commit's own doing, not one of the operator's approved items.
        self._record_created_from_ledger()
        self._add_integration_reviews()
        return TicketStudioCommitResult(
            session_id=self.row.id,
            created_ticket_ids=self.created_ids,
            created_count=len(self.created_ids),
            breakdown=self.breakdown,
            root_ticket_id=self.root_ticket_id,
        )

    def _record_created_from_ledger(self) -> None:
        """Count rows an earlier, interrupted pass created as created.

        A resume's result must report the whole plan, not only the tail it
        finished: the recovery list the operator reads is every external id in
        the ledger.
        """
        known = set(self.created_ids)
        for ref, external_id in self.ledger["items"].items():
            ticket_id = self.ref_to_id.get(ref)
            if not ticket_id:
                row = self.session.exec(
                    select(Ticket).where(Ticket.external_id == external_id)
                ).first()
                ticket_id = row.id if row else None
            if ticket_id and ticket_id not in known:
                known.add(ticket_id)
                self.created_ids.append(ticket_id)
                row = self.session.get(Ticket, ticket_id)
                if row:
                    key = row.work_item_type.value
                    self.breakdown[key] = self.breakdown.get(key, 0) + 1

    def _add_integration_reviews(self) -> None:
        """Fold the integration-review children into the result's counts."""
        for review_id in ensure_reviews_for_tickets(
            self.session, list(self.created_ids), created_by=self.committed_by
        ):
            self.created_ids.append(review_id)
            review = self.session.get(Ticket, review_id)
            if review:
                key = review.work_item_type.value
                self.breakdown[key] = self.breakdown.get(key, 0) + 1


def apply_draft_workflow(session: Session, ticket: Ticket, template_slug: str) -> None:
    """Put the committed ticket on the workflow the draft asked for.

    ``create_ticket`` binds the workspace default, so without this a ticket
    scoped here still runs the full pipeline no matter what it needs. Resetting
    to the first stage is harmless: the ticket was created moments ago.
    """
    slug = (template_slug or "").strip()
    if not slug:
        return
    WorkflowService(session).set_ticket_workflow_template(ticket, slug)


def commit_plan(
    session: Session,
    session_row: PlanRow,
    *,
    home_workspace: Workspace,
    parent_ticket: Ticket | None,
    selected: list[TicketStudioDraftItem],
    full_draft: list[TicketStudioDraftItem],
    plan_workspaces: list[str],
    documents: list[TicketStudioPlanDocument],
    committed_by: str = COMMITTED_BY,
) -> TicketStudioCommitResult:
    """Create the approved plan, resuming whatever an earlier pass already landed.

    Returns once every item and edge exists; leaving DRAFT is the caller's.
    """
    commit = PlanCommit(
        session,
        session_row,
        home_workspace=home_workspace,
        parent_ticket=parent_ticket,
        selected=selected,
        full_draft=full_draft,
        plan_workspaces=plan_workspaces,
        documents=documents,
        committed_by=committed_by,
    )
    commit.refuse_invalid_draft()
    commit.pre_resolve_edge_targets()
    commit.begin_ledger()
    commit.create_items()
    commit.write_edges()
    commit.write_documents()
    return commit.finish()
