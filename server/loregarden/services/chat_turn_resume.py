"""Pick a chat turn up again after a restart cut it off.

The restart reapers used to end such a turn with "Send the message again", so
work a person was not watching stopped until they noticed. The turn is now
continued by a new run that stands in for the dead one:

- **Minted by the reaper, started by the timer.** Boot runs before the server
  answers, and a chat agent needs this server's MCP tools from its first call,
  so the reaper leaves the run QUEUED and `start_queued_chat_turns` starts it.
- **It takes over what the dead run held** (`take_over`): the finished background
  work it was reporting, the waits it had registered, and the Drive wake it was
  answering. Chain caps and Drive's off switch therefore still count it.
- **It is told what was already done** (`resume_sections`), because a turn cut
  off part way may already have pushed, opened a PR or written to a ticket.

`MAX_TURN_RESUMES` bounds it: a turn that keeps dying with the server is ended
the old way, asking for the message again.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import timedelta

from loregarden.core.json_payload import as_list
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BranchTriageMessage,
    ChatWait,
    InitiativeDriveWake,
    RunStatus,
    TriageMessage,
)
from loregarden.models.domain.chat_primitives import ThinkingPart
from loregarden.models.domain.chat_wait_enums import ChatWaitStatus
from loregarden.models.domain.enums import utcnow
from loregarden.services.chat_thinking import finish_chat_turn_thinking, with_thinking_part
from loregarden.services.chat_turn_run import PendingTurnReply
from loregarden.services.chat_turn_survival import turn_is_worked_here
from loregarden.services.chat_wait import chain_root, continuation_prompt
from loregarden.services.drain import is_draining
from loregarden.services.initiative_drive_wakes import drive_is_off_for, wake_for_run
from loregarden.services.interruption_messages import restart_interruption_message
from loregarden.services.runs import run_state
from loregarden.services.triage_service import TRIAGE_AGENT_ID, TRIAGE_AGENT_NAME
from pydantic import ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: How many times in a row one turn is picked up again. A restart is rare and
#: unrelated to the turn; the third in a row suggests the turn is what ends the
#: server, and a person should decide.
MAX_TURN_RESUMES = 2

#: The newest part of the cut-off attempt's work log the new turn is shown.
_WORK_LOG_CHARS = 8000

#: How long a QUEUED turn is left to the thread its creator is about to start.
_STARTER_GRACE = timedelta(seconds=30)

RESUMING_TURN_MESSAGE = restart_interruption_message(
    TRIAGE_AGENT_NAME, "is picking this turn up again."
)


def _attempts(session: Session, run: AgentRun) -> list[AgentRun]:
    """``run`` and the attempts it resumed, newest first."""
    attempts = [run]
    seen = {run.id}
    while (prior_id := attempts[-1].resumed_from_run_id) and prior_id not in seen:
        prior = session.get(AgentRun, prior_id)
        if prior is None:
            break
        seen.add(prior.id)
        attempts.append(prior)
    return attempts


def may_resume(session: Session, run: AgentRun | None) -> bool:
    """Whether a turn a restart ended should be picked up again without a person."""
    if run is None or run.cancel_requested_at is not None:
        return False
    if len(_attempts(session, run)) > MAX_TURN_RESUMES:
        logger.warning(
            "Chat run %s was cut off after %d resumes; asking for the message again instead",
            run.run_code,
            MAX_TURN_RESUMES,
        )
        return False
    return not drive_is_off_for(session, chain_root(session, run.id))


def settle_cut_off_reply(
    session: Session,
    assistant: PendingTurnReply,
    run: AgentRun | None,
    *,
    said: str,
    caller: str,
) -> None:
    """End a pending reply, and its run, with ``said``. Added, not committed."""
    # The live row outlives the process; fold it in before startup clears it, so
    # a plan that was checking off steps keeps the ones it finished.
    thinking = finish_chat_turn_thinking(session, assistant.id)
    assistant.content = said
    assistant.status = "failed"
    assistant.parts_json = with_thinking_part(assistant.parts_json, thinking, content=said)
    session.add(assistant)
    if run is not None:
        run_state.fail_run_in_place(session, run, said, caller=caller)


def take_over(session: Session, dead: AgentRun, stand_in: AgentRun, *, reply_id: str = "") -> None:
    """Hand ``stand_in`` what ``dead`` held. Added to the session, not committed.

    ``reply_id`` is the stand-in's pending row on Home, which a Drive wake names.
    """
    stand_in.resumed_from_run_id = dead.id
    session.add(stand_in)
    # The rows below name the new run by foreign key.
    session.flush()
    for wait in session.exec(select(ChatWait).where(ChatWait.continuation_run_id == dead.id)).all():
        wait.continuation_run_id = stand_in.id
        session.add(wait)
    for wait in session.exec(select(ChatWait).where(ChatWait.origin_run_id == dead.id)).all():
        wait.origin_run_id = stand_in.id
        session.add(wait)
    wake: InitiativeDriveWake | None = wake_for_run(session, dead.id)
    if wake is not None:
        wake.run_id = stand_in.id
        wake.assistant_message_id = reply_id or wake.assistant_message_id
        session.add(wake)
    logger.warning(
        "Chat run %s was cut off by a restart; run %s picks it up", dead.run_code, stand_in.run_code
    )


def _thinking_in(parts_json: str) -> str:
    """The work log folded into a settled reply, or "" when it kept none."""
    try:
        parts = as_list(json.loads(parts_json or "[]")) or []
    except json.JSONDecodeError:
        logger.warning("Unreadable parts_json on a cut-off chat turn; resuming without its log")
        return ""
    for part in parts:
        try:
            return ThinkingPart.model_validate(part).content
        except ValidationError:
            continue  # silent-ok: another kind of card, not the work log
    return ""


def _work_log(session: Session, attempts: list[AgentRun]) -> str:
    """What the cut-off attempts did, oldest first, cut to its newest part."""
    logs: list[str] = []
    for attempt in reversed(attempts):
        for table in (BaxterChatMessage, BranchTriageMessage, TriageMessage):
            replies = session.exec(
                select(table.parts_json).where(
                    table.run_id == attempt.id, table.role == "assistant"
                )
            ).all()
            logs.extend(log for parts in replies if (log := _thinking_in(parts)))
    return "\n".join(logs)[-_WORK_LOG_CHARS:]


def _asked(session: Session, attempts: list[AgentRun]) -> str:
    """The ticket-thread message these attempts answer; "" on the other surfaces.

    Home and branch chat pass the operator's last message to every turn. A ticket
    thread passes it only when it is the newest row, and here a reply follows it.
    """
    return (
        session.exec(
            select(TriageMessage.content).where(
                col(TriageMessage.run_id).in_([attempt.id for attempt in attempts]),
                TriageMessage.role == "user",
            )
        ).first()
        or ""
    )


def resume_sections(session: Session, run: AgentRun) -> list[str]:
    """The prompt sections for a turn that picks up a cut-off one; [] for any other."""
    attempts = _attempts(session, run)[1:]
    if not attempts:
        return []
    blocks = [
        "## This turn was cut off and you are picking it up",
        "A server restart ended your previous attempt before you replied. The operator did "
        "not send anything new. Finish the turn, and reply as you would have.",
        "Part of it may already be done. Before you repeat anything others can see (a commit, "
        "push, PR, merge-queue entry, ticket or message), check whether it already happened.",
    ]
    if asked := _asked(session, attempts):
        blocks += ["The operator's message:", asked]
    if log := _work_log(session, attempts):
        blocks += ["What the previous attempt did, newest last:", log]
    else:
        blocks.append("The previous attempt left no record of what it did.")
    waiting = session.exec(
        select(ChatWait).where(
            ChatWait.origin_run_id == run.id, ChatWait.status == ChatWaitStatus.OUTSTANDING
        )
    ).all()
    if waiting:
        blocks.append(
            "Background work it registered is still being watched, and will wake this thread:"
        )
        blocks += [f"- {wait.command} (log: {wait.log_path})" for wait in waiting]
    return blocks


def turn_sections(session: Session, run_id: str | None) -> list[str] | None:
    """What the control plane tells a turn beside the thread itself, or None.

    A resumed turn's account comes first, then the background work it reports.
    """
    run = session.get(AgentRun, run_id) if run_id else None
    if run is None:
        return None
    return [*resume_sections(session, run), *(continuation_prompt(session, run.id) or [])] or None


def start_queued(session: Session, start: Callable[[Session, AgentRun], bool]) -> int:
    """Start every chat turn left QUEUED with no thread in this process to run it.

    A turn a restart cut off (its stand-in), or one minted and never started: no
    agent ran for either, so starting it repeats nothing. ``start`` schedules one,
    or says its thread is gone, which ends the run.
    """
    if is_draining():
        return 0
    waiting = session.exec(
        select(AgentRun)
        .where(AgentRun.agent_id == TRIAGE_AGENT_ID, AgentRun.status == RunStatus.QUEUED)
        .order_by(col(AgentRun.created_at))
    ).all()
    newest = utcnow().replace(tzinfo=None) - _STARTER_GRACE
    started = 0
    for run in waiting:
        if turn_is_worked_here(run.id):
            continue
        # A stand-in's creator starts nothing, so it needs no grace.
        if not run.resumed_from_run_id and run.created_at.replace(tzinfo=None) > newest:
            continue
        if start(session, run):
            started += 1
        else:
            run_state.fail_run_in_place(
                session,
                run,
                "The chat thread this turn was for is gone",
                caller="chat_turn_resume.start_queued",
            )
            session.commit()
    return started
