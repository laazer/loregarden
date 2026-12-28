"""The `AgentRun` a chat turn owns: starting it, and ending it with the reply.

Home chat and branch triage each keep a pending assistant row and, for an
acting turn, a workspace-scoped run beside it. Starting and ending that run is
the same mechanism on both surfaces; what differs is the row the reply lands on
and what the surface does after, which stays with each surface's run service.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Literal, Protocol

from loregarden.agents.usage_absent import ensure_terminal_usage_status
from loregarden.models.domain import AgentRun, RunStatus
from loregarden.services.chat_thinking import SettledThinking, with_thinking_part
from loregarden.services.chat_turn_survival import work_turn_here
from loregarden.services.runs import run_state
from sqlmodel import Session

logger = logging.getLogger(__name__)


#: How a turn's reply settles its pending row: the row's ``status`` after it.
TurnOutcome = Literal["complete", "failed"]


class PendingTurnReply(Protocol):
    """The assistant row a turn's reply lands on, on any chat surface."""

    id: str
    content: str
    status: str
    parts_json: str
    run_id: str | None


#: A failed turn's reply is its stderr, cut to what the run row keeps.
_STDERR_LIMIT = 4000


def start_turn_run(session: Session, run_id: str | None, *, turn_label: str, caller: str) -> bool:
    """Claim the turn's run ``queued -> running``; False when something ended it first.

    A turn without a run starts. On False the skip is logged at warning, and
    settling the pending reply with the stop message is the caller's, because
    only the caller knows which row that is.
    """
    run = session.get(AgentRun, run_id) if run_id else None
    if run is None:
        return True
    work_turn_here(run.id)
    if not run_state.claim(session, run, RunStatus.RUNNING, caller=caller):
        session.refresh(run)
        logger.warning(
            "%s %s was %s before its starter ran; not starting it",
            turn_label,
            run.run_code,
            run.status.value,
        )
        return False
    run.started_at = datetime.now(timezone.utc)
    session.add(run)
    session.commit()
    return True


def settle_turn_run(
    session: Session, run_id: str | None, *, status: TurnOutcome, content: str, caller: str
) -> None:
    """End the turn's run with its reply: succeeded on ``complete``, else failed.

    Added to the session, not committed: the caller commits it with the reply.
    An interactive turn's run was already ended by agent_turn_runner; its stderr
    and finished_at stand (`run_state.settle` logs the refusal).
    """
    run = session.get(AgentRun, run_id) if run_id else None
    if run is None:
        return
    ensure_terminal_usage_status(session, run)
    verdict = RunStatus.SUCCEEDED if status == "complete" else RunStatus.FAILED
    if run_state.settle(run, verdict, failure_text=content, caller=caller):
        if verdict is RunStatus.FAILED:
            run.stderr = content[:_STDERR_LIMIT]
        run.finished_at = datetime.now(timezone.utc)
    session.add(run)


def settle_turn_reply(
    session: Session,
    assistant: PendingTurnReply,
    *,
    content: str,
    status: TurnOutcome,
    parts_json: str,
    thinking: SettledThinking,
    turn_label: str,
    caller: str,
) -> bool:
    """Write the reply onto its pending row and end the turn's run, uncommitted.

    False, with a warning, when the row is no longer pending: an operator stop
    (or a restart reap) settles the row while the CLI is still working, and the
    turn's own late settle must not overwrite it.
    """
    if assistant.status != "pending":
        logger.warning(
            "%s %s settled late as %s; it was already %s, which stands",
            turn_label,
            assistant.id,
            status,
            assistant.status,
        )
        return False
    assistant.content = content
    assistant.status = status
    assistant.parts_json = with_thinking_part(parts_json, thinking, content=content)
    session.add(assistant)
    settle_turn_run(session, assistant.run_id, status=status, content=content, caller=caller)
    return True
