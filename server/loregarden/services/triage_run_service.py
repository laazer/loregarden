"""Interactive triage turns: tool-using Baxter via the shared agent-turn runner.

Deliberately separate from ``run_service.py``'s stage-run executor — a triage
turn must not check out a git branch, advance the workflow stage, or call
``OrchestrationService.complete_run()``. It is a side channel, not the active
workflow stage.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Sequence
from contextlib import nullcontext
from datetime import datetime, timezone

from loregarden.agents.registry import get_agent
from loregarden.agents.usage_absent import ensure_terminal_usage_status
from loregarden.core.background import InlineSwitch, runs_inline, start_in_background
from loregarden.db.session import engine
from loregarden.models.domain import (
    AgentRun,
    ChatAdvisoryCause,
    ChatSurface,
    ChatWait,
    RunStatus,
    Ticket,
    TriageMessage,
    Workspace,
)
from loregarden.models.domain.status_groups import IN_PROGRESS_RUN_STATUSES, UNFINISHED_RUN_STATUSES
from loregarden.services.agent_turn_runner import (
    AgentTurnRequest,
    TurnIntent,
    resolve_chat_intent,
    run_agent_turn,
)
from loregarden.services.chat_beside_stage import deliver_to_running_stage
from loregarden.services.chat_primitives import cli_card_corrector, settle_reply
from loregarden.services.chat_primitives.repair import CardCorrector
from loregarden.services.chat_publish import report_ticket_turn
from loregarden.services.chat_question_answer import ensure_triage_question_open
from loregarden.services.chat_queue import (
    ChatThreadGoneError,
    QueueSurface,
    register_surface,
    start_next_queued,
)
from loregarden.services.chat_thinking import (
    finish_chat_turn_thinking,
    with_thinking_part,
)
from loregarden.services.chat_turn_resume import (
    RESUMING_TURN_MESSAGE,
    may_resume,
    take_over,
    turn_sections,
)
from loregarden.services.chat_turn_survival import turn_agent_is_gone, work_turn_here
from loregarden.services.chat_wait import (
    attach_continuation_run,
    cancel_wait,
)
from loregarden.services.cli_agent_runner import stub_response
from loregarden.services.cli_auth_errors import format_agent_unavailable
from loregarden.services.cli_settings import CHAT_SURFACE_DEFAULT, resolve_chat_adapter
from loregarden.services.interruption_messages import restart_interruption_message
from loregarden.services.runs import run_state
from loregarden.services.runs.run_cancellation import request_cancel
from loregarden.services.runs.run_concurrency import (
    TRIAGE_STAGE_KEY,
    find_active_run,
    new_run_code,
)
from loregarden.services.runs.run_lease import supervised
from loregarden.services.runs.run_service import fail_stale_handoff_runs
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.triage_service import (
    TRIAGE_AGENT_ID,
    TRIAGE_AGENT_NAME,
    TRIAGE_CLI_PROFILE,
    apply_triage_runtime_overrides,
    build_triage_prompt,
    list_triage_messages,
    resolve_ticket_chat_mode,
)
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


INTERRUPTED_TURN_MESSAGE = restart_interruption_message(
    TRIAGE_AGENT_NAME, "did not finish this turn. Send the message again."
)


CANCELLED_TURN_MESSAGE = f"Stopped before {TRIAGE_AGENT_NAME} finished this turn."


class TriageConflictError(ValueError):
    """Raised when a triage turn can't start because a run is already in flight."""


def _run_code() -> str:
    return f"run_{secrets.token_hex(3)}"


def start_triage_run(
    session: Session,
    ticket: Ticket,
    content: str,
    *,
    auto_approve: bool = False,
    answers_question: str | None = None,
) -> tuple[TriageMessage, AgentRun]:
    """Validate, guard concurrency, persist the user message, and queue a run.

    Does not execute anything — call ``schedule_triage_turn(run.id)`` next.
    ``answers_question`` names the question card this turn answers, which must
    still be open (see ``chat_question_answer``).
    """
    text = content.strip()
    if not text:
        raise ValueError("Message cannot be empty")

    # A terminal-handoff run that was never pasted (or whose terminal died) sits
    # RUNNING forever with no process behind it — reap provably dead ones so a
    # phantom run cannot lock the operator out of chat.
    fail_stale_handoff_runs(session, ticket_id=ticket.id)

    # Only another Baxter turn blocks this one. A stage run on the ticket does
    # not: the operator is talking to Baxter, not to whichever agent the
    # pipeline happens to be running, and refusing here is what pushed every
    # message onto that agent's log (the aside channel) for as long as the
    # ticket was working. The turn still cannot collide with the stage — it is
    # forced read-only at execution time, see `_intent_beside_stage`.
    if find_active_run(session, ticket.id, only_agent_id=TRIAGE_AGENT_ID):
        raise TriageConflictError(
            f"{TRIAGE_AGENT_NAME} is still answering on this ticket — wait for that reply."
        )
    # An outstanding wait does not refuse the operator: the wait holds while
    # their turn runs (`chat_wait_watch.held_by_a_turn_in_flight`). A card's
    # answer sent while a turn runs is kept instead of refused (`chat_queue`).
    if answers_question:
        ensure_triage_question_open(session, ticket.id, answers_question)

    user_message = TriageMessage(ticket_id=ticket.id, role="user", content=text)
    session.add(user_message)
    ticket.revision += 1
    ticket.updated_at = datetime.now(timezone.utc)
    session.add(ticket)

    run = AgentRun(
        run_code=_run_code(),
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=TRIAGE_AGENT_ID,
        stage_key=TRIAGE_STAGE_KEY,
        status=RunStatus.QUEUED,
        auto_approve=auto_approve,
    )
    session.add(run)
    session.commit()
    session.refresh(user_message)
    session.refresh(run)

    user_message.run_id = run.id
    session.add(user_message)
    session.commit()
    session.refresh(user_message)

    return user_message, run


def _unprompted_run(ticket: Ticket, origin: AgentRun) -> AgentRun:
    """A queued turn the control plane starts, on ``origin``'s terms."""
    return AgentRun(
        run_code=new_run_code(),
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=TRIAGE_AGENT_ID,
        stage_key=TRIAGE_STAGE_KEY,
        status=RunStatus.QUEUED,
        auto_approve=origin.auto_approve,
        worktree_id=origin.worktree_id,
    )


def start_triage_continuation(
    session: Session,
    ticket: Ticket,
    *,
    origin: AgentRun,
    wait: ChatWait,
    riders: Sequence[ChatWait] = (),
) -> AgentRun:
    """Mint a new triage AgentRun for a finished wait. No user row."""
    run = _unprompted_run(ticket, origin)
    session.add(run)
    session.commit()
    session.refresh(run)
    attach_continuation_run(session, wait, run.id, riders)
    if not runs_inline(InlineSwitch.RUNS):
        schedule_triage_turn(run.id)
    return run


def _intent_beside_stage(
    session: Session, ticket: Ticket, adapter: str, operator_message: str
) -> tuple[TurnIntent, str]:
    """This turn's intent and, when advisory, the operator-facing reason.

    Decided at execution rather than when the message was queued: that is when
    the overlap with a stage run would happen, and the stage may have started
    or finished in between. See ``resolve_ticket_chat_mode``.

    Beside a running stage, the operator's message is delivered to that stage
    here (`chat_beside_stage`), and the reason says where it went, so the
    turn neither asks the operator to record it nor claims it was ignored.
    """
    mode = resolve_ticket_chat_mode(session, ticket, adapter)
    if mode.can_act:
        return resolve_chat_intent(adapter), ""
    if mode.cause is not ChatAdvisoryCause.STAGE_RUN_IN_FLIGHT or not operator_message:
        return "advisory", mode.reason
    delivery = deliver_to_running_stage(session, ticket.id, operator_message)
    if delivery is None:
        return "advisory", mode.reason
    return "advisory", f"{mode.reason} {delivery.sentence()}"


class TriageTurnExecutor:
    def __init__(self, session: Session) -> None:
        self.session = session

    def execute(self, run: AgentRun, ticket: Ticket) -> None:
        workspace = workspace_for_ticket(self.session, ticket)
        if not workspace:
            self._finish(
                run, ticket, status=RunStatus.FAILED, reply="", stderr="Ticket workspace not found"
            )
            return

        effective_workspace = apply_triage_runtime_overrides(workspace, ticket)
        stub = stub_response(TRIAGE_CLI_PROFILE)
        if stub is not None:
            self._finish(run, ticket, status=RunStatus.SUCCEEDED, reply=stub, stderr="")
            return

        agent = get_agent(TRIAGE_AGENT_ID) or {}
        # Chat surface, so the workspace's pipeline `cli_adapter` does not apply —
        # see `resolve_chat_adapter`. An operator who does want this rail on
        # another provider sets it per ticket via `triage_runtime_json`.
        selected = resolve_chat_adapter(
            surface_default=CHAT_SURFACE_DEFAULT,
            override_json=ticket.triage_runtime_json,
        )
        # Capability map — not adapter name. Codex/Cursor/LM Studio execute via
        # writable oneshot; Claude via the permission bridge.
        history = list_triage_messages(self.session, ticket.id)
        latest_user_message = history[-1].content if history and history[-1].role == "user" else ""
        intent, advisory_reason = _intent_beside_stage(
            self.session, ticket, selected, latest_user_message
        )
        # Bound once: three sites downstream turn on it, and the third was
        # enough for the string-vocabulary gate to call it an untyped vocabulary
        # — which it is, until `TurnIntent` stops being a Literal alias.
        acting = intent == "execute"
        extra = turn_sections(self.session, run.id)
        prompt = build_triage_prompt(
            ticket,
            history,
            latest_user_message,
            session=self.session,
            agent=agent,
            interactive=acting,
            advisory_reason=advisory_reason,
            extra_sections=extra,
        )
        try:
            turn = run_agent_turn(
                AgentTurnRequest(
                    session=self.session,
                    workspace=effective_workspace,
                    prompt=prompt,
                    profile=TRIAGE_CLI_PROFILE,
                    agent=agent,
                    intent=intent,
                    adapter=selected,
                    turn_id=run.id,
                    run_id=run.id,
                    manage_run=False,
                    ticket=ticket if acting else None,
                    claude_model_env="LOREGARDEN_TRIAGE_CLAUDE_MODEL",
                    track_workflow_stage=False,
                    surface=ChatSurface.TICKET_TRIAGE,
                )
            )
            reply = turn.reply
            if acting:
                reply += self._work_note(turn.run_id, ticket, effective_workspace)
            self._finish(
                run,
                ticket,
                status=RunStatus.SUCCEEDED,
                reply=reply,
                stderr="",
                corrector=cli_card_corrector(TRIAGE_CLI_PROFILE, effective_workspace),
            )
        except Exception as exc:  # noqa: BLE001 - any provider error is recorded as a FAILED run
            self._finish(
                run,
                ticket,
                status=RunStatus.FAILED,
                reply=format_agent_unavailable(TRIAGE_AGENT_NAME, exc),
                stderr=str(exc)[:4000],
            )

    def _work_note(self, run_id: str, ticket: Ticket, workspace: Workspace) -> str:
        """Where this turn's edits are, appended to the reply.

        An acting turn now writes into the ticket's worktree rather than the
        shared checkout, which is the fix — but a branch the operator is never
        told about is only a quieter version of the same problem.
        """
        try:
            outcome = report_ticket_turn(self.session, run_id, ticket, workspace)
        except Exception as exc:  # noqa: BLE001 - the reply must still carry the failure
            logger.exception("Could not report where triage run %s wrote", run_id)
            return f"\n\n---\n**Could not determine where this turn's work landed:** {exc}"
        return outcome.as_note() if outcome else ""

    def _already_answered(self, run_id: str) -> bool:
        """Whether this turn's thread already holds a reply for ``run_id``."""
        reply = self.session.exec(
            select(TriageMessage.id).where(
                TriageMessage.run_id == run_id, TriageMessage.role == "assistant"
            )
        ).first()
        return reply is not None

    def _finish(
        self,
        run: AgentRun,
        ticket: Ticket,
        *,
        status: RunStatus,
        reply: str,
        stderr: str,
        corrector: CardCorrector | None = None,
    ) -> None:
        """Settle the run and store its reply; ``corrector`` is for a model's reply only."""
        # Held before the re-read: the run row is what identifies this turn's
        # thinking channel, and a re-read that comes back empty must still
        # release it rather than leave the row behind.
        turn_id = run.id
        run = self.session.get(AgentRun, run.id)
        if run:
            # Triage settles skip complete_run; close UNKNOWN after the chat
            # usage_sink has had its chance (or for never-spawned failures).
            ensure_terminal_usage_status(self.session, run)
            if run_state.settle(
                run, status, failure_text=stderr, caller="triage_run_service._finish"
            ):
                run.stderr = stderr[:4000]
                run.finished_at = datetime.now(timezone.utc)
            elif self._already_answered(run.id):
                # A stop or restart reap ended this turn and replied for it; its
                # verdict, stderr and reply stand (`settle` logged the refusal).
                finish_chat_turn_thinking(self.session, turn_id)
                self.session.commit()
                return
            self.session.add(run)
        settled = settle_reply(
            self.session,
            reply or (stderr[:2000] if status == RunStatus.FAILED else "(no reply)"),
            workspace_id=ticket.workspace_id,
            corrector=corrector,
        )
        # Always taken, including on the failure paths: what the agent was
        # working through when it died is the most useful thing it produced.
        thinking = finish_chat_turn_thinking(self.session, turn_id)
        assistant_message = TriageMessage(
            ticket_id=ticket.id,
            role="assistant",
            content=settled.content,
            # Resolved at write time so the thread renders its cards after a
            # reload instead of degrading to the raw fenced JSON.
            parts_json=with_thinking_part(settled.parts_json, thinking, content=settled.content),
            run_id=run.id if run else None,
        )
        self.session.add(assistant_message)
        self.session.commit()
        start_next_queued(self.session, ChatSurface.TICKET_TRIAGE, ticket.id)


def _skip_ended_turn(session: Session, run: AgentRun, ticket: Ticket) -> None:
    """Leave a turn something ended before it started (a cancel while queued).

    Replies for it when nothing has, so the thread does not wait on a turn that
    will never answer.
    """
    session.refresh(run)
    logger.warning(
        "Triage turn %s was %s before its starter ran; not starting it",
        run.run_code,
        run.status.value,
    )
    if TriageTurnExecutor(session)._already_answered(run.id):
        return
    session.add(
        TriageMessage(
            ticket_id=ticket.id, role="assistant", content=CANCELLED_TURN_MESSAGE, run_id=run.id
        )
    )
    session.commit()
    start_next_queued(session, ChatSurface.TICKET_TRIAGE, ticket.id)


def execute_triage_turn_background(run_id: str) -> None:
    """Fresh-session background execution; mirrors run_service.execute_agent_run_background."""
    try:
        with Session(engine) as session:
            run = session.get(AgentRun, run_id)
            if not run:
                logger.error("Background triage run not found: %s", run_id)
                return
            ticket = session.get(Ticket, run.ticket_id)
            if not ticket:
                logger.error("Background triage run ticket not found: %s", run_id)
                return
            work_turn_here(run.id)
            if not run_state.claim(
                session,
                run,
                RunStatus.RUNNING,
                caller="triage_run_service.execute_triage_turn_background",
            ):
                _skip_ended_turn(session, run, ticket)
                return
            run.started_at = datetime.now(timezone.utc)
            session.add(run)
            session.commit()
            # Renewed like every other supervised run: without it a triage turn
            # that thinks for longer than AGENT_RUN_LEASE is reaped mid-answer
            # by the sweep — 7 of the 10 lease expiries in the fortnight before
            # this were Baxter turns with `last_seen_at` never stamped.
            #
            # No host lease, as Home and branch chat take none
            # (`agent_turn_runner`): a person is waiting on this turn, and the
            # heavy work it starts takes its own lease through `capacity run`.
            # Claimed in the ordinary line, 7 of 93 turns in the month to
            # 2026-11-13 sat over 5 minutes behind pre-push suites, one 29
            # (lg-milestone-that-1425's triage, twice).
            with supervised(run.id, nullcontext()):
                TriageTurnExecutor(session).execute(run, ticket)
    except Exception as exc:
        logger.exception("Background triage turn failed: %s", run_id)
        try:
            with Session(engine) as session:
                run = session.get(AgentRun, run_id)
                if run and run.status in IN_PROGRESS_RUN_STATUSES:
                    run_state.transition(
                        run,
                        RunStatus.FAILED,
                        failure_text=str(exc),
                        caller="triage_run_service.execute_triage_turn_background",
                    )
                    run.stderr = str(exc)[:4000]
                    run.finished_at = datetime.now(timezone.utc)
                    session.add(run)
                    ticket = session.get(Ticket, run.ticket_id)
                    if ticket:
                        session.add(
                            TriageMessage(
                                ticket_id=ticket.id,
                                role="assistant",
                                content=format_agent_unavailable(TRIAGE_AGENT_NAME, exc),
                                run_id=run.id,
                            )
                        )
                    session.commit()
                    if ticket:
                        start_next_queued(session, ChatSurface.TICKET_TRIAGE, ticket.id)
        except Exception:
            logger.exception(
                "Failed to mark triage run %s as failed after background error", run_id
            )


def fail_interrupted_triage_turns(
    session: Session, *, message: str = INTERRUPTED_TURN_MESSAGE
) -> list[AgentRun]:
    """Settle triage turns orphaned by a restart, replying in the chat.

    Deliberately does not call ``OrchestrationService.complete_run()`` — a triage turn
    must not advance the workflow stage (see this module's docstring). Without the
    assistant message the operator's turn just goes silent and looks dropped.

    A ticket turn that may be picked up again leaves a queued stand-in, which
    `start_queued_chat_turns` starts once this server answers (`chat_turn_resume`).

    Home-chat and branch-triage also mint ``agent_id=triage`` runs, but with a null
    ``ticket_id``. Those surfaces have their own pending-message reapers; this
    path only writes ``triage_messages`` for ticket-scoped turns. Ticket-less
    orphans are still marked failed so they cannot hold the composer forever.

    Orphaned, not merely unfinished: every chat surface shares this agent id, so
    selecting on status alone failed turns whose CLI was alive — and this reaper
    runs before the Home and branch ones, so their liveness test could never see
    the run it had already failed. The turn then read as gone, and
    `register_chat_wait` refused `no_in_flight_turn` for the rest of it, which is
    how a thread driving an initiative lost every wake it registered
    (lg-carry-product-3523). `turn_agent_is_gone` spares what it cannot prove is
    dead; the chat-turn liveness invariant asks again each reconcile pass.
    """
    unfinished = session.exec(
        select(AgentRun).where(
            AgentRun.agent_id == TRIAGE_AGENT_ID,
            col(AgentRun.status).in_(UNFINISHED_RUN_STATUSES),
        )
    ).all()
    orphaned = [run for run in unfinished if turn_agent_is_gone(session, run.id)]
    settled: list[AgentRun] = []
    for run in orphaned:
        ticket = session.get(Ticket, run.ticket_id) if run.ticket_id else None
        resuming = ticket is not None and may_resume(session, run)
        said = RESUMING_TURN_MESSAGE if resuming else message
        # First: it commits, and the run must not end without its reply.
        thinking = finish_chat_turn_thinking(session, run.id)
        run_state.fail_run_in_place(
            session, run, said, caller="triage_run_service.fail_interrupted_triage_turns"
        )
        if ticket is not None:
            session.add(
                TriageMessage(
                    ticket_id=ticket.id,
                    role="assistant",
                    content=said,
                    parts_json=with_thinking_part("[]", thinking, content=said),
                    run_id=run.id,
                )
            )
            if resuming:
                take_over(session, run, _unprompted_run(ticket, run))
        settled.append(run)
    if settled:
        session.commit()
    for ticket_id in {run.ticket_id for run in settled if run.ticket_id}:
        start_next_queued(session, ChatSurface.TICKET_TRIAGE, ticket_id)
    return settled


def schedule_triage_turn(run_id: str) -> None:
    """Queue triage-turn execution without blocking the API request thread."""
    start_in_background(
        execute_triage_turn_background, (run_id,), name=f"loregarden-triage-{run_id[:8]}"
    )


def cancel_triage_turn(
    session: Session,
    ticket_id: str,
    *,
    message: str = CANCELLED_TURN_MESSAGE,
) -> AgentRun | None:
    """Stop this ticket's in-flight triage turn and reply in the chat.

    The fourth surface to get a stop, and the last: ``ChatSession.stop`` is
    required now, so a chat that cannot be stopped no longer type-checks.

    Settles the run by hand rather than through ``OrchestrationService`` for the
    reason this module exists (see the module docstring, and
    ``fail_interrupted_triage_turns``): a triage turn is a side channel, and
    completing it through the orchestrator would advance the ticket's workflow
    stage off a chat message.

    ``request_cancel`` is still safe to ask first — ``find_active_run`` only
    returns RUNNING and AWAITING_PERMISSION runs, and neither of those branches
    calls ``complete_run``. It is what reaches a live CLI subprocess, so without
    it the row settles while the agent keeps burning tokens.
    """
    run = find_active_run(session, ticket_id, only_agent_id=TRIAGE_AGENT_ID)
    if not run:
        cancel_wait(session, ChatSurface.TICKET_TRIAGE, ticket_id)
        return None

    try:
        request_cancel(session, run)
    except ValueError:
        # Past the point a request helps. The message below is what the operator
        # is waiting on, so this is not a failure of the stop.
        logger.warning("Triage run %s would not take a cancel request", run.id)

    run_state.fail_run_in_place(
        session, run, message, caller="triage_run_service.cancel_triage_turn"
    )
    session.add(
        TriageMessage(
            ticket_id=ticket_id,
            role="assistant",
            content=message,
            run_id=run.id,
        )
    )
    session.commit()
    start_next_queued(session, ChatSurface.TICKET_TRIAGE, ticket_id)
    return run


def _triage_busy(session: Session, ticket_id: str) -> bool:
    if session.get(Ticket, ticket_id) is None:
        raise ChatThreadGoneError(f"Ticket {ticket_id} is gone")
    # Unfinished, not `find_active_run`'s in-progress: a turn scheduled but not
    # yet claimed is QUEUED, and starting a queued message beside it is two turns.
    turn = session.exec(
        select(AgentRun.id).where(
            AgentRun.ticket_id == ticket_id,
            AgentRun.agent_id == TRIAGE_AGENT_ID,
            col(AgentRun.status).in_(UNFINISHED_RUN_STATUSES),
        )
    ).first()
    return turn is not None


def _start_queued_triage_turn(session: Session, ticket_id: str, content: str):
    ticket = session.get(Ticket, ticket_id)
    if ticket is None:
        raise ChatThreadGoneError(f"Ticket {ticket_id} is gone")
    _user, run = start_triage_run(session, ticket, content)
    return lambda: schedule_triage_turn(run.id)


register_surface(
    ChatSurface.TICKET_TRIAGE,
    QueueSurface(
        busy=_triage_busy,
        start=_start_queued_triage_turn,
    ),
)
