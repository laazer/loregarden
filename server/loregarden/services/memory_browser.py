"""Read models for browsing the memory graph (766), and the one node record.

Two responses, both typed:

- `KnowledgeGraph` — a window of a workspace graph for the knowledge browser:
  the nodes, the recorded edges *between those nodes only*, counts, and which
  reader produced them. "The graph is not configured" is its own answer
  (`configured=False`), not an empty list: a browser that renders it as "no
  memories yet" sends the operator looking for learnings that were never
  going to be written.
- `MemoryNodeRecord` — one node in full, as every node endpoint returns it:
  body, provenance, history, edges, successors and observed confidence. One
  model for all of them, so a response missing a field is a server error
  rather than a client that crashes reading it.

Code groundings (lg-code-knowledge-368), drift states (369), dual timelines
(661) and decision lineage (lg-improved-memory-309) will add fields here when
those records exist; nothing below stands in for them.
"""

from __future__ import annotations

import logging
from datetime import datetime

from loregarden.models.domain import (
    AgentRun,
    KnowledgeGraphSource,
    LearningOutcomeRung,
    MemoryNodeType,
    MemoryOriginKind,
    RelationDirection,
    utcnow,
)
from loregarden.services.learning_confidence import LearningConfidence
from loregarden.services.learning_outcomes import confidence_for, ladder_counts
from loregarden.services.memory_inferred_groups import GroupableNode, InferredGroup, inferred_groups
from loregarden.services.memory_store import AgentMemoryService
from pydantic import BaseModel
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

_EXCERPT_CHARS = 160

#: The one writer value that is a literal rather than an `agent_runs.id`, and
#: the two labels that are not a run. `ChangeAttribution.writer` carries exactly
#: these three kinds of value (see `services/operations/memory_discredit.py`).
_OPERATOR = "operator"
_OPERATOR_LABEL = "an operator"
#: NULL, and anything that names no run: "nobody said", not "nobody did it".
_UNRECORDED_LABEL = "an unrecorded writer"


class ConfidenceView(BaseModel):
    """A learning's Beta posterior (178). `observations == 0` means never observed."""

    mean: float
    lower_bound: float
    observations: int
    trusted: bool

    @classmethod
    def of(cls, confidence: LearningConfidence) -> ConfidenceView:
        return cls(
            mean=confidence.mean,
            lower_bound=confidence.lower_bound,
            observations=confidence.observations,
            trusted=confidence.trusted,
        )


class GraphNode(BaseModel):
    id: str
    title: str
    excerpt: str
    node_type: MemoryNodeType
    tags: list[str]
    ticket_id: str
    discredited: bool
    created_at: str
    updated_at: str
    origin_kind: MemoryOriginKind | None
    origin_ref: str | None


class GraphRelation(BaseModel):
    id: str
    source_id: str
    target_id: str
    relation_type: str
    created_at: str


class GraphCounts(BaseModel):
    entities: int
    links: int


class KnowledgeGraph(BaseModel):
    workspace_slug: str
    #: False when no memory graph is configured for this workspace at all.
    configured: bool
    source: KnowledgeGraphSource
    query: str
    node_type: MemoryNodeType | None
    #: Whether discredited nodes were asked for. Off by default, as on every read path.
    include_discredited: bool
    nodes: list[GraphNode]
    #: Only edges whose source and target are both in `nodes`.
    relations: list[GraphRelation]
    #: Records grouped by a ticket, milestone or tag they share — derived on
    #: read, never stored as relations. See `services.memory_inferred_groups`.
    inferred: list[InferredGroup]
    counts: GraphCounts
    #: Live nodes per type across the whole workspace, for the type chips.
    type_counts: dict[str, int]
    #: True when `limit` cut the window short.
    truncated: bool
    checked_at: datetime


class NodeVersion(BaseModel):
    version: int
    title: str
    body: str
    discredited: bool
    aliases: list[str] | None
    became_current_at: str
    superseded_at: str
    #: The writer as stored: an `agent_runs.id`, the literal "operator", or NULL.
    #: Kept raw, because the resolution below is presentation, not storage.
    superseded_by: str | None
    #: Who that writer is, in words a person can read. Required, so a response
    #: missing it is a server error rather than a client printing a raw uuid.
    writer_label: str
    #: The run to open a log for, or None when there is no run to open.
    writer_run_id: str | None
    change_note: str | None


class NodeRelation(BaseModel):
    id: str
    relation_type: str
    direction: RelationDirection
    node_id: str
    title: str
    discredited: bool


class NodeRef(BaseModel):
    id: str
    title: str


class MemoryNodeRecord(BaseModel):
    id: str
    title: str
    body: str
    tags: list[str]
    aliases: list[str]
    ticket_id: str
    workspace_slug: str
    node_type: MemoryNodeType
    discredited: bool
    created_at: str
    updated_at: str
    origin_kind: MemoryOriginKind | None
    origin_ref: str | None
    versions: list[NodeVersion]
    relations: list[NodeRelation]
    superseded_by: list[NodeRef]
    confidence: ConfidenceView
    ladder: dict[LearningOutcomeRung, int]


def _graph_node(row: dict) -> GraphNode:
    excerpt = " ".join(row["body"].split())[:_EXCERPT_CHARS]
    return GraphNode(excerpt=excerpt, **{k: row[k] for k in GraphNode.model_fields if k in row})


def knowledge_graph(
    session: Session,
    memory: AgentMemoryService,
    *,
    workspace_slug: str,
    node_type: MemoryNodeType | None,
    query: str,
    limit: int,
    include_discredited: bool = False,
) -> KnowledgeGraph:
    """A window of one workspace graph. Never creates a graph file to answer."""
    source = KnowledgeGraphSource.SEARCH if query.strip() else KnowledgeGraphSource.LIST
    empty = KnowledgeGraph(
        workspace_slug=workspace_slug,
        configured=True,
        source=source,
        query=query,
        node_type=node_type,
        include_discredited=include_discredited,
        nodes=[],
        relations=[],
        inferred=[],
        counts=GraphCounts(entities=0, links=0),
        type_counts={},
        truncated=False,
        checked_at=utcnow(),
    )
    path = memory.graph_path(workspace_slug)
    if path is None:
        return empty.model_copy(update={"configured": False})
    if not path.is_file():
        # Configured, never written. Opening it would create it as a side effect
        # of a read; there is nothing in it either way.
        return empty
    graph = memory.require_graph(workspace_slug)
    if source is KnowledgeGraphSource.SEARCH:
        rows = graph.search(
            query,
            workspace_slug=workspace_slug,
            limit=limit,
            node_type=node_type,
            include_discredited=include_discredited,
        )
    else:
        rows = graph.list_nodes(
            workspace_slug=workspace_slug,
            limit=limit,
            node_type=node_type,
            include_discredited=include_discredited,
        )
    nodes = [_graph_node(row) for row in rows]
    relations = [GraphRelation(**edge) for edge in graph.list_relations([n.id for n in nodes])]
    groupable = [GroupableNode(id=n.id, ticket_id=n.ticket_id, tags=n.tags) for n in nodes]
    return empty.model_copy(
        update={
            "nodes": nodes,
            "relations": relations,
            "inferred": inferred_groups(session, groupable, workspace_slug=workspace_slug),
            "counts": GraphCounts(entities=len(nodes), links=len(relations)),
            "type_counts": graph.node_type_counts(workspace_slug),
            "truncated": len(nodes) >= limit,
        }
    )


def _writer_views(
    session: Session, versions: list[dict]
) -> dict[str | None, tuple[str, str | None]]:
    """Label every distinct `superseded_by` the versions hold, in one lookup.

    The order is load-bearing: the literal and NULL are matched BEFORE any
    `agent_runs` lookup. `"operator"` is not a uuid, so a lookup-first
    implementation would miss it, fall into the dangling branch below, and warn
    on every operator write — turning the one signal that matters into noise
    nobody reads. It is also why a node no run ever wrote asks the control plane
    nothing at all.

    `superseded_by` is free text in the shard — rows predate this and hold the
    "agent" literal and short operator strings — so this is a parser of
    untrusted values. Anything that is neither the literal nor a live run reads
    as "nobody said": raising would blank the whole detail response, and echoing
    the value would put it on screen as an identity the operator cannot look up.
    """
    stored = {version["superseded_by"] for version in versions}
    candidates = [writer for writer in stored if writer is not None and writer != _OPERATOR]
    runs = (
        {
            run.id: run
            for run in session.exec(select(AgentRun).where(col(AgentRun.id).in_(candidates)))
        }
        if candidates
        else {}
    )
    views: dict[str | None, tuple[str, str | None]] = {}
    dangling: list[str] = []
    for writer in stored:
        if writer == _OPERATOR:
            views[writer] = (_OPERATOR_LABEL, None)
        elif writer is None:
            views[writer] = (_UNRECORDED_LABEL, None)
        elif writer in runs:
            run = runs[writer]
            # The run as `RunLogModal` already titles it: the code, led by the
            # agent when the row names one.
            label = f"{run.agent_id} · {run.run_code}" if run.agent_id else run.run_code
            views[writer] = (label, writer)
        else:
            views[writer] = (_UNRECORDED_LABEL, None)
            dangling.append(writer)
    if dangling:
        # Once per response, and never memoised across them: the same contract as
        # `mcp/memory_tools._write_origin`. A process-wide note of ids already
        # complained about would tell the first reader and silence every later
        # one, which is the silent failure this degrade exists to prevent.
        logger.warning(
            "memory node history names %d writer(s) that are no runs (%r); shown as %r",
            len(dangling),
            sorted(dangling)[:5],
            _UNRECORDED_LABEL,
        )
    return views


def node_record(session: Session, detail: dict) -> MemoryNodeRecord:
    """`AgentMemoryService.node_detail` output, with observed outcomes, as the record.

    Every version's writer is resolved here, in this one response: the client
    holds no `run_code` for an arbitrary id, so a record carrying only
    `superseded_by` would leave the page with a raw uuid and nowhere to go.
    """
    node_id = detail["id"]
    counts = ladder_counts(session, node_id)
    versions = list(detail["versions"])
    views = _writer_views(session, versions)
    return MemoryNodeRecord.model_validate(
        {
            **detail,
            "versions": [
                {
                    **version,
                    "writer_label": views[version["superseded_by"]][0],
                    "writer_run_id": views[version["superseded_by"]][1],
                }
                for version in versions
            ],
            "confidence": ConfidenceView.of(confidence_for(session, [node_id])[node_id]),
            "ladder": counts,
        }
    )
