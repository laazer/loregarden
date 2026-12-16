"""Background execution for branch triage chat turns.

Mirrors ``triage_run_service.py``, which does the same for ticket triage. Each
assistant message owns a workspace-scoped ``AgentRun`` for tool approvals and
keeps its chat lifecycle on ``BranchTriageMessage.status``. Both links are
durable, so an interrupted turn is recoverable at startup instead of stranding
the UI on a promise that never settles.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from loregarden.agents.executors.permission_bridge import BRANCH_TRIAGE_STAGE_KEY
from loregarden.agents.usage_absent import ensure_terminal_usage_status
from loregarden.core.background import InlineSwitch, runs_inline, start_in_background
from loregarden.db.session import engine
from loregarden.models.domain import (
    AgentRun,
    BranchTriageMessage,
    ChatSurface,
    ChatWait,
    RunStatus,
    Workspace,
)
from loregarden.services.branch_triage_chat_service import (
    BRANCH_TRIAGE_CLI_PROFILE,
    invoke_branch_triage_model,
    latest_pending_turn,
)
from loregarden.services.chat_primitives import EMPTY_PARTS_JSON, cli_card_corrector, settle_reply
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
    branch_thread_parts,
    cancel_wait,
    continuation_blocks,
    take_continuation,
    thread_key,
)
from loregarden.services.cli_auth_errors import format_agent_unavailable
from loregarden.services.interruption_messages import restart_interruption_message
from loregarden.services.runs import run_state
from loregarden.services.runs.run_concurrency import new_run_code
from loregarden.services.triage_service import TRIAGE_AGENT_ID, TRIAGE_AGENT_NAME
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

INTERRUPTED_TURN_MESSAGE = restart_interruption_message(
    TRIAGE_AGENT_NAME, "did not finish this turn. Send the message again."
)

CANCELLED_TURN_MESSAGE = f"{TRIAGE_AGENT_NAME} stopped this turn at your request."


class BranchTriageConflictError(ValueError):
    """Raised when a turn can't start because one is already in flight for the branch."""


def start_branch_triage_run(
    session: Session, workspace: Workspace, branch: str, content: str
) -> tuple[BranchTriageMessage, BranchTriageMessage]:
    """Persist the user message and a pending assistant row, then return.

    Executes nothing — call ``schedule_branch_triage_turn(assistant.id)`` next.
    """
    text = content.strip()
    if not text:
        raise ValueError("Message cannot be empty")

    if latest_pending_turn(session, workspace.id, branch):
        raise BranchTriageConflictError(
            f"{TRIAGE_AGENT_NAME} is still working on this branch — wait for the current "
            "turn to finish."
        )
    # An outstanding wait does not refuse the operator: the wait holds while
    # their turn runs (`chat_wait_watch.held_by_a_turn_in_flight`). A card's
    # answer sent while a turn runs is kept instead of refused (`chat_queue`).

    user_message = BranchTriageMessage(
        workspace_id=workspace.id,
        branch=branch,
        role="user",
        content=text,
        status="complete",
    )
    assistant_message = BranchTriageMessage(
        workspace_id=workspace.id,
        branch=branch,
        role="assistant",
        content="",
        status="pending",
    )
    run = AgentRun(
        run_code=new_run_code(),
        ticket_id=None,
        workspace_id=workspace.id,
        agent_id=TRIAGE_AGENT_ID,
        stage_key=BRANCH_TRIAGE_STAGE_KEY,
        status=RunStatus.QUEUED,
    )
    assistant_message.run_id = run.id
    session.add(user_message)
    session.add(run)
    session.add(assistant_message)
    session.commit()
    session.refresh(user_message)
    session.refresh(assistant_message)
    return user_message, assistant_message


def start_branch_triage_continuation(
    session: Session, workspace: Workspace, branch: str, *, origin: AgentRun, wait: ChatWait
) -> AgentRun:
    """Mint a branch continuation run and pending assistant. No user row."""
    run = AgentRun(
        run_code=new_run_code(),
        ticket_id=None,
        workspace_id=workspace.id,
        agent_id=TRIAGE_AGENT_ID,
        stage_key=BRANCH_TRIAGE_STAGE_KEY,
        status=RunStatus.QUEUED,
        auto_approve=origin.auto_approve,
        worktree_id=origin.worktree_id,
    )
    assistant = BranchTriageMessage(
        workspace_id=workspace.id,
        branch=branch,
        role="assistant",
        content="",
        status="pending",
        run_id=run.id,
    )
    session.add(run)
    session.add(assistant)
    session.commit()
    session.refresh(run)
    session.refresh(assistant)
    attach_continuation_run(session, wait, run.id)
    if not runs_inline(InlineSwitch.RUNS):
        schedule_branch_triage_turn(assistant.id)
    return run


def _settle(
    session: Session,
    assistant_id: str,
    *,
    content: str,
    status: str,
    parts_json: str = EMPTY_PARTS_JSON,
) -> BranchTriageMessage | None:
    # Always taken, including on the failure paths: what the agent was working
    # through when it died is the most useful thing a failed turn produced.
    thinking = finish_chat_turn_thinking(session, assistant_id)
    assistant = session.get(BranchTriageMessage, assistant_id)
    if not assistant:
        logger.error("Branch triage assistant message not found: %s", assistant_id)
        return None
    # A stop (or a restart reap) settles the row while the CLI is still working;
    # the turn's own late settle must not overwrite it.
    if assistant.status != "pending":
        logger.warning(
            "Branch triage turn %s settled late as %s; it was already %s, which stands",
            assistant_id,
            status,
            assistant.status,
        )
        session.commit()
        return assistant
    assistant.content = content
    assistant.status = status
    assistant.parts_json = with_thinking_part(parts_json, thinking, content=content)
    session.add(assistant)
    if assistant.run_id:
        run = session.get(AgentRun, assistant.run_id)
        if run:
            ensure_terminal_usage_status(session, run)
            verdict = RunStatus.SUCCEEDED if status == "complete" else RunStatus.FAILED
            if run_state.settle(
                run, verdict, failure_text=content, caller="branch_triage_run_service._settle"
            ):
                if verdict is RunStatus.FAILED:
                    run.stderr = content[:4000]
                run.finished_at = datetime.now(timezone.utc)
            session.add(run)
    session.commit()
    _start_next_queued_for(session, assistant)
    return assistant


def _start_next_queued_for(session: Session, assistant: BranchTriageMessage) -> None:
    workspace = session.get(Workspace, assistant.workspace_id)
    if workspace is None:
        logger.warning(
            "Branch chat %s names workspace %s which is gone; its queued messages stay",
            assistant.branch,
            assistant.workspace_id,
        )
        return
    start_next_queued(
        session,
        ChatSurface.BRANCH_TRIAGE,
        thread_key(
            ChatSurface.BRANCH_TRIAGE, workspace_slug=workspace.slug, branch=assistant.branch
        ),
    )


def _start_turn(session: Session, assistant: BranchTriageMessage) -> bool:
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
        caller="branch_triage_run_service.execute_branch_triage_turn_background",
    ):
        session.refresh(run)
        logger.warning(
            "Branch triage turn %s was %s before its starter ran; not starting it",
            run.run_code,
            run.status.value,
        )
        _settle(session, assistant.id, content=CANCELLED_TURN_MESSAGE, status="failed")
        return False
    run.started_at = datetime.now(timezone.utc)
    session.add(run)
    session.commit()
    return True


def execute_branch_triage_turn_background(assistant_id: str) -> None:
    """Fresh-session background execution; mirrors ``execute_triage_turn_background``."""
    try:
        with Session(engine) as session:
            assistant = session.get(BranchTriageMessage, assistant_id)
            if not assistant:
                logger.error("Background branch triage turn not found: %s", assistant_id)
                return
            workspace = session.get(Workspace, assistant.workspace_id)
            if not workspace:
                _settle(
                    session,
                    assistant_id,
                    content=f"{TRIAGE_AGENT_NAME} unavailable: workspace not found",
                    status="failed",
                )
                return

            branch = assistant.branch
            latest_user_message = _latest_user_content(session, workspace.id, branch)
            try:
                # The run row exists before the turn so its approvals have a
                # parent; mark it running as the turn actually starts.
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
                    else None
                )
                reply = invoke_branch_triage_model(
                    session,
                    workspace,
                    branch,
                    latest_user_message,
                    run_id=assistant.run_id or "",
                    turn_id=assistant_id,
                    extra_sections=extra,
                )
                settled = settle_reply(
                    session,
                    reply,
                    workspace_id=workspace.id,
                    corrector=cli_card_corrector(BRANCH_TRIAGE_CLI_PROFILE, workspace),
                )
                _settle(
                    session,
                    assistant_id,
                    content=settled.content,
                    status="complete",
                    parts_json=settled.parts_json,
                )
            except Exception as exc:
                logger.exception("Branch triage turn failed: %s", assistant_id)
                _settle(
                    session,
                    assistant_id,
                    content=format_agent_unavailable(TRIAGE_AGENT_NAME, exc),
                    status="failed",
                )
    except Exception:
        # Never leave the row pending: a stuck `pending` disables the composer, which is
        # exactly the deadlock this design exists to prevent.
        logger.exception("Background branch triage turn crashed: %s", assistant_id)
        try:
            with Session(engine) as session:
                assistant = session.get(BranchTriageMessage, assistant_id)
                if assistant and assistant.status == "pending":
                    _settle(
                        session,
                        assistant_id,
                        content=f"{TRIAGE_AGENT_NAME} unavailable: internal error",
                        status="failed",
                    )
        except Exception:
            logger.exception("Failed to settle branch triage turn %s after crash", assistant_id)


def _latest_user_content(session: Session, workspace_id: str, branch: str) -> str:
    latest_user = session.exec(
        select(BranchTriageMessage)
        .where(
            BranchTriageMessage.workspace_id == workspace_id,
            BranchTriageMessage.branch == branch,
            BranchTriageMessage.role == "user",
        )
        .order_by(BranchTriageMessage.created_at.desc())
        .limit(1)
    ).first()
    return latest_user.content if latest_user else ""


def schedule_branch_triage_turn(assistant_id: str) -> None:
    """Queue turn execution without blocking the API request thread."""
    start_in_background(
        execute_branch_triage_turn_background,
        (assistant_id,),
        name=f"loregarden-branch-triage-{assistant_id[:8]}",
    )


def fail_interrupted_branch_triage_turns(
    session: Session, *, message: str = INTERRUPTED_TURN_MESSAGE
) -> list[BranchTriageMessage]:
    """Settle turns orphaned by a restart so no branch chat stays stuck working.

    Same liveness test as the Home sweep, for the same reason and off the same
    permission-bridge spawn: branch triage records its agent pid too, so a turn
    still working through a restart keeps its row (lg-carry-product-3340).
    """
    pending = session.exec(
        select(BranchTriageMessage).where(BranchTriageMessage.status == "pending")
    ).all()
    orphaned = [assistant for assistant in pending if turn_agent_is_gone(session, assistant.run_id)]
    settled: list[BranchTriageMessage] = []
    for assistant in orphaned:
        assistant.content = message
        assistant.status = "failed"
        session.add(assistant)
        if assistant.run_id:
            run = session.get(AgentRun, assistant.run_id)
            if run:
                run_state.fail_run_in_place(
                    session,
                    run,
                    message,
                    caller="branch_triage_run_service.fail_interrupted_branch_triage_turns",
                )
        settled.append(assistant)
    if settled:
        session.commit()
    for assistant in settled:
        _start_next_queued_for(session, assistant)
    return settled


def cancel_branch_triage_turn(
    session: Session,
    workspace: Workspace,
    branch: str,
    *,
    message: str = CANCELLED_TURN_MESSAGE,
) -> BranchTriageMessage | None:
    """Stop the branch's in-flight turn and unlock the composer immediately.

    Mirrors ``baxter_chat_run_service.cancel_baxter_chat_turn``, and for the
    reason that surface has one: the restart reaper only runs at startup, so a
    turn whose CLI hangs while the server keeps serving leaves ``run_status``
    at ``running`` with nothing an operator can do about it.

    Settles the pending assistant row first — that is what ``run_status`` and
    the composer's busy flag key on. Then asks any matching workspace
    ``AgentRun`` to stop cooperatively so the turn stops burning tokens.
    """
    request_chat_run_cancel(session, workspace.id, stage_key=BRANCH_TRIAGE_STAGE_KEY)

    pending = latest_pending_turn(session, workspace.id, branch)
    if not pending:
        cancel_wait(
            session,
            ChatSurface.BRANCH_TRIAGE,
            thread_key(ChatSurface.BRANCH_TRIAGE, workspace_slug=workspace.slug, branch=branch),
        )
        return None

    return _settle(session, pending.id, content=message, status="failed")


def _workspace_branch(session: Session, key: str) -> tuple[Workspace, str]:
    slug, branch = branch_thread_parts(key)
    workspace = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if workspace is None:
        raise ChatThreadGoneError(f"Workspace {slug} is gone")
    return workspace, branch


def _branch_busy(session: Session, key: str) -> bool:
    workspace, branch = _workspace_branch(session, key)
    return latest_pending_turn(session, workspace.id, branch) is not None


def _start_queued_branch_turn(session: Session, key: str, content: str):
    workspace, branch = _workspace_branch(session, key)
    _user, assistant = start_branch_triage_run(session, workspace, branch, content)
    return lambda: schedule_branch_triage_turn(assistant.id)


register_surface(
    ChatSurface.BRANCH_TRIAGE,
    QueueSurface(busy=_branch_busy, start=_start_queued_branch_turn),
)
