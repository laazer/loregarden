"""An initiative as a dependency graph: what can start, what waits, and when it all lands.

The plan an agent drives is not a list of milestones run one after another. It
is tickets joined by "waits for" edges (`ticket_dependencies`), worked in
parallel up to the plan's `max_parallel`, with milestones as phases. This
module turns that into answers:

* **status** per ticket — done, running, ready now, waiting on prerequisites,
  or waiting on a person (`needs-person` tag, parked, or blocked on a decision
  or human action). The autopilot dispatches only `READY`.
* **a schedule** — the initiative's own tickets share `max_parallel` slots; a
  ticket starts when its prerequisites have finished and a slot is free. That
  is the limit the autopilot runs to, so the dates are the pace it works at.
  Lanes come from a ``<prefix>-lane-<name>`` tag (e.g.
  ``tcg-lane-model-render``), or the workspace when untagged; they group the
  plan for reading and do not limit how much of it runs.
* **the critical path** — the longest chain of open work joined by "waits for"
  edges. Waiting for a free slot is not a link in it: that chain ran through
  whatever the forecast happened to queue, and the autopilot, which starts
  critical work first, then started a late phase's tickets for being queued.
* **a phase** per ticket — its milestone's place in the plan's order, or the
  place of the earliest milestone waiting on it when that is earlier
  (`_inherit_phases`).

Durations blend the two measurements `initiative_forecast` describes: the
workspace's pace (resolved work items per day, shared across its lanes) and the
agent run-time for the ticket's remaining stages. The longer wins. A ticket with
neither takes the median of the ones that have one, and is marked as such; with
no measurement anywhere, its finish is unknown and so is everything after it.

A prerequisite outside the initiative is scheduled too, one at a time in its
own workspace's lane — it is another plan's work — so a plan that waits on
another repository's ticket says when.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median

from loregarden.models.domain import (
    BlockKind,
    ForecastBasis,
    InitiativePlan,
    NodeStatus,
    ScheduleTarget,
    StageStatus,
    StartHold,
    Ticket,
    TicketActivity,
    TicketDependency,
    TicketState,
    WorkItemType,
    comparable_utc,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.deferral_state import is_deferred
from loregarden.services.initiative_coverage import InitiativeCoverage, plan_coverage
from loregarden.services.initiative_forecast import (
    Pace,
    group_by_workspace,
    measure_paces,
    plan_sequence,
)
from loregarden.services.initiative_service import load_targets, workspace_slugs
from loregarden.services.runnable_readiness import owned_children_map, runnable_start_hold
from loregarden.services.runs.run_duration_stats import cached_duration_stats
from loregarden.services.tickets.ticket_activity import classify_ticket_activity
from loregarden.services.tickets.ticket_tags import load_tags
from loregarden.services.tickets.ticket_tree_estimate import TicketTreeEstimator
from sqlmodel import Session, col, select

#: A ticket a person has to act on. Autopilot never dispatches it.
NEEDS_PERSON_TAG = "needs-person"

#: ``tcg-lane-model-render`` -> ``model-render``; ``lane-ops`` -> ``ops``.
_LANE_TAG = re.compile(r"^(?:[a-z0-9]+-)?lane-(?P<lane>[a-z0-9][a-z0-9-]*)$")

_CONTAINERS = frozenset({WorkItemType.INITIATIVE, WorkItemType.MILESTONE})
_PERSON_BLOCKS = frozenset({BlockKind.DECISION, BlockKind.HUMAN_ACTION, BlockKind.ANSWERS})
_DAY = 86_400.0

#: Milestones with no plan row sort after every planned one.
_UNPLANNED_ORDER = 1_000_000


@dataclass
class _Slot:
    """Room for one ticket during the schedule's simulation."""

    free_at: datetime


#: The slot pool the initiative's own tickets share. An outside prerequisite is
#: scheduled in a pool of one named after its lane.
_OWN_POOL = ""


@dataclass
class PlanNode:
    ticket: Ticket
    lane: str
    #: The milestone (phase) it belongs to; None for an outside prerequisite.
    milestone_id: str | None
    deps: list[str] = field(default_factory=list)
    dependents: list[str] = field(default_factory=list)
    status: NodeStatus = NodeStatus.WAITING
    #: An agent run holds its lane (running, queued, or parked on an approval).
    holds_lane: bool = False
    duration_days: float | None = None
    basis: ForecastBasis = ForecastBasis.NONE
    #: True when the duration is the plan's median standing in for a measurement.
    assumed: bool = False
    start: datetime | None = None
    finish: datetime | None = None
    #: Prerequisites not yet done, for "what is it waiting on".
    waiting_on: list[str] = field(default_factory=list)
    #: Longest chain of work from here to the end of the plan, in days.
    rank: float = 0.0
    #: Dependency depth: 1 for a ticket with no open prerequisites.
    step: int = 1
    critical: bool = False
    external: bool = False
    #: The position in the plan's order of its milestone, or of the earliest one
    #: waiting on it (`_inherit_phases`); lower goes first.
    phase: int = _UNPLANNED_ORDER
    #: Why this leaf will not be dispatched (`services.runnable_readiness`), or
    #: None when nothing holds it. Derived once per graph build so `_candidates`
    #: — which takes no session — can drop a held leaf rather than advertise it
    #: as `next_up` forever.
    start_hold: StartHold | None = None

    @property
    def id(self) -> str:
        return self.ticket.id


@dataclass
class PlanGraph:
    nodes: dict[str, PlanNode]
    #: Ticket ids in the critical chain, first to last.
    critical_path: list[str]
    #: Ids caught in a dependency cycle; they cannot be scheduled.
    cyclic: list[str]
    lanes: list[str]
    now: datetime

    def for_milestone(self, milestone_id: str) -> list[PlanNode]:
        return [n for n in self.nodes.values() if n.milestone_id == milestone_id]


def lane_for(ticket: Ticket, slug: str) -> str:
    for tag in load_tags(ticket.tags_json):
        match = _LANE_TAG.match(tag)
        if match:
            return match.group("lane")
    return slug or "unassigned"


def _status(ticket: Ticket, activity: TicketActivity) -> tuple[NodeStatus, bool]:
    """(status before dependencies are considered, whether it holds its lane)."""
    if ticket.state in CLOSED_TICKET_STATES:
        return NodeStatus.DONE, False
    # A stage parked on its gate has no live run, so activity reads idle; it is
    # mid-workflow and waiting on an answer, not ready to start again.
    if activity == TicketActivity.AWAITING or ticket.workflow_stage_status == StageStatus.AWAITING:
        return NodeStatus.NEEDS_PERSON, True
    if activity in (TicketActivity.RUNNING, TicketActivity.QUEUED):
        return NodeStatus.RUNNING, True
    if (
        ticket.state == TicketState.PARKED
        or ticket.block_kind in _PERSON_BLOCKS
        or NEEDS_PERSON_TAG in load_tags(ticket.tags_json)
    ):
        return NodeStatus.NEEDS_PERSON, False
    if ticket.state == TicketState.BLOCKED:
        return NodeStatus.BLOCKED, False
    return NodeStatus.READY, False


def _mark_ancestors_underway(nodes: dict[str, PlanNode]) -> None:
    """A parent whose child is running or parked reads as its child does, not READY.

    A parent's orchestration runs its children, so starting it while a child
    runs on its own (or waits at a gate) runs that child twice. The lane stays
    the child's: the parent takes no second share of the parallel budget.
    """
    for node in [n for n in nodes.values() if n.holds_lane]:
        seen = {node.id}
        parent_id = node.ticket.parent_ticket_id
        while parent_id in nodes and parent_id not in seen:
            seen.add(parent_id)
            parent = nodes[parent_id]
            if parent.status == NodeStatus.READY:
                parent.status = node.status
            parent_id = parent.ticket.parent_ticket_id


def _blend(
    *, agent_days: float | None, pace: Pace | None, lanes: int
) -> tuple[float | None, ForecastBasis]:
    """A ticket's duration: the slower of pace and agent run-time, and which it was.

    Pace is items per day across the workspace's lanes, so one lane takes
    ``lanes / per_day`` days per item.
    """
    pace_days = lanes / pace.per_day if pace is not None and pace.per_day else None
    if (
        pace is not None
        and pace_days is not None
        and (agent_days is None or pace_days >= agent_days)
    ):
        return pace_days, pace.basis
    if agent_days is not None:
        return agent_days, ForecastBasis.AGENT_TIME
    return None, ForecastBasis.NONE


def _gated_by(nodes: dict[str, PlanNode], node: PlanNode) -> list[PlanNode]:
    """The open tickets that cannot start until this one finishes."""
    dependents = (nodes[d] for d in node.dependents)
    return [n for n in dependents if n.status != NodeStatus.DONE and node.id in n.waiting_on]


def _inherit_phases(nodes: dict[str, PlanNode]) -> None:
    """Give a prerequisite the phase of the earliest milestone waiting on it.

    Ranked by its own milestone, a prerequisite filed under a late one sat
    behind every milestone in between while the first milestone waited on it: on
    2027-01-01 the plan's slice waited on two `lor-what-new-59` tickets ranked
    after all of `lg-carry-product-817`. Applies through the whole chain, to
    prerequisites outside the plan, and to the children of a prerequisite that
    is a parent, since those are the work that finishes it.
    """
    children: dict[str, list[PlanNode]] = defaultdict(list)
    for node in nodes.values():
        if node.ticket.parent_ticket_id in nodes:
            children[node.ticket.parent_ticket_id].append(node)
    # Earliest phase first, so the first to reach a ticket is the earliest one
    # waiting on it and each ticket is settled once, cycles included.
    settled: set[str] = set()
    for root in sorted(nodes.values(), key=lambda n: n.phase):
        phase = root.phase
        stack = [] if root.status == NodeStatus.DONE else [root]
        while stack:
            node = stack.pop()
            if node.id in settled or node.status == NodeStatus.DONE:
                continue
            settled.add(node.id)
            node.phase = phase
            stack.extend(nodes[d] for d in node.waiting_on)
            stack.extend(children[node.id])


def _finished_by(node: PlanNode, clock: datetime) -> bool:
    return node.finish is not None and node.finish <= clock


def _pool(node: PlanNode) -> str:
    return node.lane if node.external else _OWN_POOL


def _priority(node: PlanNode) -> tuple[int, float, str]:
    """Which ticket a free lane takes: work already holding it, earlier phase, longer chain."""
    return (-1 if node.holds_lane else node.phase, -node.rank, node.ticket.external_id)


class PlanGraphBuilder:
    """Builds and schedules one initiative's graph against one read of history."""

    def __init__(self, session: Session, *, now: datetime, max_parallel: int) -> None:
        self.session = session
        self.now = now
        self.max_parallel = max_parallel

    def build(
        self,
        coverage: InitiativeCoverage,
        slugs: dict[str, str],
        targets: dict[str, ScheduleTarget],
    ) -> tuple[PlanGraph, dict[str, Pace]]:
        milestones = coverage.roots
        nodes = self._nodes(coverage, slugs)
        self._edges(nodes, slugs)
        paces = self._paces(nodes)
        self._durations(nodes, paces)
        self._statuses(nodes)
        cyclic = self._ranks_and_steps(nodes)
        order = {m.id: i for i, m in enumerate(plan_sequence(milestones, targets))}
        for node in nodes.values():
            node.phase = order.get(node.milestone_id or "", _UNPLANNED_ORDER)
        _inherit_phases(nodes)
        self._schedule(nodes, order, cyclic)
        critical = self._critical_path(nodes)
        lanes = sorted({n.lane for n in nodes.values()})
        return PlanGraph(nodes, critical, sorted(cyclic), lanes, self.now), paces

    # ---- loading -------------------------------------------------------

    def _nodes(self, coverage: InitiativeCoverage, slugs: dict[str, str]) -> dict[str, PlanNode]:
        """Every work item under each phase; a phase with nothing under it is its own
        one item. A parent carries no work of its own (`ticket_rollup`), so a member
        feature with capabilities is planned as those capabilities."""
        nodes: dict[str, PlanNode] = {}
        for milestone in coverage.roots:
            items = [t for t in coverage.trees[milestone.id] if t.work_item_type not in _CONTAINERS]
            for ticket in items or [milestone]:
                nodes[ticket.id] = PlanNode(
                    ticket=ticket,
                    lane=lane_for(ticket, slugs.get(ticket.workspace_id or "", "")),
                    milestone_id=milestone.id,
                )
        return nodes

    def _edges(self, nodes: dict[str, PlanNode], slugs: dict[str, str]) -> None:
        edges = self.session.exec(
            select(TicketDependency).where(col(TicketDependency.ticket_id).in_(list(nodes)))
        ).all()
        outside = {e.depends_on_ticket_id for e in edges} - set(nodes)
        if outside:
            for ticket in self.session.exec(select(Ticket).where(col(Ticket.id).in_(outside))):
                slug = slugs.get(ticket.workspace_id or "") or ticket.workspace_id or ""
                nodes[ticket.id] = PlanNode(
                    ticket=ticket, lane=f"outside:{slug}", milestone_id=None, external=True
                )
        for edge in edges:
            if edge.depends_on_ticket_id in nodes:
                nodes[edge.ticket_id].deps.append(edge.depends_on_ticket_id)
                nodes[edge.depends_on_ticket_id].dependents.append(edge.ticket_id)

    def _paces(self, nodes: dict[str, PlanNode]) -> dict[str, Pace]:
        own = [n.ticket for n in nodes.values() if not n.external]
        return measure_paces(self.session, group_by_workspace(own), self.now)

    # ---- durations -----------------------------------------------------

    def _durations(self, nodes: dict[str, PlanNode], paces: dict[str, Pace]) -> None:
        estimator = TicketTreeEstimator(
            self.session, stats=cached_duration_stats(self.session), now=self.now
        )
        open_nodes = [n for n in nodes.values() if n.ticket.state not in CLOSED_TICKET_STATES]
        lanes_per_workspace: dict[str, set[str]] = defaultdict(set)
        for node in open_nodes:
            lanes_per_workspace[node.ticket.workspace_id or ""].add(node.lane)
        estimator.prime([n.ticket for n in open_nodes])
        for node in open_nodes:
            workspace_id = node.ticket.workspace_id or ""
            seconds = estimator.estimate(node.id).projected_seconds(1)
            node.duration_days, node.basis = _blend(
                agent_days=seconds / _DAY if seconds else None,
                pace=paces.get(workspace_id),
                # Per lane, not per slot: the pace was measured while each
                # lane ran one ticket, so it is already one agent's rate.
                lanes=len(lanes_per_workspace[workspace_id]),
            )
        known = [n.duration_days for n in open_nodes if n.duration_days is not None]
        if not known:
            return
        fallback = median(known)
        for node in open_nodes:
            if node.duration_days is None:
                node.duration_days, node.assumed = fallback, True

    # ---- status, rank, depth -------------------------------------------

    def _statuses(self, nodes: dict[str, PlanNode]) -> None:
        activity = classify_ticket_activity(self.session, list(nodes))
        for node in nodes.values():
            node.status, node.holds_lane = _status(
                node.ticket, activity.get(node.id, TicketActivity.IDLE)
            )
        _mark_ancestors_underway(nodes)
        for node in nodes.values():
            # A deferred prerequisite is one this node proceeds without.
            node.waiting_on = [
                d
                for d in node.deps
                if nodes[d].status != NodeStatus.DONE and not is_deferred(nodes[d].ticket)
            ]
            if node.status == NodeStatus.READY and node.waiting_on:
                node.status = NodeStatus.WAITING

    def _ranks_and_steps(self, nodes: dict[str, PlanNode]) -> set[str]:
        """Longest remaining chain (rank) and dependency depth (step); returns cycles."""
        indegree = {nid: len(n.deps) for nid, n in nodes.items()}
        queue = [nid for nid, d in indegree.items() if d == 0]
        topo: list[str] = []
        while queue:
            nid = queue.pop()
            topo.append(nid)
            for child in nodes[nid].dependents:
                indegree[child] -= 1
                if indegree[child] == 0:
                    queue.append(child)
        cyclic = set(nodes) - set(topo)
        for nid in topo:
            node = nodes[nid]
            open_deps = [nodes[d] for d in node.deps if nodes[d].status != NodeStatus.DONE]
            node.step = 1 + max((d.step for d in open_deps), default=0)
        for nid in reversed(topo):
            node = nodes[nid]
            own = 0.0 if node.status == NodeStatus.DONE else (node.duration_days or 0.0)
            node.rank = own + max(
                (n.rank for n in _gated_by(nodes, node) if n.id not in cyclic), default=0.0
            )
        return cyclic

    # ---- scheduling ----------------------------------------------------

    def _schedule(
        self, nodes: dict[str, PlanNode], order: dict[str, int], cyclic: set[str]
    ) -> None:
        """Simulate the slots over time: the best eligible ticket takes each free one.

        Time-stepped, not greedy by discovery order: at each moment a free
        slot takes, among the tickets whose prerequisites have actually
        finished, the one with the highest priority — work already running,
        then earlier phase, then the longest chain behind it. Handing a slot
        to whichever ticket became eligible first instead let a phase-2
        ticket book one for next month and push the slice's first ticket
        behind it.
        """
        for node in nodes.values():
            if node.status == NodeStatus.DONE:
                resolved = node.ticket.resolved_at
                node.start = node.finish = comparable_utc(resolved) if resolved else self.now
        pending = self._priceable(nodes, cyclic)
        slots: dict[str, list[_Slot]] = {}
        for nid in pending:
            node = nodes[nid]
            width = 1 if node.external else self.max_parallel
            slots.setdefault(_pool(node), [_Slot(self.now) for _ in range(width)])
        clock: datetime | None = self.now
        while pending and clock is not None:
            if not self._start_free_slots(nodes, pending, slots, clock):
                clock = self._next_event(nodes, pending, slots, clock)

    def _priceable(self, nodes: dict[str, PlanNode], cyclic: set[str]) -> set[str]:
        """Open tickets that can be dated: not cyclic, priced, and after priced work."""
        unknown: set[str] = set(cyclic)
        open_ids = {
            nid for nid, n in nodes.items() if n.status != NodeStatus.DONE and nid not in cyclic
        }
        for nid in self._topological(nodes, open_ids):
            node = nodes[nid]
            if node.duration_days is None or any(d in unknown for d in node.deps):
                unknown.add(nid)
        return open_ids - unknown

    @staticmethod
    def _start_free_slots(
        nodes: dict[str, PlanNode],
        pending: set[str],
        slots: dict[str, list[_Slot]],
        clock: datetime,
    ) -> bool:
        """Fill every free slot with the best eligible ticket. True if any started."""
        eligible: dict[str, list[PlanNode]] = defaultdict(list)
        for nid in pending:
            node = nodes[nid]
            if all(_finished_by(nodes[d], clock) for d in node.deps):
                eligible[_pool(node)].append(node)
        started = False
        for pool, candidates in eligible.items():
            free = [slot for slot in slots[pool] if slot.free_at <= clock]
            for slot, node in zip(free, sorted(candidates, key=_priority), strict=False):
                node.start = clock
                node.finish = clock + timedelta(days=node.duration_days or 0.0)
                slot.free_at = node.finish
                pending.discard(node.id)
                started = True
        return started

    @staticmethod
    def _next_event(
        nodes: dict[str, PlanNode],
        pending: set[str],
        slots: dict[str, list[_Slot]],
        clock: datetime,
    ) -> datetime | None:
        """The next moment a slot frees or a prerequisite finishes; None if never."""
        upcoming = [s.free_at for pool in slots.values() for s in pool if s.free_at > clock]
        upcoming += [
            f
            for nid in pending
            for f in (nodes[d].finish for d in nodes[nid].deps)
            if f is not None and f > clock
        ]
        return min(upcoming, default=None)

    @staticmethod
    def _topological(nodes: dict[str, PlanNode], ids: set[str]) -> list[str]:
        indegree = {nid: sum(1 for d in nodes[nid].deps if d in ids) for nid in ids}
        queue = sorted(nid for nid, n in indegree.items() if n == 0)
        out: list[str] = []
        while queue:
            nid = queue.pop()
            out.append(nid)
            for child in nodes[nid].dependents:
                if child in indegree:
                    indegree[child] -= 1
                    if indegree[child] == 0:
                        queue.append(child)
        return out

    @staticmethod
    def _critical_path(nodes: dict[str, PlanNode]) -> list[str]:
        """The longest chain of open work, first to last, by prerequisites alone."""
        # No finish means no measurement prices it, or it is caught in a cycle.
        ahead = [n for n in nodes.values() if n.status != NodeStatus.DONE and n.finish is not None]
        chain: list[str] = []
        while ahead:
            node = min(ahead, key=lambda n: (-n.rank, n.phase, n.ticket.external_id))
            node.critical = True
            chain.append(node.id)
            ahead = [n for n in _gated_by(nodes, node) if n.finish is not None]
        return chain


@dataclass(frozen=True)
class PlanContext:
    """Everything one read of an initiative's plan is computed from."""

    initiative: Ticket
    #: The plan's phases: the initiative's children and members (its roots).
    milestones: list[Ticket]
    #: Which of `milestones` the initiative tracks by membership.
    member_ids: frozenset[str]
    slugs: dict[str, str]
    targets: dict[str, ScheduleTarget]
    graph: PlanGraph
    paces: dict[str, Pace]


def build_plan(session: Session, initiative: Ticket, *, now: datetime) -> PlanContext:
    """The plan rooted at ``initiative`` — an initiative, or any parent ticket
    (`plan_coverage`), which plans as a single phase."""
    coverage = plan_coverage(session, initiative)
    milestones = coverage.roots
    targets = load_targets(session, [initiative.id, *(m.id for m in milestones)])
    # Outside prerequisites need their workspace's slug too; resolve after the
    # graph has found them, with the milestones' as the starting set.
    slugs = workspace_slugs(session, milestones)
    plan = session.get(InitiativePlan, initiative.id)
    max_parallel = plan.max_parallel if plan is not None else InitiativePlan().max_parallel
    builder = PlanGraphBuilder(session, now=now, max_parallel=max_parallel)
    graph, paces = builder.build(coverage, slugs, targets)
    outside = [n.ticket for n in graph.nodes.values() if n.external]
    if outside:
        slugs = {**slugs, **workspace_slugs(session, outside)}
        for node in graph.nodes.values():
            if node.external:
                node.lane = f"outside:{slugs.get(node.ticket.workspace_id or '', '')}"
        graph.lanes = sorted({n.lane for n in graph.nodes.values()})
    _apply_start_holds(session, graph)
    return PlanContext(initiative, milestones, coverage.member_ids, slugs, targets, graph, paces)


def _apply_start_holds(session: Session, graph: PlanGraph) -> None:
    """Derive each node's start hold, batching the owned-children answer over the plan.

    Here rather than in `_candidates` because that function takes no session and
    is also what the page's `next_up` renders: deriving the hold at build time is
    what lets the sort, the dispatch and the view answer from one fact.
    """
    owners = owned_children_map(session, list(graph.nodes))
    for node in graph.nodes.values():
        node.start_hold = runnable_start_hold(session, node.ticket, owned_children=owners[node.id])
