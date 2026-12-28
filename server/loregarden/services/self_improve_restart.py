"""Detect when Loregarden can safely restart during self-improvement workflows."""

from __future__ import annotations

from datetime import datetime, timezone

from loregarden.config import settings
from loregarden.mcp.shaped_errors import UnknownWorkspaceSlug
from loregarden.models.domain import (
    AgentRun,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    StageStatus,
    Ticket,
    Workspace,
)
from loregarden.models.domain.status_groups import IN_PROGRESS_RUN_STATUSES
from loregarden.services.drain import begin_drain, end_drain, wait_for_quiescence
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.reload_sentinel import RELOAD_SENTINEL, SELF_IMPROVE_WORKSPACE
from loregarden.services.reload_survivors import CutShort, work_a_restart_cuts_short
from loregarden.services.runs.run_concurrency import (
    ORCHESTRATION_LEASE,
    orchestration_lease_expired,
)
from loregarden.services.runs.run_lease import run_has_local_supervisor
from loregarden.services.runs.run_service import fail_stale_handoff_runs
from loregarden.services.studio_routing import is_agentless_stage
from loregarden.services.tree_publish_claims import claims_here
from sqlmodel import Session, col, select


class ReloadBlockedError(RuntimeError):
    """Raised when a reload would kill work that is currently in flight."""

    def __init__(self, blockers: list[str], detail: dict) -> None:
        super().__init__(", ".join(blockers) or "reload blocked")
        self.blockers = blockers
        self.detail = detail


def _human_gate_ticket_payload(
    session: Session,
    ticket: Ticket,
    orch: OrchestrationService,
) -> dict | None:
    if ticket.workflow_stage_status != StageStatus.AWAITING:
        return None

    _instance, stages = orch._resolve_stages(ticket)
    if not stages:
        return None

    stage_key = ticket.workflow_stage_key
    stage_def = next((stage for stage in stages if stage.key == stage_key), None)
    if not stage_def or not is_agentless_stage(stage_def):
        return None

    return {
        "ticket_id": ticket.id,
        "external_id": ticket.external_id,
        "title": ticket.title,
        "workflow_stage_key": stage_key,
        "workflow_stage_status": ticket.workflow_stage_status.value,
        "revision": ticket.revision,
        "restart_key": f"{ticket.id}:{stage_key}:{ticket.revision}",
    }


def _workspace_or_error(session: Session, workspace_slug: str) -> Workspace:
    workspace = session.exec(select(Workspace).where(Workspace.slug == workspace_slug)).first()
    if not workspace:
        raise UnknownWorkspaceSlug(workspace_slug)
    return workspace


def _last_heard(row: AgentRun | OrchestrationRun) -> datetime | None:
    """When this row last told the control plane anything; naive stamps are UTC."""
    stamp = row.last_seen_at or row.started_at or row.created_at
    if stamp is None:
        return None
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=timezone.utc)


def _silent_outside(
    session: Session,
    runs: list[AgentRun],
    orchestrations: list[OrchestrationRun],
    *,
    now: datetime,
) -> tuple[list[AgentRun], list[OrchestrationRun]]:
    """In-flight work that has said nothing for longer than the lease.

    A restart cannot kill it: it runs in another process, which is why the drain
    a shutdown takes does not wait on it either (`run_is_locally_supervised`).
    Waiting on it while it talks is still kept, so a reload never lands between
    an external stage's calls. Waiting on it once it has gone quiet held a
    follow-main reload for a day: orch_6868b8 (lg-milestone-that-776), whose
    Claude Code session last spoke at a stage start and never again, while
    nothing landed after it reached the server. Its run is not this function's
    to reap (it has no local supervisor to have died); only the reload stops waiting.

    `ORCHESTRATION_LEASE` is the silence after which a lane stops counting an
    orchestration as alive; the same silence stops it holding the reload.

    A *builtin* orchestration past that lease does not hold it either. Waiting
    on one this server drives is normally right — the restart is what would kill
    it — but a driver that has stopped advancing is already dead by the lane's
    own reckoning, and the lease sweep is about to fail it. Waiting on it froze
    all six lanes for the full hold: orch_9b17fc went RUNNING at 07:59 on
    2026-12-13 with its plan stage done, never renewed, and started no agent,
    while 17 entries sat queued behind five idle lanes and the reload it blocked
    was the thing that would have cleared it. The lane's own predicate decides
    it, not `quiet` alone: `orchestration_lease_expired` vetoes on a live agent
    anywhere in the subtree and counts a just-finished child as activity, which
    is what keeps a healthy run mid-handoff out of this list.
    """

    def quiet(row: AgentRun | OrchestrationRun) -> bool:
        heard = _last_heard(row)
        return heard is not None and now - heard > ORCHESTRATION_LEASE

    by_id = {orch.id: orch for orch in orchestrations}

    def silent_run(run: AgentRun) -> bool:
        # A recorded handoff pid is this machine's own evidence; the stale-handoff
        # reaper judges those, and one still alive is work in flight.
        if run_has_local_supervisor(run) or run.handoff_pid is not None or not quiet(run):
            return False
        parent = by_id.get(run.orchestration_run_id or "")
        return parent is None or quiet(parent)

    silent_runs = [run for run in runs if silent_run(run)]
    silent_ids = {run.id for run in silent_runs}
    live_parents = {run.orchestration_run_id for run in runs if run.id not in silent_ids}
    silent_orchestrations = [
        orch
        for orch in orchestrations
        if orch.id not in live_parents
        and (
            quiet(orch)
            if orch.driver is not OrchestrationDriver.BUILTIN_AUTOPILOT
            else orchestration_lease_expired(session, orch)
        )
    ]
    return silent_runs, silent_orchestrations


def _not_waited_on(runs: list[AgentRun], orchestrations: list[OrchestrationRun]) -> list[str]:
    """Why each quiet row stopped holding the reload, for the follow-main status.

    "outside this server" is the external case; a builtin orchestration lands
    here because its own driver stopped advancing it, which reads differently to
    an operator deciding whether the reload is safe.
    """

    def line(row: AgentRun | OrchestrationRun, where: str) -> str:
        heard = _last_heard(row)
        since = heard.strftime("%Y-%m-%d %H:%MZ") if heard else "never"
        return f"{row.run_code} {where} and has been silent since {since}"

    outside = "runs outside this server"
    lines = [line(run, outside) for run in runs]
    lines += [
        line(
            orch,
            "its driver has stopped advancing it"
            if orch.driver is OrchestrationDriver.BUILTIN_AUTOPILOT
            else outside,
        )
        for orch in orchestrations
    ]
    return lines


def _in_flight_state(session: Session) -> dict:
    """Work a restart would kill. Shared by the watcher's poll and the manual reload.

    Counted in every workspace, not only the one being reloaded: there is one
    server process, and the builtin driver of a loremaker ticket dies with it as
    surely as loregarden's own. Scoping this to the reloaded workspace is how a
    follow-main reload onto #941 killed lmkr-execution-leaves-11's driver
    mid-implement, and its orchestration lapsed half an hour later.
    """
    # A dead terminal-handoff run is not work a restart would kill — and left
    # unreaped it deadlocks the watcher: the restart that would recover it is
    # blocked by it. The watcher polls this continuously, so reaping here keeps
    # phantom handoff runs from wedging the whole self-improve loop.
    fail_stale_handoff_runs(session)
    active_agent_runs = list(
        session.exec(
            select(AgentRun).where(
                col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES),
            )
        ).all()
    )
    active_orchestrations = list(
        session.exec(
            select(OrchestrationRun).where(
                OrchestrationRun.status == OrchestrationRunStatus.RUNNING,
            )
        ).all()
    )
    running_workflow_tickets = list(
        session.exec(
            select(Ticket).where(Ticket.workflow_stage_status == StageStatus.RUNNING)
        ).all()
    )

    silent_runs, silent_orchestrations = _silent_outside(
        session, active_agent_runs, active_orchestrations, now=datetime.now(timezone.utc)
    )
    quiet_ids = {run.id for run in [*silent_runs, *silent_orchestrations]}
    active_agent_runs = [run for run in active_agent_runs if run.id not in quiet_ids]
    active_orchestrations = [run for run in active_orchestrations if run.id not in quiet_ids]
    # A ticket's running stage is that silent work's stage, unless live work holds it too.
    live_tickets = {run.ticket_id for run in [*active_agent_runs, *active_orchestrations]}
    silent_tickets = {
        run.ticket_id for run in [*silent_runs, *silent_orchestrations]
    } - live_tickets
    running_workflow_tickets = [
        ticket for ticket in running_workflow_tickets if ticket.id not in silent_tickets
    ]

    # A tree publish is a thread of this process, with no run row: before its
    # claim was counted, a reload cut 817's land verification short unseen.
    tree_publishes = _tree_publishes(session)

    blockers: list[str] = []
    if active_agent_runs:
        blockers.append("active_agent_runs")
    if active_orchestrations:
        blockers.append("active_orchestrations")
    if running_workflow_tickets:
        blockers.append("running_workflow_stages")
    if tree_publishes:
        blockers.append("tree_publishes")

    cut_short = work_a_restart_cuts_short(
        session,
        runs=active_agent_runs,
        orchestrations=active_orchestrations,
        tickets=running_workflow_tickets,
        tree_publishes=tree_publishes,
    )
    return {
        "blockers": blockers,
        "all_survive": not cut_short,
        "waiting_on": _waiting_on(session, cut_short),
        "not_waited_on": _not_waited_on(silent_runs, silent_orchestrations),
        "active_agent_runs": [
            {
                "id": run.id,
                "run_code": run.run_code,
                "ticket_id": run.ticket_id,
                "stage_key": run.stage_key,
                "status": run.status.value,
            }
            for run in active_agent_runs
        ],
        "active_orchestrations": [
            {
                "id": run.id,
                "run_code": run.run_code,
                "ticket_id": run.ticket_id,
                "status": run.status.value,
            }
            for run in active_orchestrations
        ],
        "running_workflow_tickets": [
            {
                "ticket_id": ticket.id,
                "external_id": ticket.external_id,
                "workflow_stage_key": ticket.workflow_stage_key,
            }
            for ticket in running_workflow_tickets
        ],
        "tree_publishes": tree_publishes,
    }


def _waiting_on(session: Session, cut_short: CutShort) -> list[dict]:
    """That work as a person names it: one line per ticket, and one for chat turns.

    A ticket's publish outranks its stage, and its stage outranks a bare run or
    driver: the first is the most exact thing to say about it.
    """
    doing: dict[str, str] = {}
    for publish in cut_short.tree_publishes:
        doing.setdefault(publish["root_id"], "publishing")
    for ticket in cut_short.tickets:
        doing.setdefault(ticket.id, f"at {ticket.workflow_stage_key}")
    for run in cut_short.runs:
        if run.ticket_id:
            doing.setdefault(run.ticket_id, f"at {run.stage_key}" if run.stage_key else "running")
    for orch in cut_short.orchestrations:
        if orch.ticket_id:
            doing.setdefault(orch.ticket_id, "between stages")
    lines = []
    for ticket_id, what in doing.items():
        ticket = session.get(Ticket, ticket_id)
        name = ticket.external_id if ticket is not None else ticket_id
        lines.append({"ticket_id": ticket_id, "external_id": name, "doing": what})
    if loose := sum(1 for run in cut_short.runs if not run.ticket_id):
        turns = "a chat turn" if loose == 1 else f"{loose} chat turns"
        lines.append({"ticket_id": "", "external_id": "", "doing": turns})
    return lines


def _tree_publishes(session: Session) -> list[dict]:
    """The tree publishes running in this process, named by their root."""
    publishes = []
    for claim in claims_here(session):
        root = session.get(Ticket, claim.root_id)
        publishes.append(
            {
                "root_id": claim.root_id,
                "external_id": root.external_id if root is not None else claim.root_id,
                "started_at": claim.started_at.isoformat(),
            }
        )
    return publishes


def evaluate_self_improve_restart(
    session: Session,
    *,
    workspace_slug: str = SELF_IMPROVE_WORKSPACE,
) -> dict:
    """Return whether the dev server may restart for a human-triage handoff."""
    workspace = _workspace_or_error(session, workspace_slug)

    orch = OrchestrationService(session)
    tickets = list(session.exec(select(Ticket).where(Ticket.workspace_id == workspace.id)).all())

    human_gate_tickets = [
        payload
        for ticket in tickets
        if (payload := _human_gate_ticket_payload(session, ticket, orch)) is not None
    ]

    state = _in_flight_state(session)
    blockers = list(state["blockers"])
    if not human_gate_tickets:
        # Only the unattended watcher needs a ticket parked at a human gate; a person
        # clicking "bring in changes" is the handoff.
        blockers.insert(0, "no_ticket_at_human_triage")

    restart_key = human_gate_tickets[0]["restart_key"] if human_gate_tickets else ""

    return {
        "workspace_slug": workspace_slug,
        "ready": not blockers,
        "restart_key": restart_key,
        "blockers": blockers,
        "human_gate_tickets": human_gate_tickets,
        "active_agent_runs": state["active_agent_runs"],
        "active_orchestrations": state["active_orchestrations"],
        "running_workflow_tickets": state["running_workflow_tickets"],
        "tree_publishes": state["tree_publishes"],
    }


def evaluate_reload_readiness(
    session: Session,
    *,
    workspace_slug: str = SELF_IMPROVE_WORKSPACE,
) -> dict:
    """Whether a human can pull working-tree changes into the running server now."""
    _workspace_or_error(session, workspace_slug)
    state = _in_flight_state(session)
    return {
        "workspace_slug": workspace_slug,
        "supported": workspace_slug == SELF_IMPROVE_WORKSPACE,
        "ready": not state["blockers"],
        **state,
    }


def trigger_reload(session: Session, *, workspace_slug: str = SELF_IMPROVE_WORKSPACE) -> dict:
    """Touch the reload sentinel so the dev server restarts onto the current tree.

    Refuses while work is in flight: a restart kills the agent subprocess and orphans
    its run, which is how a stage's work gets lost.
    """
    readiness = evaluate_reload_readiness(session, workspace_slug=workspace_slug)
    if not readiness["supported"]:
        raise ValueError(
            f"Reloading is only supported for the {SELF_IMPROVE_WORKSPACE} workspace "
            f"(the server under test); got {workspace_slug!r}"
        )
    if readiness["blockers"]:
        # Drain first, then decide. This used to refuse outright, which made the
        # reload path a second mechanism sitting beside shutdown rather than a
        # policy on top of it: a stage two seconds from finishing blocked a
        # reload for as long as it ran. Now the same bounded wait every shutdown
        # takes runs here too, and the refusal is what happens when that window
        # closes with work still in flight.
        begin_drain()
        try:
            report = wait_for_quiescence(timeout_seconds=settings.drain_timeout_seconds)
            if not report.clean:
                readiness = evaluate_reload_readiness(session, workspace_slug=workspace_slug)
                raise ReloadBlockedError(readiness["blockers"], readiness)
        except ReloadBlockedError:
            # The process is staying up, so it must stop refusing new work.
            end_drain()
            raise
        # Cleared: the sentinel write below restarts us, and the new process
        # starts undrained. Leaving the flag set would be inherited by nothing,
        # but a reload that fails to fire would leave this one refusing forever.
        end_drain()

    return touch_reload_sentinel()


def touch_reload_sentinel() -> dict:
    """Write the sentinel the dev-server supervisor watches; the caller checked readiness."""
    sentinel = settings.repo_root / RELOAD_SENTINEL
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    sentinel.write_text(f"{stamp}\n", encoding="utf-8")
    return {"triggered": True, "at": stamp, "sentinel": str(sentinel)}
