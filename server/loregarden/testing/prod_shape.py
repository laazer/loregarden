"""A production-shaped dataset, built from the integration-test factories.

UI that is only ever seen on an empty database or a three-row fixture ships
unusable. `task sandbox` fixes that where the live database exists; this is the
same data *shape* everywhere else — CI, cloud sessions, another workspace — with
no access to anyone's data. It is deterministic (fixed seed, fixed ids), so a
recording made from it (`client/src/test/fixtures/prod-shape`) is reproducible.

What matters is not the words but the proportions a surface has to survive,
each calibrated from the live database. Re-measure when they drift and update
`CALIBRATION` with the date — a stale shape is a fixture again.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel
from sqlmodel import Session, select

from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ArtifactKind,
    AutoFixAttempt,
    AutoFixStatus,
    CIRunResult,
    CIStatus,
    MonitorArtifactKind,
    RunStatus,
    StageBudgetArtifactKind,
    Ticket,
    TicketState,
    WorkItemType,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.artifact_records import (
    RUN_CONTEXT_ARTIFACT_TITLE,
    run_log_artifact_title,
)
from loregarden.services.memory_store import MemoryGraphStore
from loregarden.services.publish_ref import INTEGRATION_PREFIX
from loregarden.testing.factories import (
    NO_REPO,
    make_agent_run,
    make_artifact,
    make_ticket,
    make_workspace,
)
from loregarden.testing.prod_shape_activity import (
    AgentRunShape,
    add_activity,
    add_agent_outcomes,
)
from loregarden.testing.prod_shape_canaries import MEASURED_NIGHTS, add_canary_shape
from loregarden.testing.prod_shape_cycles import CycleSummary, add_cycle_history
from loregarden.testing.prod_shape_fallback import add_fallback_shape
from loregarden.testing.prod_shape_findings import add_invariant_findings
from loregarden.testing.prod_shape_friction import FrictionSummary, add_friction_shape
from loregarden.testing.prod_shape_handoffs import handoff_doc
from loregarden.testing.prod_shape_initiatives import InitiativesSummary, add_initiatives
from loregarden.testing.prod_shape_lanes import add_lane_shape
from loregarden.testing.prod_shape_merge_queue import (
    MERGE_QUEUE_WORKSPACE,
    add_merge_queue_shape,
)
from loregarden.testing.prod_shape_survey import SURVEY_WORKSPACE, add_survey_shape
from loregarden.testing.prod_shape_tree import TREE_CALIBRATION, TreeSummary, add_tree_shape


class WorkspaceShape(BaseModel):
    prefix: str
    tickets: int
    #: Every milestone is one an initiative could claim: none exist live.
    milestones: int


class Calibration(BaseModel):
    """The proportions the scenario reproduces. Re-measure, and re-date, when
    production drifts — a stale shape is a fixture again."""

    measured: str
    workspaces: dict[str, WorkspaceShape]
    #: Non-milestone mix by type, and each type's state split (live counts).
    types: dict[WorkItemType, dict[TicketState, int]]
    milestone_states: dict[TicketState, int]
    findings_total: int
    findings_on_finished: int
    #: Records per workspace graph. Live: 0 recorded relations anywhere, and no
    #: near-duplicate proposals (25 "titled by its ticket" ones on loregarden).
    memory: dict[str, int]
    #: Plan + review pairs; plans average ~8KB live, reviews ~1.6KB.
    long_documents: int
    #: One worked ticket at the live p90, measured 2026-10-08 over the 128 tickets
    #: with runs: runs (median 15, p90 33, max 76), artifact rows (median 73, p90
    #: 172, max 397), and the share of rows that are platform bookkeeping (40%).
    worked_runs: int
    worked_artifacts: int
    worked_system_share: float
    #: The share of `done` tickets that carry a recorded landing. Measured
    #: read-only 2026-10-23: 80 of 474 done. The invariant
    #: `land_verification_ran` reads exactly these rows, and a scenario with none
    #: of them makes its "first pass reports nothing" test pass vacuously — a
    #: zero that is the detector (lg-milestone-that-1419).
    landed_done_share: float
    #: The share of those landings the base holds (`on_base_sha`). Measured
    #: read-only 2026-11-03 with `base_delivery`'s rule against origin/main: 271
    #: of 280 landed tickets; the rest are the "landed, not on main" rows.
    on_base_landed_share: float
    #: When the acceptance-criteria and description sizes below were measured.
    #: Its own date because the rest of this calibration is older: re-measuring
    #: one shape must not silently re-date another (lg-milestone-that-2250).
    criteria_measured: str
    #: Tickets at exactly the write cap of 12 — one click from a refusal, and 13%
    #: of all tickets, which is why the editor shows the count before the save.
    tickets_at_the_criteria_cap: int
    #: Already over it. Every one stays editable: the guard refuses growth.
    tickets_over_the_criteria_cap: int
    #: The longest criteria list in the database. The editor is rendered at it.
    largest_criteria_list: int
    #: Descriptions over the 15,000-character write cap, and the longest one —
    #: a monitor-escalation bug, ten times the cap.
    descriptions_over_the_cap: int
    largest_description_chars: int


#: Measured from the live database, 2026-09-28 (read-only).
CALIBRATION = Calibration(
    measured="2026-09-28",
    workspaces={
        "loregarden": WorkspaceShape(prefix="lg", tickets=812, milestones=54),
        "blobert": WorkspaceShape(prefix="blob", tickets=115, milestones=11),
        "lore-eden": WorkspaceShape(prefix="lor", tickets=56, milestones=4),
        "loremaker": WorkspaceShape(prefix="lmkr", tickets=33, milestones=6),
    },
    types={
        WorkItemType.FEATURE: {
            TicketState.BACKLOG: 383,
            TicketState.DONE: 107,
            TicketState.IN_PROGRESS: 14,
            TicketState.BLOCKED: 1,
            TicketState.WONT_DO: 1,
        },
        WorkItemType.BUG: {
            TicketState.BACKLOG: 100,
            TicketState.DONE: 100,
            TicketState.BLOCKED: 1,
            TicketState.WONT_DO: 1,
        },
        WorkItemType.CAPABILITY: {
            TicketState.DONE: 107,
            TicketState.BACKLOG: 60,
            TicketState.IN_PROGRESS: 2,
            TicketState.BLOCKED: 1,
        },
        WorkItemType.TASK: {
            TicketState.DONE: 41,
            TicketState.BACKLOG: 20,
            TicketState.BLOCKED: 1,
            TicketState.WONT_DO: 1,
        },
    },
    milestone_states={
        TicketState.BACKLOG: 42,
        TicketState.IN_PROGRESS: 24,
        TicketState.DONE: 7,
        TicketState.BLOCKED: 2,
    },
    findings_total=94,
    findings_on_finished=85,
    memory={"loregarden": 34, "blobert": 106},
    long_documents=30,
    worked_runs=33,
    worked_artifacts=172,
    worked_system_share=0.40,
    landed_done_share=80 / 474,
    on_base_landed_share=271 / 280,
    # Measured read-only on the live database 2026-11-05: 2,733 tickets; 358 at
    # exactly 12 criteria; 78 over 12; 49 over 15; 29 at 13-15; max 62. 34
    # descriptions over 15,000 chars; max 159,960.
    criteria_measured="2026-11-05",
    tickets_at_the_criteria_cap=358,
    tickets_over_the_criteria_cap=78,
    largest_criteria_list=62,
    descriptions_over_the_cap=34,
    largest_description_chars=159_960,
)

_RNG_SEED = 20260928
_EPOCH = datetime(2026, 9, 1, tzinfo=timezone.utc)

_VERBS = ["Fix", "Add", "Make", "Stop", "Show", "Split", "Route", "Retry", "Cache", "Surface"]
_OBJECTS = [
    "the queue board's stalled lane",
    "gate outcomes on stage transitions",
    "memory recall ranking",
    "branch cleanup after a squash merge",
    "the approval inbox for parked stages",
    "worktree isolation for chat turns",
    "the rework ledger's loop cap",
    "docker capacity leases",
    "GitHub issue two-way sync",
    "the run log's live tail",
    "initiative progress rollup",
    "stage timeout budgets",
]
_STAGES = ["review", "implement", "spec", "plan", "script_review", "test-design"]
#: Enough distinct words that two sampled records rarely share many of them.
_LEXICON = sorted(
    set(
        """
        retry budget ledger lease worktree branch squash merge gate verdict stage
        report sentinel handoff checkpoint rework reroute pin cursor template
        version snapshot migration shard vault graph relation alias discredit
        confidence ladder outcome briefing recall ranker digest proposal curation
        queue lane slot promotion capacity docker daemon probe timeout floor
        percentile sample baseline thrash stall orphan zombie adapter token
        session keychain oauth prompt skill role asset contract schema enum
        payload validator coercion fixture factory scenario sandbox recorder
        monitor finding escalation telemetry sweep reconcile drain boot recovery
        websocket event hub toast dialog focus keyboard escape skeleton spinner
        tree parent child milestone initiative rollup dependency integration
        commit push hook lefthook ruff pylint oxlint jest pytest xdist flake
        clock cache stale fresh idempotent atomic transaction pragma journal wal
        backup restore sqlite icloud obsidian markdown frontmatter export import
        github issue sync label webhook review lane visual static security
        """.split()
    )
)

_TAGS = [
    "frontend",
    "retry-budget",
    "testing",
    "orchestration",
    "workflow",
    "triage",
    "gates",
    "sqlite",
]


class ProdShapeSummary(BaseModel):
    tickets: int
    milestones: int
    initiatives: InitiativesSummary
    findings: int
    findings_on_finished: int
    long_documents: int
    memory_records: dict[str, int]
    worked_runs: int
    worked_artifacts: int
    #: Done tickets carrying a recorded landing (`landed_sha`/`landed_branch`).
    landings: int
    ci_attempts: int
    activity_events: int
    #: Agent Studio's index: the agents, and the observed run history it ranks
    #: them by (`prod_shape_activity.add_agent_outcomes`).
    agent_outcomes: AgentRunShape
    tree: TreeSummary
    #: The reference library's sources (`prod_shape_survey`).
    survey_sources: int
    #: Merge queue entries on loregarden (`prod_shape_merge_queue`).
    merge_queue_entries: int
    #: Slots held right now, out of the configured lanes (`prod_shape_lanes`).
    occupied_lanes: int
    #: Nightly canary rows across the workspaces (`prod_shape_canaries`).
    canary_nights: int
    #: Attempt history for the finished pieces, which is what makes the cycle
    #: unit measurable over the scenario (`prod_shape_cycles`).
    cycles: CycleSummary
    #: The Friction tab's loops, groups and evidence (`prod_shape_friction`).
    friction: FrictionSummary


#: The workspace the surfaces under test are read over: loregarden carries the
#: live volume, so every shape that needs "the busy workspace" names this rather
#: than respelling the slug. `prod_shape_survey` and `prod_shape_merge_queue`
#: already each hold their own constant for the same reason.
PRIMARY_WORKSPACE = "loregarden"


def prod_shape_id(namespace: str, n: int | str) -> str:
    """The fixed id of the `n`th row in `namespace`, so tests and recordings can name rows."""
    return str(uuid5(NAMESPACE_URL, f"loregarden-prod-shape/{namespace}/{n}"))


def _states(split: dict[TicketState, int], count: int, rng: random.Random) -> list[TicketState]:
    """`count` states in the proportions of `split`, shuffled deterministically."""
    total = sum(split.values())
    states: list[TicketState] = []
    for state, n in split.items():
        states += [state] * round(count * n / total)
    states = (states + [TicketState.BACKLOG] * count)[:count]
    rng.shuffle(states)
    return states


def _title(rng: random.Random) -> str:
    return f"{rng.choice(_VERBS)} {rng.choice(_OBJECTS)}"


def long_markdown(rng: random.Random, title: str, sections: int) -> str:
    """Agent-shaped prose: headings, paragraphs, lists, a code block and a table."""
    parts = [f"# {title}", ""]
    for i in range(sections):
        parts += [
            f"## {rng.choice(['Approach', 'Why this shape', 'Risks', 'Evidence', 'Left out'])} {i + 1}",
            "",
            " ".join(
                f"The {rng.choice(_OBJECTS)} path reads `services/{rng.choice(_STAGES)}.py` "
                f"before it writes, so a retry after a crash sees the committed row."
                for _ in range(4)
            ),
            "",
            *[
                f"- {_title(rng)} — `{rng.choice(_STAGES)}` stage, {rng.randint(2, 40)} runs"
                for _ in range(5)
            ],
            "",
            "```python",
            "def settle(session, ticket):",
            "    return reconcile_parent(session, ticket.parent_ticket_id)",
            "```",
            "",
            "| stage | runs | failed |",
            "|---|---|---|",
            *[f"| {s} | {rng.randint(1, 60)} | {rng.randint(0, 9)} |" for s in _STAGES[:4]],
            "",
        ]
    return "\n".join(parts)


def _finding_payload(rng: random.Random, condition: str, stage: str, n: int) -> dict:
    attempts = rng.randint(4, 12)
    first = _EPOCH + timedelta(hours=n * 5)
    summaries = {
        "stage_thrash": f"Stage '{stage}' ran {attempts} times in one orchestration run "
        "(baseline 1.58 attempts per stage).",
        "stalled_run": f"Run has been RUNNING for {attempts / 10:.1f}h, past the 0.3h bound for this stage.",
        "unbudgeted_repeat": f"Stage '{stage}' was attempted {attempts} times with no orchestration run.",
        "unsettled_stage": f"Stage '{stage}' is blocked, but its last run recorded success.",
    }
    return {
        "condition": condition,
        "stage_key": stage,
        "summary": summaries[condition],
        "evidence": {"attempts": str(attempts), "threshold": "4"},
        # The live value is a sweep-tick count in the thousands; see monitorFindings.ts.
        "occurrences": 4000 + n,
        "first_seen": first.isoformat(),
        "last_seen": (first + timedelta(days=20)).isoformat(),
    }


def _memory(
    graph: MemoryGraphStore,
    slug: str,
    count: int,
    tickets: list[tuple[str, str]],
    rng: random.Random,
) -> int:
    """`count` records, no recorded relations — the live graphs have none.

    Learnings are titled by their ticket, as agents write them, so the lead of
    the body is the only readable name. Tickets repeat, and tags recur, which is
    the structure the Memory page's inferred groups exist to show.
    """
    for n in range(count):
        ticket_id, _milestone = tickets[(n * 7) % len(tickets)] if n % 5 else tickets[n % 4]
        learning = n % 4 != 3
        tags = [slug] + rng.sample(_TAGS, k=1 + (n % 2))
        # Distinct per record, as real learnings are: a shared sentence template
        # made every pair clear the curation's 0.6 term-overlap bar, so the
        # scenario claimed 20 near-duplicates where production has none.
        words = rng.sample(_LEXICON, k=18)
        lead = f"{words[0].capitalize()} {words[1]} {words[2]} when {words[3]} {words[4]}"
        body = (
            f"**{lead}.** {words[5].capitalize()} {words[6]} {words[7]} {words[8]}; "
            f"{words[9]} {words[10]} {words[11]} {words[12]} — {words[13]} {words[14]} "
            f"{words[15]} {words[16]} {words[17]} ({ticket_id})."
        )
        graph.upsert_node(
            node_id=prod_shape_id(f"memory-{slug}", n),
            title=f"Learning — {ticket_id}" if learning else lead,
            body=body,
            tags=["learning", *tags] if learning else tags,
            ticket_id=ticket_id if learning or n % 2 else "",
            workspace_slug=slug,
            node_type="learning" if learning else "memory",
        )
    # The graph stamps records from the clock at one-second resolution and lists
    # them newest first with no tie-break, so a seed that crossed a second
    # boundary at a different record came out in a different order (seen as a
    # 1-in-5 flake of the recorded fixture). Spread them an hour apart, ending
    # at the build. Not at `_EPOCH`: memory curation calls a record untouched
    # for 90 days "cold", so fixed stamps aged into a wall of cold proposals
    # production does not have (2026-11-30, failing Visual QA on /memory/health).
    # The recorded fixtures pin `updated_at`, so only the order reaches them.
    newest = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    with graph.connection() as conn:
        for n in range(count):
            stamp = (newest - timedelta(hours=count - 1 - n)).isoformat()
            conn.execute(
                "UPDATE memory_nodes SET created_at = ?, updated_at = ? WHERE id = ?",
                (stamp, stamp, prod_shape_id(f"memory-{slug}", n)),
            )
    return count


#: The three criteria counts the editor has to survive: under the cap, at it,
#: and the longest list in the database. Fixed ids, so a jest render and a
#: pytest assertion can name the same rows.
CRITERIA_CAP_COUNTS = (11, 12, CALIBRATION.largest_criteria_list)


def _add_criteria_cap_shape(session: Session, tickets: list) -> list:
    """One loregarden ticket at each criteria-cap boundary.

    Planted through `make_ticket`'s `acceptance_criteria` parameter rather than
    by assigning the column here: this module sits inside the root the
    ticket-content census scans, so an assignment would make it a writer the
    census demands a named exception for — and the factory already is one
    (lg-milestone-that-2250).

    Every writer refuses the 62-criterion row, which is the point: the 78 live
    tickets over the cap predate the guard and still have to be editable.

    Parented beside an existing primary-workspace ticket rather than from inside
    `build_prod_shape`'s workspace loop, so the scenario builder gains one
    statement and no branch — it sits on its complexity cap.
    """
    sibling = next(row for row in tickets if row[0] == PRIMARY_WORKSPACE)
    milestone_id = sibling[4]
    workspace_id = session.get(Ticket, sibling[1]).workspace_id
    planted = []
    for count in CRITERIA_CAP_COUNTS:
        ticket = make_ticket(
            session,
            workspace_id=workspace_id,
            ticket_id=prod_shape_id("criteria-cap", count),
            external_id=f"lg-criteria-cap-{count}",
            title=f"Criteria cap shape — {count} acceptance criteria",
            work_item_type=WorkItemType.FEATURE,
            parent_ticket_id=milestone_id,
            acceptance_criteria=[
                f"AC{n}: the {n}th thing this ticket asks for, written out at the length a "
                "real criterion runs to so the editor is rendered over real text"
                for n in range(1, count + 1)
            ],
        )
        planted.append(
            (PRIMARY_WORKSPACE, ticket.id, ticket.external_id, ticket.state, milestone_id)
        )
    return planted


def build_prod_shape(
    session: Session, *, graph_path: Callable[[str], Path | None] | None = None
) -> ProdShapeSummary:
    """Populate `session`'s database (and memory graphs, when `graph_path` names
    where they go) with the calibrated shape. Idempotent by id."""
    rng = random.Random(_RNG_SEED)
    all_tickets = []
    milestones = 0
    all_milestones: list[tuple[str, str]] = []
    for slug, ws in CALIBRATION.workspaces.items():
        workspace = make_workspace(session, slug=slug, repo_path=NO_REPO)
        prefix = ws.prefix
        ms_states = _states(CALIBRATION.milestone_states, ws.milestones, rng)
        ms_ids = []
        for n, state in enumerate(ms_states):
            ms = make_ticket(
                session,
                workspace_id=workspace.id,
                ticket_id=prod_shape_id(f"{slug}/milestone", n),
                external_id=f"{prefix}-m{n + 1}-{n + 1}",
                title=f"M{n + 1:02d} — {_title(rng).capitalize()}",
                work_item_type=WorkItemType.MILESTONE,
                state=state,
            )
            ms_ids.append(ms.id)
            all_milestones.append((ms.id, ms.title))
        milestones += len(ms_ids)

        rest = ws.tickets - ws.milestones
        weights = {t: sum(split.values()) for t, split in CALIBRATION.types.items()}
        total_weight = sum(weights.values())
        number = ws.milestones
        for kind, split in CALIBRATION.types.items():
            share = round(rest * weights[kind] / total_weight)
            for state in _states(split, share, rng):
                number += 1
                parent = ms_ids[number % len(ms_ids)]
                ticket = make_ticket(
                    session,
                    workspace_id=workspace.id,
                    ticket_id=prod_shape_id(f"{slug}/ticket", number),
                    external_id=f"{prefix}-m{(number % len(ms_ids)) + 1}-{number}",
                    title=_title(rng),
                    work_item_type=kind,
                    state=state,
                    parent_ticket_id=parent,
                )
                all_tickets.append((slug, ticket.id, ticket.external_id, state, parent))

    all_tickets += _add_criteria_cap_shape(session, all_tickets)
    initiatives = add_initiatives(session, all_milestones, all_tickets, prod_shape_id)
    findings = _add_findings(session, all_tickets, rng)
    documents = _add_documents(session, all_tickets, rng)
    # Its own stream, so adding the history did not reshuffle every row drawn after it.
    worked_runs, worked_artifacts = _add_worked_history(
        session, all_tickets, random.Random(_RNG_SEED + 1)
    )
    add_fallback_shape(
        session,
        make_workspace(session, slug=PRIMARY_WORKSPACE).id,
        lambda n: prod_shape_id("worked-run", n),
    )
    landings = _add_landings(session, all_tickets)
    ci_attempts = _add_ci_history(session, all_tickets)
    activity_events = add_activity(session, random.Random(_RNG_SEED + 2), prod_shape_id)
    agent_outcomes = add_agent_outcomes(session, prod_shape_id)
    tree = add_tree_shape(
        session,
        all_tickets,
        random.Random(_RNG_SEED + 3),
        prod_shape_id,
        scale=(len(all_tickets) + milestones) / TREE_CALIBRATION.tickets,
    )
    # Its own stream too, and after the worked history so it does not reshuffle
    # it: attempt history for every finished piece, which is what makes the
    # cycle unit measurable over the scenario at all (`prod_shape_cycles`).
    # After the nesting as well, and not only for the stream: pinning the
    # instances starts every finished piece's stages, and
    # `started_brick_children_guard` refuses a child hung under a started
    # brick, so the scenario nests first and starts second, as the real thing
    # does. Nothing between the two reads a run or an instance.
    cycles = add_cycle_history(session, all_tickets, random.Random(_RNG_SEED + 4), prod_shape_id)
    memory = {}
    if graph_path is not None:
        for slug, count in CALIBRATION.memory.items():
            path = graph_path(slug)
            if path is None:
                continue
            refs = [(ext, parent) for s, _id_, ext, _st, parent in all_tickets if s == slug]
            memory[slug] = _memory(MemoryGraphStore(path), slug, count, refs, rng)
    survey_sources = add_survey_shape(
        session,
        make_workspace(session, slug=SURVEY_WORKSPACE).id,
        [(id_, ext) for s, id_, ext, _st, _parent in all_tickets if s == SURVEY_WORKSPACE],
        prod_shape_id,
    )
    # Milestones are tree roots, and an entry is a root's PR.
    roots = sorted({p for s, _id, _ext, _st, p in all_tickets if s == MERGE_QUEUE_WORKSPACE})
    queue_roots = [(root, session.get(Ticket, root).external_id) for root in roots[:6]]
    merge_queue_entries = add_merge_queue_shape(
        session,
        make_workspace(session, slug=MERGE_QUEUE_WORKSPACE).id,
        queue_roots,
        prod_shape_id,
    )
    kept = next((id_, ext) for s, id_, ext, _st, _p in all_tickets if s == PRIMARY_WORKSPACE)
    canary_nights = add_canary_shape(
        session,
        {slug: make_workspace(session, slug=slug).id for slug in MEASURED_NIGHTS},
        kept,
        prod_shape_id,
    )
    # After the initiatives, which is what decides which tickets are in a plan
    # graph at all: the roll-up counts a loop only through filings on them.
    friction = add_friction_shape(session, all_tickets, prod_shape_id)
    # Two lanes held, so the queue's own surfaces (the Lanes board, the Machine
    # Floor) have someone working in them rather than an empty pool.
    occupied_lanes = add_lane_shape(session, all_tickets, prod_shape_id)
    # Last: other shapes look for a ticket that holds nothing yet.
    findings += add_invariant_findings(session, all_tickets, prod_shape_id)
    return ProdShapeSummary(
        tickets=len(all_tickets) + milestones,
        milestones=milestones,
        initiatives=initiatives,
        findings=findings,
        findings_on_finished=CALIBRATION.findings_on_finished,
        long_documents=documents,
        memory_records=memory,
        worked_runs=worked_runs,
        worked_artifacts=worked_artifacts,
        landings=landings,
        ci_attempts=ci_attempts,
        activity_events=activity_events,
        agent_outcomes=agent_outcomes,
        tree=tree,
        survey_sources=survey_sources,
        merge_queue_entries=merge_queue_entries,
        occupied_lanes=occupied_lanes,
        canary_nights=canary_nights,
        cycles=cycles,
        friction=friction,
    )


def _add_landings(session: Session, tickets: list) -> int:
    """Done tickets recorded as landed on their tree's integration branch.

    Live, read-only 2026-10-23: 80 of 474 `done` tickets carry a `landed_sha`.
    They are the rows the `land_verification_ran` invariant reads, and the
    scenario had none, so its "the first pass reports nothing" test would have
    passed because nothing was scanned rather than because the bound held — a
    zero that is the detector (lg-milestone-that-1419).

    Every one is dated BEFORE that invariant's `since`, which is what makes them
    the backlog the bound exists to leave alone. `resolved_at` is set explicitly
    rather than left to `make_ticket`, which stamps `utcnow()` for a resolved
    state: a landing dated today is a re-entry, and eighty of them is the
    finding wall the bound is for.
    """
    done = [row for row in tickets if row[3] is TicketState.DONE]
    wanted = round(len(done) * CALIBRATION.landed_done_share)
    on_base = round(wanted * CALIBRATION.on_base_landed_share)
    for n, (_slug, ticket_id, _ext, _state, parent_id) in enumerate(done[:wanted]):
        ticket = session.get(Ticket, ticket_id)
        parent = session.get(Ticket, parent_id) if parent_id else None
        ticket.landed_branch = f"{INTEGRATION_PREFIX}{parent.external_id if parent else 'orphan'}"
        # Forty hex, like a real sha: `landed_sha[:12]` is what a finding prints
        # and what a person pastes, so a shorter stand-in would not exercise it.
        ticket.landed_sha = (prod_shape_id("landing", n).replace("-", "") + "0" * 8)[:40]
        if n < on_base:
            ticket.on_base_sha = (prod_shape_id("on-base", n).replace("-", "") + "0" * 8)[:40]
        ticket.resolved_at = _EPOCH + timedelta(days=n % 40)
        session.add(ticket)
    session.commit()
    return min(wanted, len(done))


def _add_findings(session: Session, tickets: list, rng: random.Random) -> int:
    finished = [t for t in tickets if t[3] in CLOSED_TICKET_STATES]
    live = [t for t in tickets if t[3] in (TicketState.IN_PROGRESS, TicketState.BLOCKED)]
    # Several findings per ticket, one per (condition, stage) — the upsert key.
    targets = [finished[i % 34] for i in range(CALIBRATION.findings_on_finished)] + [
        live[i % 5] for i in range(CALIBRATION.findings_total - CALIBRATION.findings_on_finished)
    ]
    conditions = (
        ["stage_thrash"] * 6 + ["stalled_run"] * 2 + ["unbudgeted_repeat", "unsettled_stage"]
    )
    for n, (_slug, ticket_id, _ext, _state, _parent) in enumerate(targets):
        condition = conditions[n % len(conditions)]
        stage = _STAGES[n % len(_STAGES)]
        make_artifact(
            session,
            artifact_id=prod_shape_id("finding", n),
            ticket_id=ticket_id,
            kind=MonitorArtifactKind.FINDING.value,
            title=f"{condition}:{stage}:{n}",
            content=_finding_payload(rng, condition, stage, n),
        )
    return len(targets)


def _add_documents(session: Session, tickets: list, rng: random.Random) -> int:
    count = CALIBRATION.long_documents
    for n in range(count):
        _slug, ticket_id, ext, _state, _parent = tickets[(n * 13) % len(tickets)]
        title = f"Plan — {_title(rng)}"
        make_artifact(
            session,
            artifact_id=prod_shape_id("plan", n),
            ticket_id=ticket_id,
            kind="plan",
            title=title,
            content={
                "ticket": ext,
                "document": long_markdown(rng, title, 6),
                "task_count": rng.randint(3, 14),
                "steps": [_title(rng) for _ in range(6)],
                "left_out": [_title(rng) for _ in range(3)],
            },
        )
        make_artifact(
            session,
            artifact_id=prod_shape_id("review", n),
            ticket_id=ticket_id,
            kind="review",
            title=f"Review — {ext}",
            content={
                "verdict": rng.choice(["pass", "needs_rework"]),
                "summary": long_markdown(rng, "Summary", 1),
                "findings": [
                    {"title": _title(rng), "detail": long_markdown(rng, "Detail", 1)}
                    for _ in range(3)
                ],
            },
        )
    return count * 2


#: The worked ticket's pipeline: (stage, lanes as (agent, skill), statuses per
#: attempt). One lane with several statuses retries; several lanes fan out. The
#: same stage after another is a revisit — implement and review both come back,
#: as they do live when verify or a reviewer sends work back.
_WORKED_PIPELINE: list[tuple[str, list[tuple[str, str]], list[RunStatus]]] = [
    ("triage", [("ticket_scoper", "")], [RunStatus.SUCCEEDED]),
    (
        "plan",
        [("planner", f"plan-{lens}") for lens in ("simplest", "risk", "seams", "user", "ops")],
        [RunStatus.SUCCEEDED] * 5,
    ),
    ("ui-design", [("ui-design-decision", "")], [RunStatus.SUCCEEDED]),
    ("plan-synthesis", [("planner", "plan-synthesis")], [RunStatus.SUCCEEDED]),
    ("spec", [("spec", "")], [RunStatus.FAILED, RunStatus.SUCCEEDED]),
    ("test-design", [("test_designer", "")], [RunStatus.SUCCEEDED]),
    ("test-break", [("test_breaker", "")], [RunStatus.FAILED, RunStatus.SUCCEEDED]),
    (
        "implement",
        [("backend_implementer", "")],
        [RunStatus.FAILED, RunStatus.FAILED, RunStatus.SUCCEEDED],
    ),
    ("verify", [("verifier", "")], [RunStatus.SUCCEEDED]),
    ("implement", [("backend_implementer", "")], [RunStatus.FAILED, RunStatus.SUCCEEDED]),
    ("verify", [("verifier", "")], [RunStatus.FAILED, RunStatus.SUCCEEDED]),
    (
        "review",
        [
            (agent, "")
            for agent in ("static_qa", "architecture_reviewer", "security_reviewer", "visual_qa")
        ],
        [RunStatus.SUCCEEDED, RunStatus.SUCCEEDED, RunStatus.SUCCEEDED, RunStatus.FAILED],
    ),
    ("implement", [("backend_implementer", "")], [RunStatus.SUCCEEDED]),
    (
        "review",
        [
            (agent, "")
            for agent in ("static_qa", "architecture_reviewer", "security_reviewer", "visual_qa")
        ],
        [RunStatus.SUCCEEDED] * 4,
    ),
    ("gate", [("gatekeeper", "")], [RunStatus.FAILED, RunStatus.FAILED, RunStatus.SUCCEEDED]),
]


def _handoff_pair(n: int) -> tuple[str, str]:
    """The agents of the worked pipeline's `n`th transition, wrapping round."""
    agents = [lanes[0][0] for _stage, lanes, _statuses in _WORKED_PIPELINE] + ["gatekeeper"]
    i = n % (len(agents) - 1)
    return agents[i], agents[i + 1]


#: Work-output kinds the filler draws from, weighted toward the live mix.
_WORKED_FILLER = ["evidence", "test", "handoff", "review", "spec", "source_analysis", "test_spec"]


def _add_worked_history(session: Session, tickets: list, rng: random.Random) -> tuple[int, int]:
    """One in-progress ticket worked to the live p90: runs grouped into stage
    visits with retries, fan-outs and revisits, and an artifact feed of the
    same size and system share as production.

    Every row is stamped inside its run's window, so the Timeline places it as
    it would a live row. About half the work outputs carry their run, as live
    rows written before attach_artifact recorded one do not.
    """
    # Idempotent like the rest of the scenario: a rebuild reuses the ticket the
    # first build chose, rather than picking another now that this one has rows.
    first_run = session.get(AgentRun, prod_shape_id("worked-run", 0))
    if first_run is not None:
        ticket_id = first_run.ticket_id
        ext = session.get(Ticket, ticket_id).external_id
    else:
        with_artifacts = {row.ticket_id for row in session.exec(select(Artifact)).all()}
        _slug, ticket_id, ext, _state, _parent = next(
            row
            for row in tickets
            if row[0] == PRIMARY_WORKSPACE
            and row[3] == TicketState.IN_PROGRESS
            and row[1] not in with_artifacts
        )
    workspace_id = session.get(Ticket, ticket_id).workspace_id
    clock = _EPOCH + timedelta(days=10)
    run_n = 0
    rows: list[dict] = []
    for stage_n, (stage, lanes, statuses) in enumerate(_WORKED_PIPELINE):
        rows.append(
            {
                "kind": StageBudgetArtifactKind.DISPATCH.value,
                "title": f"stage-dispatch:{stage}",
                "at": clock - timedelta(seconds=5),
                "system": True,
            }
        )
        parallel = len(lanes) > 1
        visit_start = clock
        for attempt, status in enumerate(statuses):
            agent, skill = lanes[attempt % len(lanes)]
            start = visit_start if parallel else clock
            finish = start + timedelta(minutes=rng.randint(2, 25))
            run = make_agent_run(
                session,
                workspace_id=workspace_id,
                ticket_id=ticket_id,
                run_id=prod_shape_id("worked-run", run_n),
                run_code=f"run_w{run_n:05d}",
                agent_id=agent,
                skill_name=skill,
                stage_key=stage,
                status=status,
                command="",
                stdout="",
                stderr="Traceback (most recent call last):\n  ...\nAssertionError: gate failed"
                if status == RunStatus.FAILED
                else "",
                created_at=start,
                started_at=start,
                finished_at=finish,
            )
            run_n += 1
            mid = start + (finish - start) / 2
            rows.append(
                {
                    "kind": ArtifactKind.CONTEXT.value,
                    "title": RUN_CONTEXT_ARTIFACT_TITLE,
                    "run": run.id,
                    "at": start,
                    "system": True,
                }
            )
            rows.append(
                {
                    "kind": ArtifactKind.LOG.value,
                    "title": run_log_artifact_title(run.run_code),
                    "run": run.id,
                    "at": finish,
                    "system": True,
                }
            )
            verdict = "fail" if status == RunStatus.FAILED else "pass"
            rows.append(
                {
                    "kind": ArtifactKind.CONTEXT.value,
                    "title": f"Stage report — {stage} ({agent})",
                    "run": run.id if run_n % 2 else None,
                    "at": finish,
                    "content": {
                        "stage_key": stage,
                        "status": verdict,
                        "confidence": round(rng.uniform(0.7, 0.95), 2),
                    },
                }
            )
            if status == RunStatus.FAILED:
                rows.append(
                    {
                        "kind": "error",
                        "title": f"{stage} failed — {agent}",
                        "at": finish,
                        "content": {
                            "stage_key": stage,
                            "message": long_markdown(rng, "Failure", 1),
                        },
                    }
                )
            if parallel and skill.startswith("plan-"):  # each planning lens writes its plan
                rows.append(
                    {
                        "kind": ArtifactKind.PLAN.value,
                        "title": f"Plan ({skill}) — {ext}",
                        "run": run.id,
                        "at": mid,
                        "content": {
                            "verdict": _title(rng),
                            "steps": [_title(rng) for _ in range(5)],
                        },
                    }
                )
            clock = max(clock, finish + timedelta(minutes=1))
        sender, receiver = _handoff_pair(stage_n)
        rows.append(
            {
                "kind": "handoff",
                "title": f"handoff {sender} → {receiver}",
                "at": clock - timedelta(seconds=30),
                "content": handoff_doc(
                    seed=f"worked-handoff-{stage_n}",
                    ext=ext,
                    from_agent=sender,
                    to_agent=receiver,
                    item_names=[_title(rng) for _ in range(3)],
                    evidence=f"{stage} finished: {verdict}",
                ),
            }
        )

    # Trim bookkeeping to the live share — run-log pointers go first, as live
    # runs that never streamed a line have none — then fill work outputs to the
    # live size, each stamped inside some run's window.
    system_budget = round(CALIBRATION.worked_artifacts * CALIBRATION.worked_system_share)
    system = [row for row in rows if row.get("system")]
    work = [row for row in rows if not row.get("system")]
    surplus = max(0, len(system) - system_budget)
    pointers = [row for row in system if row["kind"] == ArtifactKind.LOG.value]
    dropped = {id(row) for row in pointers[::2][:surplus]}
    system = [row for row in system if id(row) not in dropped]
    runs = session.exec(select(AgentRun).where(AgentRun.ticket_id == ticket_id)).all()
    n = 0
    while len(system) + len(work) < CALIBRATION.worked_artifacts:
        run = runs[n % len(runs)]
        kind = _WORKED_FILLER[n % len(_WORKED_FILLER)]
        title = _title(rng)
        summary = long_markdown(rng, "Summary", 1)
        sender, receiver = _handoff_pair(n)
        work.append(
            {
                "kind": kind,
                "title": f"handoff {sender} → {receiver}"
                if kind == ArtifactKind.HANDOFF
                else f"{kind.replace('_', ' ').capitalize()} — {title}",
                "at": run.started_at + (run.finished_at - run.started_at) / 3,
                "content": handoff_doc(
                    seed=f"worked-filler-{n}",
                    ext=ext,
                    from_agent=sender,
                    to_agent=receiver,
                    item_names=[title],
                    evidence=summary,
                )
                if kind == ArtifactKind.HANDOFF
                else {"summary": summary},
            }
        )
        n += 1

    for i, row in enumerate(system + work):
        make_artifact(
            session,
            artifact_id=prod_shape_id("worked-artifact", i),
            ticket_id=ticket_id,
            run_id=row.get("run"),
            kind=row["kind"],
            title=row["title"],
            content=row.get("content", {}),
            created_at=row["at"],
        )
    return run_n, len(system) + len(work)


#: Live had 0 CI results and 0 auto-fix attempts on 2026-10-12, the day the loop
#: began to run, so there is nothing to calibrate from yet. The scenario carries
#: one ticket at the loop's limit instead: four commits, ci_retry_limit (3)
#: charged fix turns, and a refusal between them, ending green. Each entry is a
#: commit's result and the attempts it armed: (status, summary, completed after).
_CI_FAILURE = "1 failing check(s): server-tests"
_CI_HISTORY: list[tuple[CIStatus, str | None, list[tuple[AutoFixStatus, int, str]]]] = [
    (
        CIStatus.FAILING,
        _CI_FAILURE,
        [(AutoFixStatus.FAILED, 1, "CI failing at {next} after the fix")],
    ),
    (
        CIStatus.FAILING,
        "2 failing check(s): server-tests, client-tests",
        [
            (
                AutoFixStatus.REFUSED,
                2,
                "the pull request's head {sha} is not the local loregarden/{ext} ({next}); "
                "a fix built here would not apply to it",
            ),
            (AutoFixStatus.FAILED, 2, "the fix turn finished without a new commit"),
        ],
    ),
    (
        CIStatus.NEVER_STARTED,
        "3 failing check(s): Server, Client, Gates (PR diff). GitHub refused to run them: "
        "The job was not started because recent account payments have failed or your spending "
        "limit needs to be increased. Please check the 'Billing & plans' section in your settings",
        # Nothing is armed: a refusal dispatches no fix turn, which is the point
        # of the verdict. Carried so the sandbox can show the state — without a
        # row here, `Never ran` is a reading nobody sees before GitHub does it.
        [],
    ),
    (
        CIStatus.FAILING,
        _CI_FAILURE,
        [(AutoFixStatus.SUCCEEDED, 3, "CI passing at {next} after the fix")],
    ),
    (CIStatus.PASSING, None, []),
]


def ci_history_ticket(session: Session) -> str | None:
    """The ticket carrying the scenario's CI history, once it is built."""
    result = session.get(CIRunResult, prod_shape_id("ci-result", 0))
    return result.ticket_id if result else None


def _add_ci_history(session: Session, tickets: list) -> int:
    """A standalone done ticket's CI results and auto-fix attempts; returns the attempts.

    Standalone, because only a ticket that publishes its own branch gets fix
    turns: a tree's tickets ship in its integration branch's PR.
    """
    workspace_id = session.get(
        Ticket, next(row[1] for row in tickets if row[0] == PRIMARY_WORKSPACE)
    ).workspace_id
    ticket = make_ticket(
        session,
        workspace_id=workspace_id,
        ticket_id=prod_shape_id("ci-ticket", 0),
        external_id="lg-900",
        title="Retry flaky CI on the ticket's own pull request",
        work_item_type=WorkItemType.BUG,
        state=TicketState.DONE,
        # Before the three-week pace window the sprint forecast reads, so the
        # history does not move the scenario's throughput.
        resolved_at=_EPOCH - timedelta(days=1),
    )
    ticket_id = ticket.id
    shas = [prod_shape_id("ci-sha", n).replace("-", "") for n in range(len(_CI_HISTORY) + 1)]
    clock = _EPOCH + timedelta(days=12)
    attempts = 0
    for n, (status, summary, armed) in enumerate(_CI_HISTORY):
        session.merge(
            CIRunResult(
                id=prod_shape_id("ci-result", n),
                workspace_id=ticket.workspace_id,
                ticket_id=ticket_id,
                status=status,
                provider="github_actions",
                head_sha=shas[n],
                pr_number=812,
                logs_url="https://github.com/laazer/loregarden/pull/812",
                failure_summary=summary,
                created_at=clock,
                updated_at=clock + timedelta(minutes=9),
            )
        )
        for attempt_status, number, text in armed:
            started = clock + timedelta(minutes=10 + attempts)
            session.merge(
                AutoFixAttempt(
                    id=prod_shape_id("ci-attempt", attempts),
                    ci_run_result_id=prod_shape_id("ci-result", n),
                    attempt_number=number,
                    status=attempt_status,
                    result_summary=text.format(
                        sha=shas[n][:12], next=shas[n + 1][:12], ext=ticket.external_id
                    ),
                    created_at=started,
                    completed_at=started
                    + timedelta(minutes=0 if attempt_status is AutoFixStatus.REFUSED else 31),
                )
            )
            attempts += 1
        clock += timedelta(hours=2)
    session.commit()
    return attempts
