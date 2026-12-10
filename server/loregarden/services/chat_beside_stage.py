"""What the operator says in a ticket's chat while a stage runs on it, delivered to that stage.

While a stage run is in flight, the ticket's chat answers read-only so it cannot
write into the worktree the stage is writing (`chat_mode.stage_run_in_flight`).
That left the operator's words with nowhere to go. On blob-sprite-studio-190 the
operator chose short sleeves in the chat one minute after a generate run had
started. The run never saw it, the chat could not record it, and four more
canonicals came out long-sleeved while the chat told the operator it had landed.

So the words travel two ways:

- **Now**, into the running agent, when its harness accepts input mid-run
  (`run_steering`).
- **Next**, into the following run of the same stage, always. The window is
  the previous run's own lifetime, so nothing is guessed: a message posted while
  that run was going is exactly one it may not have seen. Messages posted while
  nothing ran went to a chat that could act on them, and are not repeated.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from loregarden.models.domain import AgentRun, TriageMessage
from loregarden.models.domain.enums import utcnow
from loregarden.services.runs.run_concurrency import TRIAGE_STAGE_KEY, find_active_stage_run
from loregarden.services.runs.run_steering import queue_message, steer_refusal
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: The operator's role on a `TriageMessage`.
_OPERATOR_ROLE = "user"


@dataclass(frozen=True)
class StageDelivery:
    """Where the operator's latest chat message went, said to the operator as is."""

    stage_run: AgentRun
    steered: bool
    #: Why it could not reach the running agent now, or "" when it did.
    refusal: str

    def sentence(self) -> str:
        later = (
            f"the next {self.stage_run.stage_key} run, with every other message sent "
            "while this one runs"
        )
        if self.steered:
            return (
                f"The operator's message was delivered to the running "
                f"{self.stage_run.agent_id} agent, and is also handed to {later}."
            )
        return (
            f"The operator's message could not reach the running agent now "
            f"({self.refusal.rstrip('.')}). It is handed to {later}."
        )


def deliver_to_running_stage(
    session: Session, ticket_id: str, message: str
) -> StageDelivery | None:
    """Send the operator's chat message to the stage running on this ticket, if one is.

    None when no stage runs: the chat can act on the message itself. The carry
    into the next run needs nothing stored here; `chat_during_previous_run_lines`
    reads it back from the chat by time.
    """
    stage_run = find_active_stage_run(session, ticket_id)
    if stage_run is None:
        return None
    refusal = steer_refusal(stage_run)
    if refusal:
        return StageDelivery(stage_run=stage_run, steered=False, refusal=refusal)
    try:
        queue_message(
            session,
            stage_run,
            f"The operator wrote in the ticket chat while you were running:\n\n{message}",
        )
    except ValueError as exc:
        # The run moved on between the check and the write (finished, or a stop
        # was requested). The next run still gets the message, and the operator
        # is told which of the two happened.
        logger.warning(
            "chat message for %s could not steer run %s: %s", ticket_id, stage_run.id, exc
        )
        return StageDelivery(stage_run=stage_run, steered=False, refusal=str(exc))
    return StageDelivery(stage_run=stage_run, steered=True, refusal="")


def _previous_run(session: Session, run: AgentRun) -> AgentRun | None:
    """The run of this stage before ``run`` that actually started."""
    return session.exec(
        select(AgentRun)
        .where(
            AgentRun.ticket_id == run.ticket_id,
            AgentRun.stage_key == run.stage_key,
            AgentRun.id != run.id,
            col(AgentRun.started_at).is_not(None),
            AgentRun.created_at <= run.created_at,
        )
        .order_by(col(AgentRun.created_at).desc())
    ).first()


def chat_during_previous_run_lines(session: Session | None, run: AgentRun) -> list[str]:
    """The operator's chat messages from while this stage last ran, as a prompt section.

    Empty for a first run, a triage turn, or a run that ended with nothing said.
    """
    if session is None or not run.ticket_id or run.stage_key in ("", TRIAGE_STAGE_KEY):
        return []
    previous = _previous_run(session, run)
    if previous is None or previous.started_at is None:
        return []
    until = previous.finished_at or utcnow()
    messages = session.exec(
        select(TriageMessage)
        .where(
            TriageMessage.ticket_id == run.ticket_id,
            TriageMessage.role == _OPERATOR_ROLE,
            TriageMessage.created_at >= previous.started_at,
            TriageMessage.created_at <= until,
        )
        .order_by(col(TriageMessage.created_at))
    ).all()
    if not messages:
        return []
    lines = [
        "",
        "## What the operator said while the last run of this stage was going",
        f"The operator wrote these in the ticket chat while {previous.run_code} "
        f"({previous.agent_id}) ran this stage. That run may never have seen them, and "
        "the chat could not record them for it. Where one decides something about this "
        "stage's work, it binds this run and outranks anything that run did. Check every "
        "deliverable against them, not only the newest one:",
    ]
    for message in messages:
        lines.extend(["", f"- {message.created_at:%Y-%m-%d %H:%M} UTC:", message.content])
    return lines
