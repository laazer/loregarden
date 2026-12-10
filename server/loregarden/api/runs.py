import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from loregarden.core.timestamps import iso_utc
from loregarden.db.session import get_session
from loregarden.models.domain import (
    HandoffCheckinRequest,
    RunLogArtifact,
    RunLogView,
    RunMessageCreate,
    Ticket,
)
from loregarden.models.domain.status_groups import IN_PROGRESS_RUN_STATUSES
from loregarden.services.artifact_service import load_run_log
from loregarden.services.cli_settings import adapter_for_command
from loregarden.services.runs.run_cancellation import cancel_refusal, request_cancel
from loregarden.services.runs.run_errors import normalize_timeout_stderr
from loregarden.services.runs.run_output_files import attach_command
from loregarden.services.runs.run_service import (
    HANDOFF_EXITED_MESSAGE,
    TERMINAL_HANDOFF_COMMAND_PREFIX,
    RunService,
    settle_dead_handoff_run,
)
from loregarden.services.runs.run_steering import list_messages, queue_message, steer_refusal
from loregarden.services.runs.run_token_usage import (
    TokenTotals,
    ticket_runs,
    totals_for,
    unattributed_runs,
    usage_by_model,
    usage_by_stage,
)
from loregarden.services.token_usage_trend import (
    DEFAULT_WEEKS,
    MAX_WEEKS,
    TokenTrend,
    TrendFilter,
    TrendMetric,
    token_trend,
)
from loregarden.services.tool_call_line import CALL_LINE_ADAPTERS
from pydantic import ValidationError
from sqlmodel import Session, col, select

router = APIRouter(prefix="/runs", tags=["runs"])

logger = logging.getLogger(__name__)


def _tickets_by_id(session: Session, ticket_ids: set[str]) -> dict[str, Ticket]:
    if not ticket_ids:
        return {}
    return {
        row.id: row
        for row in session.exec(select(Ticket).where(col(Ticket.id).in_(ticket_ids))).all()
    }


#: How much of a run's command this list carries.
#:
#: The column is unbounded — a CLI adapter's command embeds the whole prompt, so
#: it measured ~53 KB a row here: 2.6 MB of this endpoint's 2.7 MB, re-sent every
#: 15 seconds to the home page, which renders it as a one-line label. Bounding it
#: takes the payload to ~28 KB. The full text is on GET /runs/{id}.
COMMAND_PREVIEW_CHARS = 300


def _command_preview(command: str | None) -> str:
    """The head of a command, marked when there is more of it.

    The ellipsis is the point: without it a caller cannot tell a short command
    from a truncated one, and would quote a prefix as the whole thing.
    """
    text = command or ""
    if len(text) <= COMMAND_PREVIEW_CHARS:
        return text
    return text[:COMMAND_PREVIEW_CHARS] + "…"


@router.get("")
def list_runs(
    ticket_id: str | None = Query(default=None),
    limit: int = Query(default=50, le=200),
    session: Session = Depends(get_session),
) -> list[dict]:
    svc = RunService(session)
    runs = svc.list_runs(ticket_id=ticket_id, limit=limit)
    tickets = _tickets_by_id(session, {r.ticket_id for r in runs if r.ticket_id})
    payload = []
    for r in runs:
        ticket = tickets.get(r.ticket_id) if r.ticket_id else None
        payload.append(
            {
                "id": r.id,
                "run_code": r.run_code,
                "ticket_id": r.ticket_id or "",
                "ticket_title": ticket.title if ticket else "",
                "ticket_external_id": ticket.external_id if ticket else "",
                "workspace_id": r.workspace_id,
                "agent_id": r.agent_id,
                "skill_name": r.skill_name,
                "stage_key": r.stage_key,
                "status": r.status.value,
                "command": _command_preview(r.command),
                # created_at is the only stamp a run that never started still has —
                # the errors list must be able to say when a dispatch failed too.
                "created_at": iso_utc(r.created_at),
                "started_at": iso_utc(r.started_at),
                "finished_at": iso_utc(r.finished_at),
                # Blobs live on GET /runs/{id}. Selecting them here table-scans
                # hundreds of MB of stdout and stalls the home page.
                "stdout": "",
                "stderr": "",
            }
        )
    return payload


def _totals_payload(totals: TokenTotals) -> dict:
    """Totals as JSON, with nulls kept as nulls.

    ``null`` is the answer, not a gap to fill: a client that renders it as 0
    would put unmeasured runs into a cost figure as free work, which is the one
    thing these columns exist to prevent.
    """
    return {
        "key": totals.key,
        "runs": totals.runs,
        "measured_runs": totals.measured_runs,
        "unmeasured_runs": totals.unmeasured_runs,
        "input_tokens": totals.input_tokens,
        "output_tokens": totals.output_tokens,
        "cache_read_tokens": totals.cache_read_tokens,
        "cache_write_tokens": totals.cache_write_tokens,
        "total_tokens": totals.total_tokens,
    }


@router.get("/usage")
def get_ticket_usage(
    ticket_id: str = Query(),
    session: Session = Depends(get_session),
) -> dict:
    """What this ticket's runs cost, whole and per stage.

    Declared above ``/{run_id}`` so ``usage`` is not swallowed as a run id.
    """
    runs = ticket_runs(session, ticket_id)
    return {
        "ticket_id": ticket_id,
        "total": _totals_payload(totals_for(runs, key=ticket_id)),
        "by_stage": [_totals_payload(stage) for stage in usage_by_stage(runs)],
        # A token figure with no model behind it cannot be turned into a price,
        # which is the whole reason the model is recorded. Reported beside the
        # totals rather than folded into them (lg-workflow-integrity-496).
        "by_model": [_totals_payload(row) for row in usage_by_model(runs)],
        "unattributed_runs": unattributed_runs(runs),
    }


def _trend_payload(trend: TokenTrend, trend_metric: TrendMetric) -> dict:
    cmp = trend.comparison
    return {
        "weeks": [
            {
                "week_start": week.week_start.isoformat(),
                "partial": week.partial,
                "tickets": week.tickets,
                "median_tokens_per_run": week.median_tokens_per_run,
                **_totals_payload(week.totals),
            }
            for week in trend.weeks
        ],
        "comparison": {
            "recent_start": cmp.recent_start.isoformat(),
            "prior_start": cmp.prior_start.isoformat(),
            "recent_measured_runs": cmp.recent_measured_runs,
            "prior_measured_runs": cmp.prior_measured_runs,
            "recent_median": cmp.recent_median,
            "prior_median": cmp.prior_median,
            "change_percent": cmp.change_percent,
            "direction": cmp.direction.value,
        },
        "metric": trend_metric.value,
        "models": trend.models,
        "stages": trend.stages,
    }


@router.get("/usage/trend")
def get_usage_trend(
    weeks: int = Query(DEFAULT_WEEKS, ge=1, le=MAX_WEEKS),
    metric: TrendMetric = Query(TrendMetric.TOTAL),
    workspace_id: str | None = Query(None),
    model: str | None = Query(None),
    stage_key: str | None = Query(None),
    session: Session = Depends(get_session),
) -> dict:
    """Weekly token usage across all runs, and whether tokens per run are falling.

    Declared above ``/{run_id}`` for the same reason as ``/usage``.
    """
    flt = TrendFilter(
        weeks=weeks,
        metric=metric,
        workspace_id=workspace_id,
        model=model,
        stage_key=stage_key,
    )
    return _trend_payload(token_trend(session, flt), metric)


def _run_log_artifact(session: Session, run_id: str) -> RunLogArtifact:
    """The stored log body as its model. A body this process cannot read is reported and
    treated as no log, so the modal still shows the run's identity rather than a 500."""
    body = load_run_log(session, run_id) or {}
    try:
        return RunLogArtifact.model_validate(body)
    except ValidationError:
        logger.warning("run %s has an unreadable log artifact body", run_id, exc_info=True)
        return RunLogArtifact()


@router.get("/{run_id}/log")
def get_run_log(run_id: str, session: Session = Depends(get_session)) -> RunLogView:
    """Rendered log lines for one run, for the run-log modal.

    Serves the capped `{lines, live}` artifact rather than `AgentRun.stdout`:
    stdout holds the raw stream-json transcript, which is unbounded (megabytes
    per run) and not human-readable. Runs that predate the log streamer have no
    artifact — they return empty `lines` rather than 404, so the caller can still
    show the run's identity.
    """
    svc = RunService(session)
    run = svc.get_run(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    log = _run_log_artifact(session, run_id)
    # Read from `command` because no column records the adapter, so a run that streamed nothing
    # still says what ran it — which is what separates "this adapter writes no call lines" from
    # "this run has made no call yet" on the Hive map (lg-hive-office-2784, S1b/S7).
    adapter = adapter_for_command(run.command or "")
    return RunLogView(
        id=run.id,
        run_code=run.run_code,
        agent_id=run.agent_id,
        skill_name=run.skill_name,
        stage_key=run.stage_key,
        status=run.status.value,
        command=run.command,
        adapter=adapter,
        call_lines_expected=adapter in {a.value for a in CALL_LINE_ADAPTERS},
        started_at=iso_utc(run.started_at),
        finished_at=iso_utc(run.finished_at),
        lines=log.lines,
        live=log.live,
        stderr=normalize_timeout_stderr(run.stderr or ""),
        # How this run's process was detached, as one word the modal renders
        # directly. "" for the 1,449 rows that predate the column, which the
        # client shows as an em dash rather than guessing `file`.
        transport=run.agent_transport.value if run.agent_transport else "",
        # Composed here: the client cannot know the tmux session name, and ""
        # is how it knows to render no copy control at all.
        attach_command=attach_command(run),
    )


def _message_payload(message) -> dict:
    return {
        "id": message.id,
        "run_id": message.run_id,
        "content": message.content,
        "created_at": message.created_at.isoformat(),
        "delivered_at": message.delivered_at.isoformat() if message.delivered_at else None,
    }


@router.get("/{run_id}/messages")
def get_run_messages(run_id: str, session: Session = Depends(get_session)) -> dict:
    """Steering messages for a run, and whether another can be sent.

    `refusal` is non-empty when the run cannot take one, so the UI can disable
    the composer and say why instead of accepting input that goes nowhere.
    """
    run = RunService(session).get_run(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    return {
        "messages": [_message_payload(m) for m in list_messages(session, run_id)],
        "refusal": steer_refusal(run),
        # What latches the stop control at "Stopping…". The mutation's own
        # pending flag resets as soon as the POST returns, and a second press
        # signals a detached process group the server no longer owns.
        "cancel_requested_at": iso_utc(run.cancel_requested_at),
    }


@router.post("/{run_id}/messages")
def post_run_message(
    run_id: str, body: RunMessageCreate, session: Session = Depends(get_session)
) -> dict:
    """Send a message to a run that is already going."""
    run = RunService(session).get_run(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    try:
        message = queue_message(session, run, body.content)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _message_payload(message)


@router.post("/{run_id}/cancel")
def cancel_run(run_id: str, session: Session = Depends(get_session)) -> dict:
    """Ask an in-flight run to stop cooperatively."""
    run = RunService(session).get_run(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    try:
        run = request_cancel(session, run)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "id": run.id,
        "status": run.status.value,
        "cancel_requested_at": (
            run.cancel_requested_at.isoformat() if run.cancel_requested_at else None
        ),
        "refusal": cancel_refusal(run),
    }


@router.post("/{run_id}/handoff-checkin")
def handoff_checkin(
    run_id: str, body: HandoffCheckinRequest, session: Session = Depends(get_session)
) -> dict:
    """Record that a pasted terminal-handoff command actually started.

    The command is chained with `&&`, so a 409 here stops the CLI from doing
    stage work against a run that was already reaped as stale.
    """
    run = RunService(session).get_run(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    if not run.command.startswith(TERMINAL_HANDOFF_COMMAND_PREFIX):
        raise HTTPException(409, "Run is not a terminal handoff")
    if run.status not in IN_PROGRESS_RUN_STATUSES:
        raise HTTPException(
            409,
            "This handoff is no longer active — generate a fresh handoff command and use that.",
        )
    run.handoff_accepted_at = datetime.now(timezone.utc)
    run.handoff_pid = body.pid
    session.add(run)
    session.commit()
    return {"ok": True}


@router.post("/{run_id}/handoff-exited")
def handoff_exited(run_id: str, session: Session = Depends(get_session)) -> dict:
    """Settle a terminal-handoff run whose CLI session has ended.

    Nothing supervises a handoff, so without this ping a session that ended
    without completing its stage would leave the run RUNNING forever. A no-op
    when the run was already settled (e.g. the stage completed normally).
    """
    run = RunService(session).get_run(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    if (
        run.command.startswith(TERMINAL_HANDOFF_COMMAND_PREFIX)
        and run.status in IN_PROGRESS_RUN_STATUSES
    ):
        settle_dead_handoff_run(session, run, message=HANDOFF_EXITED_MESSAGE)
        session.refresh(run)
    return {"ok": True, "status": run.status.value}


@router.get("/{run_id}")
def get_run(run_id: str, session: Session = Depends(get_session)) -> dict:
    svc = RunService(session)
    run = svc.get_run(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    return {
        "id": run.id,
        "run_code": run.run_code,
        "ticket_id": run.ticket_id or "",
        "workspace_id": run.workspace_id,
        "agent_id": run.agent_id,
        "skill_name": run.skill_name,
        "stage_key": run.stage_key,
        "status": run.status.value,
        "command": run.command,
        "stdout": run.stdout,
        "stderr": normalize_timeout_stderr(run.stderr or ""),
        "created_at": iso_utc(run.created_at),
        "started_at": iso_utc(run.started_at),
        "finished_at": iso_utc(run.finished_at),
    }
