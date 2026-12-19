"""Ticket-scoped triage chat with full work-item context."""

from __future__ import annotations

import json

from loregarden.agents.chat_role_prompt import (
    chat_posture_blocks,
    chat_role_blocks,
    chat_ui_primitives_blocks,
)
from loregarden.agents.mcp_context import build_mcp_triage_context
from loregarden.agents.prompt_blocks import raw_block
from loregarden.agents.registry import get_agent
from loregarden.agents.ticket_drive_prompt import ticket_drive_blocks
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalStatus,
    ChatSurface,
    RunStatus,
    Ticket,
    TriageMessage,
    Workspace,
    WorkspaceRuntimeSettings,
    WorkspaceRuntimeUpdate,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.status_groups import IN_PROGRESS_RUN_STATUSES
from loregarden.services.agent_turn_runner import (
    AdapterCapabilities,
    TurnIntent,
    adapter_capabilities,
    resolve_chat_intent,
)
from loregarden.services.approval_views import approval_views
from loregarden.services.chat_mode import ChatModeView, resolve_chat_mode, stage_run_in_flight
from loregarden.services.chat_primitives import cli_card_corrector, load_parts_json, settle_reply
from loregarden.services.chat_queue import queued_for, queued_view
from loregarden.services.chat_thinking import ChatTurnThinkingSink
from loregarden.services.chat_wait import WaitLanding, outstanding_for, wait_payload
from loregarden.services.cli_agent_runner import (
    CliAgentProfile,
    run_cli_agent_turn,
    stub_response,
)
from loregarden.services.cli_auth_errors import format_agent_unavailable
from loregarden.services.cli_settings import (
    CHAT_SURFACE_DEFAULT,
    VALID_CLI_ADAPTERS,
    apply_runtime_overrides,
    parse_runtime_settings,
    resolve_chat_adapter,
)
from loregarden.services.codex_model_availability import require_available_codex_model
from loregarden.services.gates.gate_checklist import gate_checklist_for_ticket
from loregarden.services.hierarchy_service import collect_ticket_scope_ids
from loregarden.services.landing_status import landing_summary, ticket_landing_status
from loregarden.services.review_kit import TicketReviewKit, review_kits_for
from loregarden.services.runs.run_concurrency import find_stage_run_beside_chat
from loregarden.services.studio_agent_prompt import build_studio_prompt_sections
from loregarden.services.ticket_done_check import done_check_lines, ticket_done_check
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.triage_decision_section import build_decision_section
from sqlmodel import Session, col, select

TRIAGE_AGENT_ID = "triage"
TRIAGE_AGENT_NAME = "Baxter"
MAX_TRIAGE_HISTORY_MESSAGES = 12
MAX_TRIAGE_MESSAGE_CHARS = 2000
MAX_TRIAGE_DESCRIPTION_CHARS = 4000

TRIAGE_CLI_PROFILE = CliAgentProfile(
    agent_id=TRIAGE_AGENT_ID,
    assistant_label=TRIAGE_AGENT_NAME,
    cli_label="Triage",
    stub_env="LOREGARDEN_TRIAGE_STUB_RESPONSE",
    timeout_env="LOREGARDEN_TRIAGE_TIMEOUT",
    tmp_prefix="loregarden-triage-",
    # Runaway-output guard only: a long answer is the answer. Anything past this is
    # cut with a visible marker (see `cap_reply`).
    reply_cap=200_000,
)


def get_triage_runtime(ticket: Ticket) -> WorkspaceRuntimeSettings:
    return parse_runtime_settings(ticket.triage_runtime_json)


def set_triage_runtime(
    session: Session,
    ticket: Ticket,
    body: WorkspaceRuntimeUpdate,
) -> WorkspaceRuntimeSettings:
    if body.cli_adapter not in VALID_CLI_ADAPTERS:
        raise ValueError(f"Invalid cli_adapter: {body.cli_adapter}")
    payload = {
        "cli_adapter": body.cli_adapter,
        "claude_model": body.claude_model.strip(),
        "cursor_model": body.cursor_model.strip(),
        "codex_model": require_available_codex_model(body.codex_model),
        "lmstudio_base_url": body.lmstudio_base_url.strip(),
        "lmstudio_model": body.lmstudio_model.strip(),
    }
    ticket.triage_runtime_json = json.dumps(payload)
    ticket.updated_at = utcnow()
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return get_triage_runtime(ticket)


def apply_triage_runtime_overrides(workspace: Workspace, ticket: Ticket) -> Workspace:
    return apply_runtime_overrides(workspace, ticket.triage_runtime_json)


def list_triage_messages(
    session: Session, ticket_id: str, *, limit: int = 200
) -> list[TriageMessage]:
    return list(
        session.exec(
            select(TriageMessage)
            .where(TriageMessage.ticket_id == ticket_id)
            .order_by(TriageMessage.created_at.asc())
            .limit(limit)
        ).all()
    )


def list_ticket_approvals(session: Session, ticket_id: str) -> tuple[list[dict], list[dict]]:
    scope_ids = collect_ticket_scope_ids(session, ticket_id)
    pending = session.exec(
        select(Approval)
        .where(col(Approval.ticket_id).in_(scope_ids), Approval.status == ApprovalStatus.PENDING)
        .order_by(Approval.created_at.asc())
    ).all()
    recent = session.exec(
        select(Approval)
        .where(col(Approval.ticket_id).in_(scope_ids), Approval.status != ApprovalStatus.PENDING)
        .order_by(Approval.resolved_at.desc(), Approval.created_at.desc())
        .limit(24)
    ).all()
    views = approval_views(session, [*pending, *recent])
    return views[: len(pending)], views[len(pending) :]


def triage_run_status(session: Session, ticket_id: str) -> tuple[str, str | None]:
    """Return (run_status, active_run_id) for the ticket's latest triage turn."""
    latest_run = session.exec(
        select(AgentRun)
        .where(AgentRun.ticket_id == ticket_id, AgentRun.agent_id == TRIAGE_AGENT_ID)
        .order_by(AgentRun.created_at.desc())
        .limit(1)
    ).first()
    if latest_run is not None and latest_run.status == RunStatus.AWAITING_PERMISSION:
        return "awaiting_input", latest_run.id
    if latest_run is not None and latest_run.status in (RunStatus.QUEUED, RunStatus.RUNNING):
        return "running", latest_run.id
    if outstanding_for(session, ChatSurface.TICKET_TRIAGE, ticket_id) is not None:
        return "waiting", None
    return "idle", None


def resolve_chat_capabilities(override_json: str = "") -> tuple[AdapterCapabilities, TurnIntent]:
    """What a Baxter rail can actually do, resolved the same way the turn
    executor resolves it.

    Published on the snapshots so the operator can see whether Baxter can act
    before they ask it to. An advisory rail and an executing rail are
    indistinguishable in the transcript until a turn fails to do the thing it
    was asked for.
    """
    adapter = resolve_chat_adapter(
        surface_default=CHAT_SURFACE_DEFAULT,
        override_json=override_json,
    )
    return adapter_capabilities(adapter), resolve_chat_intent(adapter)


def resolve_ticket_chat_mode(session: Session, ticket: Ticket, adapter: str) -> ChatModeView:
    """The mode the ticket rail's next turn runs in — snapshot and turn alike.

    An acting turn writes into the ticket's worktree, which is where a running
    stage agent writes too, so while one is in flight Baxter answers read-only.
    One function for the badge and the executor, so the panel cannot promise an
    edit the turn then declines.

    Except a stage this chat checked out itself (`checked_out_by_run_id`): the
    chat *is* the writer behind that run, so there is nothing to collide with,
    and read-only would leave it unable to commit, finish or release the stage
    it holds — the deadlock blob-sprite-studio-227 sat in on 2026-12-04.
    """
    mode = resolve_chat_mode(adapter)
    if not mode.can_act:
        return mode
    stage_run = find_stage_run_beside_chat(session, ticket.id)
    if stage_run is None:
        return mode
    return stage_run_in_flight(
        stage_run.agent_id,
        stage_run.stage_key,
        run_code=stage_run.run_code,
        external_harness=stage_run.external_harness.value if stage_run.external_harness else "",
    )


def _checkout_note(run: AgentRun) -> str:
    """Who is behind an in-flight external checkout, as the run list states it.

    Without it the chat read its own checkout as some other agent it could not
    reach (blob-sprite-studio-227, 2026-12-04) and sent the operator to the UI.
    """
    if run.status not in IN_PROGRESS_RUN_STATUSES or run.external_harness is None:
        return ""
    if run.checked_out_by_run_id:
        return (
            " · checked out by this ticket's chat — yours to commit and release with "
            "loregarden_finish_external_stage"
        )
    return " · external checkout held outside this chat; no process runs it here"


def triage_snapshot(session: Session, ticket: Ticket) -> dict:
    pending, recent = list_ticket_approvals(session, ticket.id)
    messages = list_triage_messages(session, ticket.id)
    run_status, active_run_id = triage_run_status(session, ticket.id)
    capabilities, intent = resolve_chat_capabilities(ticket.triage_runtime_json)
    mode = resolve_ticket_chat_mode(session, ticket, capabilities.adapter)
    wait = outstanding_for(session, ChatSurface.TICKET_TRIAGE, ticket.id)
    return {
        "pending_approvals": pending,
        "recent_approvals": recent,
        "adapter_capabilities": capabilities.as_dict(),
        "chat_intent": intent if mode.can_act else "advisory",
        "chat_mode": mode.as_dict(),
        "messages": [
            {
                "id": msg.id,
                "role": msg.role,
                "content": msg.content,
                "parts": load_parts_json(msg.parts_json),
                "created_at": msg.created_at.isoformat(),
            }
            for msg in messages
        ]
        + [queued_view(row) for row in queued_for(session, ChatSurface.TICKET_TRIAGE, ticket.id)],
        "runtime": get_triage_runtime(ticket).model_dump(),
        "run_status": run_status,
        "active_run_id": active_run_id,
        "wait": wait_payload(wait, landing=_landing_line(session, ticket))
        if wait is not None
        else None,
    }


def _landing_line(session: Session, ticket: Ticket) -> WaitLanding | None:
    """The ticket's landing in flight, for a wait card on its chat; None when none."""
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        return None
    status = ticket_landing_status(session, ticket, workspace)
    summary = landing_summary(status)
    if not summary:
        return None
    return WaitLanding(summary=summary, done=status.progress_done, total=status.progress_total)


def send_triage_message(session: Session, ticket: Ticket, content: str) -> dict:
    text = content.strip()
    if not text:
        raise ValueError("Message cannot be empty")

    user_message = TriageMessage(ticket_id=ticket.id, role="user", content=text)
    session.add(user_message)
    ticket.revision += 1
    ticket.updated_at = utcnow()
    session.add(ticket)
    session.commit()
    session.refresh(user_message)

    workspace = workspace_for_ticket(session, ticket)
    corrector = (
        cli_card_corrector(TRIAGE_CLI_PROFILE, apply_triage_runtime_overrides(workspace, ticket))
        if workspace
        else None
    )
    try:
        reply = invoke_triage_model(session, ticket, text)
    except Exception as exc:  # noqa: BLE001 - any provider error becomes a visible "unavailable" reply
        reply = format_agent_unavailable(TRIAGE_AGENT_NAME, exc)
        corrector = None

    settled = settle_reply(session, reply, workspace_id=ticket.workspace_id, corrector=corrector)
    assistant_message = TriageMessage(
        ticket_id=ticket.id,
        role="assistant",
        content=settled.content,
        parts_json=settled.parts_json,
    )
    session.add(assistant_message)
    session.add(ticket)
    session.commit()
    session.refresh(assistant_message)

    return {
        "user_message": {
            "id": user_message.id,
            "role": user_message.role,
            "content": user_message.content,
            "created_at": user_message.created_at.isoformat(),
        },
        "assistant_message": {
            "id": assistant_message.id,
            "role": assistant_message.role,
            "content": assistant_message.content,
            "parts": load_parts_json(assistant_message.parts_json),
            "created_at": assistant_message.created_at.isoformat(),
        },
    }


def invoke_triage_model(
    session: Session,
    ticket: Ticket,
    latest_user_message: str,
    *,
    run_id: str = "",
) -> str:
    stub = stub_response(TRIAGE_CLI_PROFILE)
    if stub is not None:
        return stub

    workspace = workspace_for_ticket(session, ticket)
    if not workspace:
        raise ValueError("Ticket workspace not found")

    history = list_triage_messages(session, ticket.id)
    prompt = build_triage_prompt(
        ticket,
        history,
        latest_user_message,
        session=session,
        agent=get_agent(TRIAGE_AGENT_ID) or {},
    )
    effective = apply_triage_runtime_overrides(workspace, ticket)
    selected = resolve_chat_adapter(
        surface_default=CHAT_SURFACE_DEFAULT,
        override_json=ticket.triage_runtime_json,
    )
    # The run is the turn here — `triage_run_status` publishes this same id as
    # `active_run_id`, which is what the panel watches.
    thinking = ChatTurnThinkingSink(run_id) if run_id else None
    try:
        return run_cli_agent_turn(
            TRIAGE_CLI_PROFILE,
            workspace=effective,
            prompt=prompt,
            run_id=run_id,
            workspace_slug=effective.slug or workspace.slug or "",
            read_only=True,
            thinking_sink=thinking,
            adapter=selected,
        )
    finally:
        if thinking:
            thinking.close()


def current_human_gate_stage(session: Session, ticket: Ticket):
    """The ticket's current stage def, if it is an agentless human verification gate."""
    from loregarden.services.studio_routing import is_agentless_stage
    from loregarden.services.workflow_service import resolve_ticket_stages

    if not ticket.workflow_stage_key or ticket.workflow_stage_key == "done":
        return None
    _, stages = resolve_ticket_stages(session, ticket)
    stage = next((s for s in stages if s.key == ticket.workflow_stage_key), None)
    if not stage or not is_agentless_stage(stage):
        return None
    return stage


def _gate_focus_guidance(stage) -> str:
    label = f"{stage.key} {stage.name}".lower()
    if "playtest" in label or "gameplay" in label:
        return (
            "This is a gameplay playtest. Focus on how the change plays, not just whether "
            "automated tests pass: launch the relevant scene or build, exercise the change "
            "hands-on, and judge feel, balance, and regressions in adjacent systems against "
            "the acceptance criteria."
        )
    if "ux" in label or "usability" in label or "user" in label:
        return (
            "This is a human UX verification. Focus on the user experience: drive the "
            "affected flows end-to-end and check layout, copy, affordances, and error "
            "states against the acceptance criteria."
        )
    return (
        "This is a human verification step. Walk the acceptance criteria hands-on and "
        "confirm the change behaves correctly in practice, not just in automated tests."
    )


def _review_shots_section(ticket: Ticket, kit: TicketReviewKit | None) -> list[str]:
    """The screenshots captured for this gate, and the one way the operator sees them.

    On blob-sprite-studio-189 the chat agent Read the images into its own
    context, told the operator they were "in chat above", and they were not:
    a file the agent reads reaches nobody else. The card is what renders.
    """
    if kit is None or not kit.screenshots:
        return []
    lines = [
        "",
        "Screenshots already captured for this gate (the operator sees an image only "
        "when you emit a `review_shots` card; reading the file yourself shows it to "
        "nobody else):",
    ]
    lines.extend(
        f"- capture_id `{shot.capture_id}`: {shot.caption or 'no caption'}"
        for shot in kit.screenshots
    )
    lines.append(
        f'Show them with `{{"primitive":"review_shots","ticket_id":"{ticket.id}",'
        '"shots":[{"capture_id":"…","caption":"…"}]}`.'
    )
    return lines


def build_gate_triage_sections(session: Session, ticket: Ticket) -> list[str]:
    stage = current_human_gate_stage(session, ticket)
    if stage is None:
        return []
    sections = [
        "",
        f"## Human verification gate: {stage.name}",
        f"The ticket is parked at the '{stage.name}' stage — a human sign-off gate, "
        "not an agent stage. Your job in this conversation is to help the operator run "
        "that verification: reproduce what they see, diagnose issues, and fix what you can.",
        _gate_focus_guidance(stage),
    ]
    kit = review_kits_for(session, [ticket.id]).get(ticket.id)
    checklist = gate_checklist_for_ticket(session, ticket, list(stage.checklist or []), kit)
    if checklist:
        sections.append("Verification checklist for this gate:")
        sections.extend(f"- {item}" for item in checklist)
    sections.extend(_review_shots_section(ticket, kit))
    sections.append(
        "Fixes made during this verification are prototypes. When the operator is "
        "satisfied, they resolve the gate from the approvals panel — approving it "
        "forward, or approving it with a route back to an earlier workflow stage so "
        "prototype changes get rebuilt properly with production code and tests."
    )
    return sections


def _append_triage_ticket_card(
    sections: list[str],
    ticket: Ticket,
    ac: list[str],
    runs: list[AgentRun],
) -> None:
    description = (ticket.description or "—")[:MAX_TRIAGE_DESCRIPTION_CHARS]
    if ticket.description and len(ticket.description) > MAX_TRIAGE_DESCRIPTION_CHARS:
        description += "…"
    sections.extend(
        [
            f"Ticket: {ticket.external_id} — {ticket.title}",
            f"State: {ticket.state.value}",
            f"Workflow stage: {ticket.workflow_stage_key} ({ticket.workflow_stage_status.value})",
            f"Blocking issues: {ticket.blocking_issues or 'None'}",
            "",
            "## Description",
            description,
            "",
            "## Acceptance criteria",
            *([f"- {item}" for item in ac] if ac else ["- None"]),
        ]
    )
    if ticket.blocking_issues:
        sections.extend(["", "## Blocking issues", ticket.blocking_issues])
    if runs:
        sections.extend(["", "## Recent runs"])
        for run in reversed(runs):
            sections.append(
                f"- {run.run_code} · {run.stage_key} · {run.agent_id} · {run.status.value}"
                f"{_checkout_note(run)}"
            )
            if run.stderr:
                sections.append(f"  stderr: {run.stderr[:400]}")


def build_triage_prompt(
    ticket: Ticket,
    history: list[TriageMessage],
    latest_user_message: str,
    *,
    session: Session,
    agent: dict | None = None,
    interactive: bool = False,
    advisory_reason: str = "",
    extra_sections: list[str] | None = None,
) -> str:
    """Assemble one ticket-triage turn's system prompt.

    Shares its identity, posture and UI-primitives blocks with Home chat — same
    agent, same rules, one copy. What stays local is this rail's own data: the
    ticket, its criteria, its gate and its runs.
    """
    workspace = workspace_for_ticket(session, ticket)
    ac = json.loads(ticket.acceptance_criteria_json or "[]")

    runs = session.exec(
        select(AgentRun)
        # Triage turns are a side channel, not workflow runs — see run_service.fail_interrupted_runs for why (602).
        .where(AgentRun.ticket_id == ticket.id, AgentRun.agent_id != TRIAGE_AGENT_ID)
        .order_by(AgentRun.created_at.desc())
        .limit(5)
    ).all()

    sections = ["# Loregarden ticket triage"]
    sections.extend(chat_role_blocks(agent or {}, surface=ChatSurface.TICKET_TRIAGE))
    sections.append("")
    sections.extend(
        chat_posture_blocks(
            surface=ChatSurface.TICKET_TRIAGE,
            interactive=interactive,
            # This rail's interactive turns run behind the permission bridge.
            approval_bridge=interactive,
            advisory_reason=advisory_reason,
        )
    )
    sections.extend(raw_block(build_studio_prompt_sections(agent or {})))
    sections.extend(build_gate_triage_sections(session, ticket))
    sections.append("")
    if workspace:
        sections.extend(
            [
                build_mcp_triage_context(
                    ticket=ticket, workspace=workspace, interactive=interactive
                ),
                "",
            ]
        )
    _append_triage_ticket_card(sections, ticket, ac, list(runs))
    sections.extend(
        ticket_drive_blocks(
            ticket.external_id,
            ticket.title,
            done_check_lines(ticket_done_check(session, ticket)),
        )
    )
    sections.extend(build_decision_section(session, ticket))

    if history:
        sections.extend(["", "## Triage conversation so far"])
        for msg in history[-MAX_TRIAGE_HISTORY_MESSAGES:]:
            speaker = "Operator" if msg.role == "user" else TRIAGE_AGENT_NAME
            content = msg.content
            if len(content) > MAX_TRIAGE_MESSAGE_CHARS:
                content = content[:MAX_TRIAGE_MESSAGE_CHARS] + "…"
            sections.append(f"{speaker}: {content}")

    sections.extend(["", "## Latest operator message", latest_user_message])
    if extra_sections:
        sections.extend(["", *extra_sections])
    sections.extend(chat_ui_primitives_blocks())
    return "\n".join(sections)
