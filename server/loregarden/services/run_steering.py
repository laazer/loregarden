"""Messages sent to a run while it is still going.

A stage used to be a closed box: once it started, the only ways to affect it
were to wait or to kill it. When an operator can see from the log that an agent
has misread the task, the cheap correction is a sentence — not a rerun.

The channel already existed. `PermissionBridgeRunner` spawns the CLI with stdin
held open and speaks stream-json to it, so another user message can be written
into a live session. This module is the queue between the API and that write.

Only the claude adapter can be steered, and that is a limit of the tool rather
than a choice here: `cursor-agent` exposes `--output-format stream-json` but no
`--input-format`, so there is no way to write into a run it is executing. Callers
get that reason back rather than a silent no-op — an operator who believes they
corrected a run, and did not, is worse off than one who was told they could not.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from loregarden.models.domain import AgentRun, RunMessage, RunStatus, Ticket, Workspace
from loregarden.services.cli_settings import (
    get_ticket_orchestration_runtime,
    resolve_effective_adapter,
)
from loregarden.services.exit_action_ledger import stored_run_adapter
from sqlalchemy.orm import object_session
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: Adapters whose CLI accepts further input on stdin mid-run.
STEERABLE_ADAPTERS = frozenset({"claude"})
MAX_MESSAGE_CHARS = 2000
#: What a run that is not RUNNING has done, as the refusal says it. Keyed by
#: status rather than built from the enum's value, which read "Run is
#: succeeded" to an operator.
_NOT_RUNNING_PHRASE: dict[RunStatus, str] = {
    RunStatus.QUEUED: "has not started yet",
    RunStatus.AWAITING_PERMISSION: "is waiting on a permission decision",
    RunStatus.SUCCEEDED: "has finished",
    RunStatus.FAILED: "has failed",
    RunStatus.CANCELLED: "was cancelled",
}
#: How often the bridge checks for new messages. Each check is a fresh session,
#: so it is a real query; the run loop spins fast enough that polling every
#: iteration would swamp the DB for a channel used a few times an hour.
POLL_INTERVAL_SECONDS = 1.0


def steer_refusal(run: AgentRun | None) -> str:
    """Why this run cannot be steered, or "" when it can be.

    A single reason string keeps the API and the UI saying the same thing.
    """
    if run is None:
        return "Run not found."
    if run.status != RunStatus.RUNNING:
        return f"This run {_NOT_RUNNING_PHRASE[run.status]}, so there is nothing to steer."
    if run.cancel_requested_at is not None:
        # A stop already in flight outranks anything queued behind it. The
        # bridge polls the cancel before it drains messages, so a steer accepted
        # now would either be dropped unread or — if it landed in the same
        # iteration — be the last thing an agent was told before being killed.
        # Neither is what the operator who pressed stop asked for.
        return "Run is stopping, so it cannot be steered."
    if not run.ticket_id:
        return "Workspace-scoped chat runs are steered by replying in the chat, not here."
    if run.agent_transport is not None:
        # After this one the only remaining check is the adapter's, and a claude
        # run reports itself steerable today — so a branch placed below it would
        # never fire on the runs this ticket creates. Placed below the stop and
        # chat checks instead, because both of those tell the operator what to
        # do next and this only tells them a fact about the process.
        #
        # This closes a pre-existing void rather than adding a limit:
        # `print_mode` never drained `RunMessage` — only `permission_bridge`
        # does — so a claude print-mode run has always shown an input that goes
        # nowhere. Detach makes print mode the path this control plane ships.
        return (
            f"This run is detached on {run.agent_transport.value}, which has no stdin "
            "to write into, so it cannot be steered."
        )
    adapter = _selected_adapter(run)
    if adapter not in STEERABLE_ADAPTERS:
        return (
            f"The {run.agent_id} agent runs on the {adapter or 'local'} adapter, "
            "which cannot receive input once started."
        )
    return ""


def _selected_adapter(run: AgentRun) -> str:
    """The harness this run used: dispatch snapshot, else re-resolved."""
    recorded = stored_run_adapter(run)
    if recorded:
        return recorded
    session = object_session(run)
    workspace = session.get(Workspace, run.workspace_id) if session and run.workspace_id else None
    ticket = session.get(Ticket, run.ticket_id) if session and run.ticket_id else None
    ticket_adapter = (
        get_ticket_orchestration_runtime(ticket).cli_adapter if ticket is not None else "default"
    )
    return resolve_effective_adapter(
        workspace=workspace, ticket_adapter=ticket_adapter, agent_id=run.agent_id
    )


def queue_message(session: Session, run: AgentRun, content: str) -> RunMessage:
    """Record a message for delivery. Raises ValueError if the run cannot take one."""
    body = content.strip()
    if not body:
        raise ValueError("Message is empty.")
    refusal = steer_refusal(run)
    if refusal:
        raise ValueError(refusal)

    message = RunMessage(run_id=run.id, ticket_id=run.ticket_id, content=body[:MAX_MESSAGE_CHARS])
    session.add(message)
    session.commit()
    session.refresh(message)
    return message


def pending_messages(session: Session, run_id: str) -> list[RunMessage]:
    """Undelivered messages for a run, oldest first."""
    return list(
        session.exec(
            select(RunMessage)
            .where(RunMessage.run_id == run_id, RunMessage.delivered_at.is_(None))
            .order_by(RunMessage.created_at)
        ).all()
    )


def mark_delivered(session: Session, message: RunMessage) -> None:
    message.delivered_at = datetime.now(timezone.utc)
    session.add(message)
    session.commit()


def list_messages(session: Session, run_id: str) -> list[RunMessage]:
    return list(
        session.exec(
            select(RunMessage).where(RunMessage.run_id == run_id).order_by(RunMessage.created_at)
        ).all()
    )
