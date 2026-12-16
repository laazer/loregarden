"""Background execution for Home Baxter chat turns.

Mirrors ``branch_triage_run_service.py``. Origin turns still key the composer
on the pending assistant row; acting turns mint a workspace-scoped ``AgentRun``
(null ``ticket_id``, ``stage_key=home-chat``) through the turn runner. A wait
continuation mints that run up front and binds ``BaxterChatMessage.run_id``.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Sequence
from datetime import datetime, timezone

from loregarden.agents.executors.approval_scope import HOME_CHAT_STAGE_KEY
from loregarden.agents.usage_absent import ensure_terminal_usage_status
from loregarden.core.background import InlineSwitch, runs_inline, start_in_background
from loregarden.db.session import engine
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatScope,
    BaxterChatSession,
    ChatSurface,
    ChatWait,
    RunStatus,
    Workspace,
)
from loregarden.models.domain.chat_primitives import PrCyclePart
from loregarden.services.baxter_chat_service import (
    BAXTER_CHAT_CLI_PROFILE,
    UNTITLED_SESSION_TITLE,
    BaxterChatConflictError,
    derive_session_title,
    invoke_baxter_chat_model,
    latest_pending_turn,
    list_chat_messages,
    touch_chat_session,
)
from loregarden.services.chat_attachments import (
    ChatAttachment,
    dump_attachments_json,
    load_attachments_json,
)
from loregarden.services.chat_primitives import (
    EMPTY_PARTS_JSON,
    cli_card_corrector,
    parts_to_jsonable,
    settle_reply,
)
from loregarden.services.chat_publish import publish_chat_turn
from loregarden.services.chat_question_answer import ensure_home_question_open
from loregarden.services.chat_queue import (
    ChatThreadGoneError,
    QueueSurface,
    register_surface,
    start_next_queued,
)
from loregarden.services.chat_run_cancel import request_chat_run_cancel
from loregarden.services.chat_thinking import finish_chat_turn_thinking, with_thinking_part
from loregarden.services.chat_turn_survival import turn_agent_is_gone
from loregarden.services.chat_wait import (
    attach_continuation_run,
    cancel_wait,
    continuation_blocks,
    take_continuation,
)
from loregarden.services.cli_auth_errors import format_agent_unavailable
from loregarden.services.cli_settings import apply_runtime_overrides
from loregarden.services.initiative_drive_wakes import (
    settle_wake_for_reply,
    wake_for_run,
    wake_turn_content,
)
from loregarden.services.interruption_messages import restart_interruption_message
from loregarden.services.runs import run_state
from loregarden.services.runs.run_concurrency import new_run_code
from loregarden.services.triage_service import TRIAGE_AGENT_ID, TRIAGE_AGENT_NAME
from loregarden.skills.registry import list_skills
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

INTERRUPTED_TURN_MESSAGE = restart_interruption_message(
    TRIAGE_AGENT_NAME, "did not finish this turn. Send the message again."
)

CANCELLED_TURN_MESSAGE = f"{TRIAGE_AGENT_NAME} stopped this turn at your request."


def start_baxter_chat_turn(
    session: Session,
    chat_session: BaxterChatSession,
    content: str,
    *,
    skill_name: str = "",
    attachments: Sequence[ChatAttachment] = (),
    answers_question: str | None = None,
) -> tuple[BaxterChatMessage, BaxterChatMessage]:
    """Persist the user message and a pending assistant row, then return.

    Executes nothing — call ``schedule_baxter_chat_turn(assistant.id)`` next.

    ``skill_name`` is the skill picked from the composer's `/` menu. It rides on
    the user row so the background worker reads it from the same place it reads
    the message — the request thread is long gone by then. ``attachments``
    ride there for the same reason; a turn may be files alone, with no text.
    ``answers_question`` names the question card this turn answers, which must
    still be open (see ``chat_question_answer``).
    """
    text = content.strip()
    if not text and not attachments:
        raise ValueError("Message content is required")
    skill = skill_name.strip()
    if skill and skill not in list_skills():
        raise ValueError(f"Skill '{skill}' is not registered")

    # An outstanding wait does not refuse the operator: their turn starts now,
    # and the wait holds until it ends (`chat_wait_watch.held_by_a_turn_in_flight`).
    # A running turn refuses here; a question card's answer is kept instead
    # (`chat_queue`).
    if latest_pending_turn(session, chat_session.id):
        raise BaxterChatConflictError(
            f"{TRIAGE_AGENT_NAME} is still working on this conversation — wait for the "
            "current turn to finish."
        )
    if answers_question:
        ensure_home_question_open(session, chat_session.id, answers_question)

    user_message = BaxterChatMessage(
        session_id=chat_session.id,
        role="user",
        content=text,
        status="complete",
        skill_name=skill,
        attachments_json=dump_attachments_json(list(attachments)),
    )
    assistant_message = BaxterChatMessage(
        session_id=chat_session.id,
        role="assistant",
        content="",
        status="pending",
    )
    session.add(user_message)
    session.add(assistant_message)
    # The opening message names the thread, so the archive is useful before the
    # first reply lands rather than only after it.
    if not chat_session.title or chat_session.title == UNTITLED_SESSION_TITLE:
        chat_session.title = derive_session_title(text or ", ".join(a.name for a in attachments))
    session.add(chat_session)
    session.commit()
    session.refresh(user_message)
    session.refresh(assistant_message)
    touch_chat_session(session, chat_session)
    return user_message, assistant_message


def mint_unprompted_turn(
    session: Session,
    chat_session: BaxterChatSession,
    *,
    auto_approve: bool,
    worktree_id: str | None,
) -> tuple[AgentRun, BaxterChatMessage]:
    """A queued Home run and its pending assistant row, added but not committed.

    The control plane starts these turns, not the operator, so there is no
    user row: a wait's continuation, and a Drive wake (`initiative_drive`).
    Schedule the turn with ``schedule_baxter_chat_turn`` after committing.
    """
    run = AgentRun(
        run_code=new_run_code(),
        ticket_id=None,
        workspace_id=chat_session.workspace_id,
        agent_id=TRIAGE_AGENT_ID,
        stage_key=HOME_CHAT_STAGE_KEY,
        status=RunStatus.QUEUED,
        auto_approve=auto_approve,
        worktree_id=worktree_id,
    )
    assistant = BaxterChatMessage(
        session_id=chat_session.id,
        role="assistant",
        content="",
        status="pending",
        run_id=run.id,
    )
    session.add(run)
    session.add(assistant)
    return run, assistant


def start_baxter_chat_continuation(
    session: Session, chat_session: BaxterChatSession, *, origin: AgentRun, wait: ChatWait
) -> AgentRun:
    """Mint a Home continuation run and pending assistant. No user row."""
    run, assistant = mint_unprompted_turn(
        session, chat_session, auto_approve=origin.auto_approve, worktree_id=origin.worktree_id
    )
    session.commit()
    session.refresh(run)
    session.refresh(assistant)
    attach_continuation_run(session, wait, run.id)
    if not runs_inline(InlineSwitch.RUNS):
        schedule_baxter_chat_turn(assistant.id)
    return run


def _settle(
    session: Session,
    assistant_id: str,
    *,
    content: str,
    status: str,
    parts_json: str = EMPTY_PARTS_JSON,
) -> BaxterChatMessage | None:
    # Always taken, including on the failure paths: what the agent was working
    # through when it died is the most useful thing a failed turn produced.
    thinking = finish_chat_turn_thinking(session, assistant_id)
    assistant = session.get(BaxterChatMessage, assistant_id)
    if not assistant:
        logger.error("Baxter chat assistant message not found: %s", assistant_id)
        return None
    # Operator stop (or a restart reap) may settle the row while the CLI is still
    # working — do not let a late success overwrite the cancelled turn.
    if assistant.status != "pending":
        logger.warning(
            "Baxter chat turn %s settled late as %s; it was already %s, which stands",
            assistant_id,
            status,
            assistant.status,
        )
        return assistant
    assistant.content = content
    assistant.status = status
    assistant.parts_json = with_thinking_part(parts_json, thinking, content=content)
    session.add(assistant)
    if assistant.run_id:
        run = session.get(AgentRun, assistant.run_id)
        if run:
            failed = status != "complete"
            ensure_terminal_usage_status(session, run)
            # An interactive turn's run was already ended by agent_turn_runner;
            # its stderr and finished_at stand (`settle` logs the refusal).
            if run_state.settle(
                run,
                RunStatus.FAILED if failed else RunStatus.SUCCEEDED,
                failure_text=content,
                caller="baxter_chat_run_service._settle",
            ):
                if failed:
                    run.stderr = content[:4000]
                run.finished_at = datetime.now(timezone.utc)
            session.add(run)
    session.commit()
    start_next_queued(session, ChatSurface.HOME, assistant.session_id)
    settle_wake_for_reply(
        session, assistant, failed=status != "complete", transcript=thinking.transcript
    )
    chat_session = session.get(BaxterChatSession, assistant.session_id)
    if chat_session:
        touch_chat_session(session, chat_session)
    return assistant


def _latest_user_message(session: Session, session_id: str) -> BaxterChatMessage | None:
    return session.exec(
        select(BaxterChatMessage)
        .where(
            BaxterChatMessage.session_id == session_id,
            BaxterChatMessage.role == "user",
        )
        .order_by(col(BaxterChatMessage.created_at).desc())
        .limit(1)
    ).first()


def _start_turn(session: Session, assistant: BaxterChatMessage) -> bool:
    """Claim the turn's run ``queued -> running``; False when something ended it first.

    A turn cancelled while queued is not started: its pending reply is settled
    with the stop message instead, and the skip logged at warning.
    """
    run = session.get(AgentRun, assistant.run_id) if assistant.run_id else None
    if run is None:
        return True
    if not run_state.claim(
        session,
        run,
        RunStatus.RUNNING,
        caller="baxter_chat_run_service.execute_baxter_chat_turn_background",
    ):
        session.refresh(run)
        logger.warning(
            "Home chat turn %s was %s before its starter ran; not starting it",
            run.run_code,
            run.status.value,
        )
        _settle(session, assistant.id, content=CANCELLED_TURN_MESSAGE, status="failed")
        return False
    run.started_at = datetime.now(timezone.utc)
    session.add(run)
    session.commit()
    return True


def execute_baxter_chat_turn_background(assistant_id: str) -> None:
    """Fresh-session background execution; mirrors ``execute_branch_triage_turn_background``."""
    try:
        with Session(engine) as session:
            assistant = session.get(BaxterChatMessage, assistant_id)
            if not assistant:
                logger.error("Background Baxter chat turn not found: %s", assistant_id)
                return
            chat_session = session.get(BaxterChatSession, assistant.session_id)
            workspace = session.get(Workspace, chat_session.workspace_id) if chat_session else None
            if not chat_session or not workspace:
                _settle(
                    session,
                    assistant_id,
                    content=f"{TRIAGE_AGENT_NAME} unavailable: workspace not found",
                    status="failed",
                )
                return

            latest_user = _latest_user_message(session, chat_session.id)
            effective_workspace = apply_runtime_overrides(workspace, chat_session.runtime_json)
            # Settled rows only, so the pending assistant row is not fed back as history.
            history = list_chat_messages(session, chat_session.id)
            try:
                if not _start_turn(session, assistant):
                    return
                payload = take_continuation(session, assistant.run_id) if assistant.run_id else None
                extra = (
                    continuation_blocks(
                        payload.exit_code,
                        payload.log_tail,
                        payload.command,
                        payload.log_path,
                        registered_at=payload.registered_at,
                    )
                    if payload is not None
                    else ()
                )
                wake = wake_for_run(session, assistant.run_id) if assistant.run_id else None
                # A Drive wake speaks for itself: the operator's last message
                # is history, not this turn's question.
                prompted = latest_user if wake is None else None
                outcome = invoke_baxter_chat_model(
                    session,
                    effective_workspace,
                    content=(
                        wake_turn_content(session, wake)
                        if wake is not None
                        else (latest_user.content if latest_user else "")
                    ),
                    chat_session=chat_session,
                    history=history,
                    turn_id=assistant_id,
                    skill_name=prompted.skill_name if prompted else "",
                    attachments=(
                        load_attachments_json(prompted.attachments_json) if prompted else []
                    ),
                    extra_sections=extra,
                    run_id=assistant.run_id or "",
                )
            except Exception as exc:
                logger.exception("Baxter chat turn failed: %s", assistant_id)
                _settle(
                    session,
                    assistant_id,
                    content=format_agent_unavailable(TRIAGE_AGENT_NAME, exc),
                    status="failed",
                )
                return
            settled = settle_reply(
                session,
                outcome.reply,
                # A global thread's refs may name a ticket in any workspace.
                workspace_id=(
                    None if chat_session.scope == BaxterChatScope.GLOBAL else workspace.id
                ),
                corrector=cli_card_corrector(BAXTER_CHAT_CLI_PROFILE, effective_workspace),
            )
            _settle(
                session,
                assistant_id,
                content=settled.content,
                status="complete",
                parts_json=settled.parts_json,
            )
            # After the row settles, never before: publishing runs `git push`,
            # which runs lefthook's pre-push suite, and a `pending` assistant row
            # disables the composer for however long that takes.
            if outcome.acting and outcome.run_id:
                schedule_chat_publish(chat_session.id, outcome.run_id)
    except Exception:
        # Never leave the row pending: a stuck `pending` disables the composer, which is
        # exactly the deadlock this design exists to prevent.
        logger.exception("Background Baxter chat turn crashed: %s", assistant_id)
        try:
            with Session(engine) as session:
                assistant = session.get(BaxterChatMessage, assistant_id)
                if assistant and assistant.status == "pending":
                    _settle(
                        session,
                        assistant_id,
                        content=f"{TRIAGE_AGENT_NAME} unavailable: internal error",
                        status="failed",
                    )
        except Exception:
            logger.exception("Failed to settle Baxter chat turn %s after crash", assistant_id)


def schedule_baxter_chat_turn(assistant_id: str) -> None:
    """Queue turn execution without blocking the API request thread."""
    start_in_background(
        execute_baxter_chat_turn_background,
        (assistant_id,),
        name=f"loregarden-baxter-chat-{assistant_id[:8]}",
    )


def fail_interrupted_baxter_chat_turns(
    session: Session, *, message: str = INTERRUPTED_TURN_MESSAGE
) -> list[BaxterChatMessage]:
    """Settle turns orphaned by a restart so no Home chat stays stuck working.

    Orphaned, not merely pending: a Home turn's CLI is reparented rather than
    killed when this server is replaced, and settling a live one both lied to
    the operator and refused every `register_chat_wait` for the rest of the turn
    (lg-carry-product-3340). `turn_agent_is_gone` spares the turns whose agent
    answered, and the chat-turn liveness invariant settles them when it stops.
    """
    pending = session.exec(
        select(BaxterChatMessage).where(BaxterChatMessage.status == "pending")
    ).all()
    orphaned = [assistant for assistant in pending if turn_agent_is_gone(session, assistant.run_id)]
    settled: list[BaxterChatMessage] = []
    for assistant in orphaned:
        # The live row outlives the process; fold it in before startup clears
        # it, so a plan that was checking off steps keeps the ones it finished.
        thinking = finish_chat_turn_thinking(session, assistant.id)
        assistant.content = message
        assistant.status = "failed"
        assistant.parts_json = with_thinking_part(assistant.parts_json, thinking, content=message)
        session.add(assistant)
        if assistant.run_id:
            run = session.get(AgentRun, assistant.run_id)
            if run:
                run_state.fail_run_in_place(
                    session,
                    run,
                    message,
                    caller="baxter_chat_run_service.fail_interrupted_baxter_chat_turns",
                )
        settled.append(assistant)
    if settled:
        session.commit()
    for chat_session_id in {assistant.session_id for assistant in settled}:
        start_next_queued(session, ChatSurface.HOME, chat_session_id)
    return settled


def cancel_baxter_chat_turn(
    session: Session,
    chat_session: BaxterChatSession,
    *,
    message: str = CANCELLED_TURN_MESSAGE,
) -> BaxterChatMessage | None:
    """Stop the in-flight Home chat turn and unlock the composer immediately.

    Settles the pending assistant row first (that is what ``run_status`` and the
    composer busy flag key on). Then asks any matching workspace ``AgentRun`` to
    stop cooperatively (this thread's run only) so an interactive Claude turn does not keep burning tokens.
    """
    request_chat_run_cancel(
        session,
        chat_session.workspace_id,
        stage_key=HOME_CHAT_STAGE_KEY,
        chat_session_id=chat_session.id,
    )

    pending = latest_pending_turn(session, chat_session.id)
    if not pending:
        cancel_wait(session, ChatSurface.HOME, chat_session.id)
        return None

    settled = _settle(session, pending.id, content=message, status="failed")
    return settled


#: One lock per chat thread, so two acting turns cannot run `git add`/`commit`/
#: `push` in the same worktree at once. The second waits rather than skipping:
#: `_commit` stages the whole tree, so a later publish subsumes an earlier one
#: and running twice costs a "nothing to commit". Skipping would not be safe —
#: the publish that is already in flight may have started before the second
#: turn's edits existed, and then nothing would ever pick them up.
_PUBLISH_LOCKS: dict[str, threading.Lock] = {}
_PUBLISH_LOCKS_GUARD = threading.Lock()


def _publish_lock(chat_session_id: str) -> threading.Lock:
    with _PUBLISH_LOCKS_GUARD:
        return _PUBLISH_LOCKS.setdefault(chat_session_id, threading.Lock())


def _record_publish_outcome(
    session: Session,
    chat_session_id: str,
    summary: str,
    cycle: PrCyclePart | None = None,
) -> None:
    """Put the publish result in the thread, as a message of its own.

    It cannot ride on the reply any more — the reply settled before publishing
    started, which is the point. A `system` row rather than an `assistant` one
    because Baxter did not say this; the control plane did. A publish that
    pushed carries a `pr_cycle` card, which follows the branch from there.
    """
    if not summary:
        return
    session.add(
        BaxterChatMessage(
            session_id=chat_session_id,
            role="system",
            content=summary,
            status="complete",
            parts_json=json.dumps(parts_to_jsonable([cycle])) if cycle else EMPTY_PARTS_JSON,
        )
    )
    session.commit()


def execute_chat_publish_background(chat_session_id: str, run_id: str) -> None:
    """Commit and push a finished turn's work, then say so in the thread."""
    try:
        with _publish_lock(chat_session_id), Session(engine) as session:
            chat_session = session.get(BaxterChatSession, chat_session_id)
            workspace = session.get(Workspace, chat_session.workspace_id) if chat_session else None
            if not chat_session or not workspace:
                logger.error(
                    "Cannot publish chat turn: session %s or its workspace is gone",
                    chat_session_id,
                )
                return

            try:
                outcome = publish_chat_turn(session, run_id, chat_session, workspace)
            except Exception as exc:  # noqa: BLE001 - the thread must still be told
                logger.exception("Publishing chat thread %s failed", chat_session_id)
                _record_publish_outcome(
                    session,
                    chat_session_id,
                    f"**This turn's work could not be published:** {exc}\n"
                    "Its edits are still in the thread's checkout.",
                )
                return
            if outcome is not None:
                _record_publish_outcome(
                    session,
                    chat_session_id,
                    outcome.summary(),
                    outcome.cycle_part(workspace.slug),
                )
    except Exception:
        # The reply has already settled, so nothing here can wedge the composer.
        # It can still lose the only record of where an operator's work went,
        # which is why it is logged rather than passed over.
        logger.exception("Background publish crashed for chat session %s", chat_session_id)


def schedule_chat_publish(chat_session_id: str, run_id: str) -> None:
    """Queue publishing without holding up the turn that produced the work."""
    start_in_background(
        execute_chat_publish_background,
        (chat_session_id, run_id),
        name=f"loregarden-chat-publish-{chat_session_id[:8]}",
    )


def _home_busy(session: Session, chat_session_id: str) -> bool:
    if session.get(BaxterChatSession, chat_session_id) is None:
        raise ChatThreadGoneError(f"Home chat {chat_session_id} is gone")
    return latest_pending_turn(session, chat_session_id) is not None


def _start_queued_home_turn(session: Session, chat_session_id: str, content: str):
    chat_session = session.get(BaxterChatSession, chat_session_id)
    if chat_session is None:
        raise ChatThreadGoneError(f"Home chat {chat_session_id} is gone")
    _user, assistant = start_baxter_chat_turn(session, chat_session, content)
    return lambda: schedule_baxter_chat_turn(assistant.id)


register_surface(
    ChatSurface.HOME,
    QueueSurface(
        busy=_home_busy,
        start=_start_queued_home_turn,
    ),
)
