"""The scenario's friction roll-up: the volume the Friction tab was designed for.

No friction record exists in any database yet, so these proportions are measured
from the nearest typed agent-filed records on the live database, read-only
2026-12-15: `monitor_finding` collapses 818 rows into 53 distinct titles, and
`rework_feedback` 806 into 18. Applied to the largest initiative's 376-ticket
subtree that is ~50 loops over its 4 workspaces, with ~45 evidence records on
the largest. If the real filing rate differs by an order of magnitude, the
per-group cap (12 rows) and the unconditional filter are the two panel decisions
that move.

Every panel decision is only exercised at that volume — the grouping, the 12-row
cap's "Show all" control, the filter that is present at every volume — and a
fixture of three loops proves none of them. The two SINGLE records matter as
much as the fifty: without one not-actionable record and one `unclassified`
loop, the incomplete line above the groups and the seventh role are states no
prod-shape read ever reaches.

Loops are filed against the tickets of whichever initiative holds the most of
them, so the roll-up read over the scenario answers at volume for one
initiative rather than spreading fifty loops over several.

Split from `prod_shape` (near its size cap); `build_prod_shape` calls it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel
from sqlmodel import Session, select

from loregarden.models.domain import InitiativeMember, Ticket, WorkItemType
from loregarden.models.domain.friction_enums import ALLOWED_EXITS, FrictionRole
from loregarden.models.domain.friction_tables import FrictionEvidence, FrictionLoop
from loregarden.services.friction.record import loop_key_for


class FrictionCalibration(BaseModel):
    """The proportions the scenario reproduces. Re-measure, and re-date, when
    the real filing rate drifts — a stale shape is a fixture again."""

    #: Its own date: the figures are a collapse ratio read off the nearest typed
    #: records, not off friction rows, which do not exist yet anywhere.
    measured_on: str
    #: What it was measured FROM, so the next hand can re-run the same read.
    measured_from: str
    loops: int
    #: Owner workspaces the loops name; the panel's group count.
    workspace_groups: int
    #: Evidence records on the largest loop.
    largest_loop_evidence: int
    #: Loops in the largest group. Over the 12-row cap, or the "Show all <n>
    #: loops in <workspace>" control is unreachable at the designed volume.
    largest_group_loops: int
    #: Records naming no outside judge or no improvement metric. At least one,
    #: or the line above the groups is a state nothing reaches.
    not_actionable: int
    #: Loops filed as `unclassified`. At least one, for the same reason.
    unclassified_loops: int


FRICTION_CALIBRATION = FrictionCalibration(
    measured_on="2026-12-15",
    measured_from=(
        "the live database's nearest typed agent-filed records, read-only: 818 monitor_finding "
        "rows over 53 distinct titles and 806 rework_feedback rows over 18, that collapse ratio "
        "applied to init-tinkercg-build-1's 376-ticket subtree across 4 workspaces"
    ),
    loops=53,
    workspace_groups=4,
    largest_loop_evidence=45,
    largest_group_loops=20,
    not_actionable=4,
    unclassified_loops=2,
)


class FrictionSummary(BaseModel):
    """What `build_prod_shape` built, counted from the rows it wrote."""

    loops: int
    workspace_groups: int
    largest_loop_evidence: int
    largest_group_loops: int
    not_actionable: int
    unclassified_loops: int


_EPOCH = datetime(2026, 11, 1, tzinfo=timezone.utc)

#: The owner workspaces the loops name, largest group first. Real slugs, because
#: the write path refuses one that names no workspace (R7) and a group heading
#: nobody owns is the failure that refusal exists to stop.
_OWNERS = ("loregarden", "blobert", "lore-eden", "loremaker")

_SUBJECTS = (
    "the stage boundary reruns gates the previous stage already passed",
    "the implementer re-pastes the plan into its own first turn",
    "the operator starts the follow-up stage by hand",
    "the verifier reads the ticket's criteria out of the description again",
    "a landing waits for someone to notice the merge queue stopped",
    "the reaper keeps dirty checkouts nobody claimed",
    "the spec stage restates the prior art the triage stage already read",
    "a worktree is removed by hand after the canary passes",
    "the reviewer re-runs the gate locally to see what it examined",
    "the planner is told the same file list the plan already names",
    "a blocked ticket is requeued by hand once its prerequisite lands",
)


def _loop_name(index: int) -> str:
    """A distinct sentence per loop. Identity is the loop, so a repeated name
    would merge two of them and the scenario would be short of its count."""
    subject = _SUBJECTS[index % len(_SUBJECTS)]
    return f"{subject} (lane {index // len(_SUBJECTS) + 1})"


def _initiative_tickets(session: Session, tickets: list) -> list[tuple[str, str]]:
    """The scenario tickets of whichever initiative holds the most of them.

    Both ways a ticket joins a plan: under a milestone the initiative owns, and
    by membership. Returns (ticket_id, external_id) in a stable order.
    """
    owners: dict[str, str] = {}
    for milestone in session.exec(
        select(Ticket).where(Ticket.work_item_type == WorkItemType.MILESTONE)
    ).all():
        if milestone.parent_ticket_id:
            owners[milestone.id] = milestone.parent_ticket_id
    members = {
        row.ticket_id: row.initiative_id for row in session.exec(select(InitiativeMember)).all()
    }

    by_initiative: dict[str, list[tuple[str, str]]] = {}
    for _slug, ticket_id, external_id, _state, parent in tickets:
        initiative = members.get(ticket_id) or owners.get(parent or "")
        if initiative:
            by_initiative.setdefault(initiative, []).append((ticket_id, external_id))
    if not by_initiative:
        return [(ticket_id, ext) for _s, ticket_id, ext, _st, _p in tickets]
    return max(by_initiative.values(), key=len)


def add_friction_shape(
    session: Session, tickets: list, prod_shape_id: Callable[[str, int], str]
) -> FrictionSummary:
    """Seed `FRICTION_CALIBRATION` over the scenario. Idempotent by id.

    `tickets` is the scenario's (slug, id, external_id, state, parent) rows.
    Rows are written directly rather than through `record_friction`: the shape
    needs 45 filings on one loop with stamped timestamps, which the service
    would give the same clock read, and the orderings this panel is read over
    are exactly what equal timestamps fail to exercise.
    """
    pool = _initiative_tickets(session, tickets)
    if not pool:
        return FrictionSummary(
            loops=0,
            workspace_groups=0,
            largest_loop_evidence=0,
            largest_group_loops=0,
            not_actionable=0,
            unclassified_loops=0,
        )

    # Group sizes, largest first: the first is over the 12-row cap by
    # construction, and the rest share what is left.
    sizes = [FRICTION_CALIBRATION.largest_group_loops]
    remaining = FRICTION_CALIBRATION.loops - sizes[0]
    others = FRICTION_CALIBRATION.workspace_groups - 1
    for n in range(others):
        sizes.append(remaining // others + (1 if n < remaining % others else 0))

    evidence_rows = 0
    owners_used: set[str] = set()
    per_group: list[int] = []
    not_actionable = unclassified = 0
    index = 0
    for group, size in enumerate(sizes):
        owner = _OWNERS[group % len(_OWNERS)]
        owners_used.add(owner)
        per_group.append(size)
        for _ in range(size):
            # Every fourth loop is short an answer (the line above the groups),
            # and every twenty-fifth fits no role (the seventh member).
            missing_metric = (
                index % 13 == 3 and not_actionable < FRICTION_CALIBRATION.not_actionable
            )
            role = (
                FrictionRole.UNCLASSIFIED
                if index % 25 == 7 and unclassified < FRICTION_CALIBRATION.unclassified_loops
                else list(FrictionRole)[index % (len(FrictionRole) - 1)]
            )
            name = _loop_name(index)
            seen = _EPOCH + timedelta(hours=index * 7)
            loop_id = prod_shape_id("friction-loop", index)
            if session.get(FrictionLoop, loop_id) is None:
                session.add(
                    FrictionLoop(
                        id=loop_id,
                        loop_key=loop_key_for(name),
                        loop=name,
                        role=role,
                        proposed_exit=ALLOWED_EXITS[role][index % len(ALLOWED_EXITS[role])],
                        why_not_earlier=(
                            "the cheaper exits on this ladder were tried over the last three runs"
                        ),
                        outside_judge="the gate's own exit status on a rerun of the same commit",
                        improvement_metric=(
                            "" if missing_metric else "person-minutes spent on this loop per week"
                        ),
                        proposed_owner_workspace=owner,
                        actionable=not missing_metric,
                        first_seen_at=seen,
                        last_seen_at=seen,
                    )
                )
            # The largest loop carries the measured maximum; the rest taper, so
            # the Evidence column has a real distribution to sort by.
            filings = (
                FRICTION_CALIBRATION.largest_loop_evidence if index == 0 else 1 + (index * 3) % 9
            )
            for n in range(filings):
                row_id = prod_shape_id("friction-evidence", index * 100 + n)
                if session.get(FrictionEvidence, row_id) is not None:
                    continue
                ticket_id, _external = pool[(index * 7 + n) % len(pool)]
                session.add(
                    FrictionEvidence(
                        id=row_id,
                        loop_id=loop_id,
                        ticket_id=ticket_id,
                        run_id=prod_shape_id("friction-run", index * 100 + n)[:8],
                        what_was_manual=(
                            "re-ran the same workspace gate by hand after the boundary failed it"
                        ),
                        should_the_system_have_handled_it=True,
                        disagreement="",
                        created_at=seen + timedelta(minutes=n * 11),
                    )
                )
                evidence_rows += 1
            not_actionable += int(missing_metric)
            unclassified += int(role is FrictionRole.UNCLASSIFIED)
            index += 1
    session.commit()
    return FrictionSummary(
        loops=index,
        workspace_groups=len(owners_used),
        largest_loop_evidence=FRICTION_CALIBRATION.largest_loop_evidence,
        largest_group_loops=max(per_group),
        not_actionable=not_actionable,
        unclassified_loops=unclassified,
    )
