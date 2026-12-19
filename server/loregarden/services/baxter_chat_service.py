"""Home-scoped Baxter chat — persisted conversations on the workspace runtime.

Threads live in ``baxter_chat_sessions`` / ``baxter_chat_messages`` so a reload,
a navigation, or a server restart does not lose the conversation, and so the
archive has real threads to list. History is read from the database rather than
replayed by the client: a client-supplied history is unverifiable and drifts
from what the thread actually contains.

A turn runs through ``agent_turn_runner``: intent comes from adapter
capabilities (permission bridge vs writable oneshot), not adapter-name
checks. Unlike triage there is no work item, so runs and approvals are
workspace-scoped (see ``ApprovalScope.for_workspace``). Execute-capable
adapters act on every turn — file writes and ordinary git included.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from loregarden.agents.chat_role_prompt import (
    AGENT_PLAN_EXECUTE_PREFIX,
    chat_posture_blocks,
    chat_role_blocks,
    chat_ui_primitives_blocks,
)
from loregarden.agents.executors.permission_bridge import HOME_CHAT_STAGE_KEY
from loregarden.agents.initiative_drive_prompt import initiative_drive_blocks
from loregarden.agents.prompt_blocks import raw_block
from loregarden.agents.registry import get_agent
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalStatus,
    BaxterChatMessage,
    BaxterChatScope,
    BaxterChatSession,
    ChatSurface,
    ChatThreadMode,
    CliAdapter,
    OrchestrationRun,
    RunStatus,
    Ticket,
    TicketState,
    Workspace,
    WorkspaceRuntimeSettings,
    WorkspaceRuntimeUpdate,
)
from loregarden.models.domain.chat_primitives import TodoListPart
from loregarden.models.domain.enums import utcnow
from loregarden.services.agent_turn_runner import (
    AgentTurnRequest,
    AgentTurnResult,
    adapter_capabilities,
    resolve_chat_intent,
    run_agent_turn,
)
from loregarden.services.approval_views import approval_views
from loregarden.services.baxter_chat_branch import (
    UnpublishedThreadCommits,
    chat_branch_view,
    unpublished_thread_commits,
)
from loregarden.services.baxter_chat_focus import (
    ChatFocusError,
    copy_focus,
    delete_focus,
    focus_view,
    load_focus,
    scope_initiative_ids,
    scope_workspace_ids,
    set_focus,
    spans_workspaces,
)
from loregarden.services.baxter_chat_history import (
    chat_message_view,
    chat_messages_before,
    latest_chat_messages,
)
from loregarden.services.baxter_chat_research import (
    is_research,
    research_mode,
    research_turn,
)
from loregarden.services.baxter_chat_scope import (
    ChatOwner,
    GlobalChatContext,
    global_chat_agent,
    load_global_context,
    resolve_global_host,
)
from loregarden.services.chat_attachments import (
    ChatAttachment,
    copy_session_attachments,
    delete_session_attachments,
    has_image,
    image_adapter_refusal,
    render_attachments_for_prompt,
    session_attachments_dir,
)
from loregarden.services.chat_captures import (
    copy_chat_captures,
    delete_chat_captures,
    rehome_capture_cards,
)
from loregarden.services.chat_feature_loop import (
    delete_feature_loop,
    feature_loop_view,
    feature_prompt_lines,
    with_feature_loop_tools,
)
from loregarden.services.chat_mode import resolve_chat_mode
from loregarden.services.chat_primitives import (
    parse_primitive_parts,
    reply_preview,
)
from loregarden.services.chat_queue import queued_for, queued_view
from loregarden.services.chat_wait import outstanding_for, wait_payload
from loregarden.services.cli_agent_runner import stub_response
from loregarden.services.cli_settings import (
    CHAT_SURFACE_DEFAULT,
    VALID_CLI_ADAPTERS,
    parse_runtime_settings,
    resolve_chat_adapter,
    validated_effort_pins,
)
from loregarden.services.codex_model_availability import require_available_codex_model
from loregarden.services.initiative_drive_wakes import wake_views_by_message
from loregarden.services.runs.run_concurrency import find_active_chat_thread_run
from loregarden.services.studio_agent_prompt import build_studio_prompt_sections
from loregarden.services.studio_routing import ticket_stage_agent
from loregarden.services.tickets.ticket_plans import delete_chat_plans
from loregarden.services.triage_service import (
    TRIAGE_AGENT_ID,
    TRIAGE_CLI_PROFILE,
)
from loregarden.services.worktree_lifecycle import RemovalFailure, release_chat_worktree
from loregarden.services.worktree_service import CleanupRefusal
from loregarden.skills.registry import get_skill, skill_prompt_block
from sqlmodel import Session, col, or_, select

logger = logging.getLogger(__name__)

BAXTER_CHAT_CLI_PROFILE = replace(
    TRIAGE_CLI_PROFILE,
    stub_env="LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE",
    timeout_env="LOREGARDEN_BAXTER_CHAT_TIMEOUT",
    tmp_prefix="loregarden-baxter-chat-",
)

MAX_HISTORY = 12
MAX_MESSAGE_CHARS = 2000
MAX_SNAPSHOT_ROWS = 8
MAX_TITLE_CHARS = 60
UNTITLED_SESSION_TITLE = "New chat"

DEFAULT_BAXTER_CHAT_USER_PROMPT = (
    "You are Baxter, the Home assistant for Loregarden. Answer from the live "
    "workspace snapshot and conversation. Be concise and actionable. Prefer "
    "concrete next steps over generic advice."
)

# AGENT_PLAN_EXECUTE_PREFIX now lives in agents.chat_role_prompt, beside the UI
# primitives block that interpolates it, and is imported above.
MAX_AGENT_PLAN_ATTEMPTS = 4
_AGENT_PLAN_ID_PATTERN = re.compile(r'plan_id\s+["\']([^"\']+)["\']')


def is_agent_plan_execute_message(content: str) -> bool:
    """True when the operator pressed Run on an agent ``todo_list`` plan."""
    return content.lstrip().startswith(AGENT_PLAN_EXECUTE_PREFIX)


def _agent_plan_id(content: str) -> str:
    match = _AGENT_PLAN_ID_PATTERN.search(content)
    return match.group(1) if match else ""


def _agent_plan_reply_complete(reply: str, plan_id: str) -> bool | None:
    """Return completion, continuation, or operator-input state for a plan reply.

    ``None`` means the agent emitted a QA card and therefore needs the operator
    before it can continue. A missing plan card is incomplete: without the
    structured checklist the server cannot safely infer completion from prose.
    """
    matching_plan: TodoListPart | None = None
    for part in parse_primitive_parts(reply):
        if part.primitive == "qa":
            return None
        if part.primitive == "todo_list" and part.owner == "agent":
            if not plan_id or part.plan_id == plan_id:
                matching_plan = part
    if matching_plan is None or not matching_plan.items:
        return False
    return all(item.checked for item in matching_plan.items)


def _agent_plan_continuation_prompt(prompt: str, reply: str, plan_id: str) -> str:
    plan_label = f'plan_id "{plan_id}"' if plan_id else "the active agent plan"
    return "\n".join(
        [
            prompt,
            "",
            "## Execution continuation",
            f"The previous attempt returned before {plan_label} was verifiably complete.",
            "Continue working now. Do not merely describe the remaining work. End only by",
            "emitting the matching todo_list with every item checked, or a qa card that",
            "records the concrete blocker, required approval, or operator input.",
            "",
            "Previous attempt reply:",
            _clip(reply),
        ]
    )


def _clip(text: str, limit: int = MAX_MESSAGE_CHARS) -> str:
    value = (text or "").strip()
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def _pending_approvals(session: Session, workspace_ids: Collection[str] | None) -> list[Approval]:
    """The newest pending approvals in the given workspaces, or in all of them when ``None``."""
    query = select(Approval).where(Approval.status == ApprovalStatus.PENDING)
    if workspace_ids is not None:
        query = query.where(col(Approval.workspace_id).in_(list(workspace_ids)))
    return list(
        session.exec(query.order_by(col(Approval.created_at).desc()).limit(MAX_SNAPSHOT_ROWS)).all()
    )


def _active_tickets(session: Session, workspace_ids: Collection[str] | None) -> list[Ticket]:
    """In-progress and blocked tickets in the given workspaces, or in all of them when ``None``."""
    query = select(Ticket).where(
        col(Ticket.state).in_([TicketState.IN_PROGRESS, TicketState.BLOCKED])
    )
    if workspace_ids is not None:
        query = query.where(col(Ticket.workspace_id).in_(list(workspace_ids)))
    return list(
        session.exec(
            query.order_by(Ticket.priority.asc(), Ticket.updated_at.desc()).limit(MAX_SNAPSHOT_ROWS)
        ).all()
    )


# Any id-shaped token: a ticket UUID, an ``external_id`` slug, a ``run_``/``orch_``
# code. One rule for all three — a token is worth a lookup if it is long enough to
# be an identifier and carries a separator, which ordinary prose does not. Matching
# is exact against indexed columns, so a token that is not an id simply finds
# nothing; the pattern only has to be cheap, not precise.
_REFERENCE_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{5,}")
MAX_REFERENCE_TOKENS = 24
MAX_RESOLVED_REFERENCES = 5


@dataclass(frozen=True)
class ResolvedReferences:
    """Records the operator named by id, looked up before the turn runs.

    Not a substitute for MCP — an advisory turn *does* still carry the Loregarden
    tools, verified against a real ``codex exec --sandbox read-only`` run. This is
    a guarantee rather than a capability: the agent runs ``--cd`` the workspace
    checkout, which is a different repository from the control plane, so a model
    that decides to go looking instead of calling MCP finds nothing and invents a
    path. Putting the answer in the prompt removes that decision.
    """

    tickets: list[Ticket]
    agent_runs: list[AgentRun]
    orchestration_runs: list[OrchestrationRun]
    workspace_slugs: dict[str, str]
    #: ticket id -> the agent its current stage would dispatch, derived when
    #: the references were resolved. Precomputed here for the same reason as
    #: `workspace_slugs`: the prompt builders have no session, and the
    #: alternative was reading `ticket.next_agent`, a pin that is empty for
    #: most of a ticket's life — so the status line said "next agent: —" for
    #: tickets that had one.
    stage_agents: dict[str, str]

    def __bool__(self) -> bool:
        return bool(self.tickets or self.agent_runs or self.orchestration_runs)


def _reference_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for match in _REFERENCE_TOKEN_PATTERN.finditer(text or ""):
        token = match.group(0).strip("._-")
        if len(token) < 6 or not ("-" in token or "_" in token):
            continue
        if token not in tokens:
            tokens.append(token)
        if len(tokens) >= MAX_REFERENCE_TOKENS:
            break
    return tokens


def resolve_references(session: Session, text: str) -> ResolvedReferences:
    """Look up every id-shaped token in the operator's message.

    Deliberately not workspace-scoped: an operator who pastes an id expects it
    resolved, and a Home chat that answers "not in my snapshot" to a real id is
    the failure this exists to prevent. Rows from another workspace are labelled
    with their slug rather than hidden.
    """
    tokens = _reference_tokens(text)
    if not tokens:
        return ResolvedReferences([], [], [], {}, {})

    tickets = list(
        session.exec(
            select(Ticket)
            .where(or_(col(Ticket.id).in_(tokens), col(Ticket.external_id).in_(tokens)))
            .limit(MAX_RESOLVED_REFERENCES)
        ).all()
    )
    agent_runs = list(
        session.exec(
            select(AgentRun)
            .where(or_(col(AgentRun.id).in_(tokens), col(AgentRun.run_code).in_(tokens)))
            .order_by(col(AgentRun.created_at).desc())
            .limit(MAX_RESOLVED_REFERENCES)
        ).all()
    )
    orchestration_runs = list(
        session.exec(
            select(OrchestrationRun)
            .where(
                or_(
                    col(OrchestrationRun.id).in_(tokens),
                    col(OrchestrationRun.run_code).in_(tokens),
                )
            )
            .order_by(col(OrchestrationRun.created_at).desc())
            .limit(MAX_RESOLVED_REFERENCES)
        ).all()
    )

    workspace_ids = {ticket.workspace_id for ticket in tickets}
    slugs = {
        workspace.id: workspace.slug
        for workspace in session.exec(
            select(Workspace).where(col(Workspace.id).in_(workspace_ids))
        ).all()
    }
    stage_agents = {ticket.id: ticket_stage_agent(session, ticket) for ticket in tickets}
    return ResolvedReferences(tickets, agent_runs, orchestration_runs, slugs, stage_agents)


def derive_session_title(text: str) -> str:
    """A thread's name, taken from its opening message.

    The archive needs something to show the moment a thread exists, and asking
    the operator to name a conversation before having it is friction no chat
    product survives. A rename overrides this permanently.
    """
    first_line = (text or "").strip().splitlines()[0].strip() if (text or "").strip() else ""
    if not first_line:
        return UNTITLED_SESSION_TITLE
    if len(first_line) <= MAX_TITLE_CHARS:
        return first_line
    return first_line[: MAX_TITLE_CHARS - 1].rstrip() + "…"


def list_chat_sessions(
    session: Session, owner: ChatOwner, *, limit: int = 50
) -> list[BaxterChatSession]:
    return list(
        session.exec(
            select(BaxterChatSession)
            .where(*owner.listing_filter())
            .order_by(col(BaxterChatSession.updated_at).desc())
            .limit(limit)
        ).all()
    )


def create_chat_session(
    session: Session,
    owner: ChatOwner,
    *,
    title: str = "",
    workspace_slugs: Sequence[str] = (),
) -> BaxterChatSession:
    """Open a thread in ``owner``'s archive.

    A global thread borrows its host workspace here, once, so every later turn
    runs in the same checkout and the thread's worktree stays in one repository.

    ``workspace_slugs`` ticks the thread's focus in the same transaction, with
    ``set_focus``'s rules: an unknown or archived name raises ``ChatFocusError``
    and no thread is created.
    """
    if owner.scope == BaxterChatScope.WORKSPACE:
        workspace_id = owner.workspace_id
    else:
        workspace_id = resolve_global_host(session, owner.initiative_id).id
    row = BaxterChatSession(
        workspace_id=workspace_id,
        scope=owner.scope,
        initiative_id=owner.initiative_id,
        title=(title or "").strip() or UNTITLED_SESSION_TITLE,
    )
    session.add(row)
    if workspace_slugs:
        session.flush()
        try:
            set_focus(session, row, workspace_slugs=workspace_slugs, initiative_ids=())
        except ChatFocusError:
            session.rollback()
            raise
    else:
        session.commit()
    session.refresh(row)
    return row


def fork_chat_session(
    session: Session,
    source: BaxterChatSession,
    *,
    through_message_id: str = "",
) -> BaxterChatSession:
    """Branch a conversation: new session, same settled history, source untouched.

    Pending assistant rows are left behind on purpose — a fork is a place to
    continue from what has already been said, not from a turn still in flight.
    Runtime pins copy with the thread so the branch keeps the same model.

    ``through_message_id`` cuts the copy off after that message, which is what
    the per-message Fork action in the thread wants: branch from *here*, not
    from the end. An id that is not in this conversation is an error rather
    than a silent full copy — a fork that quietly carried the turns the
    operator meant to drop is the failure this argument exists to prevent.
    """
    source_title = (source.title or "").strip() or UNTITLED_SESSION_TITLE
    fork_title = _clip(f"Fork of {source_title}", MAX_TITLE_CHARS)
    row = BaxterChatSession(
        workspace_id=source.workspace_id,
        scope=source.scope,
        initiative_id=source.initiative_id,
        title=fork_title,
        runtime_json=source.runtime_json or "{}",
    )

    history = list_chat_messages(session, source.id)
    cut = (through_message_id or "").strip()
    if cut:
        index = next((i for i, m in enumerate(history) if m.id == cut), None)
        if index is None:
            raise ValueError(f"Message {cut} is not in this conversation")
        history = history[: index + 1]

    session.add(row)
    session.flush()

    for message in history:
        session.add(
            BaxterChatMessage(
                session_id=row.id,
                role=message.role,
                content=message.content,
                status=message.status,
                parts_json=rehome_capture_cards(message.parts_json, source.id, row.id),
                skill_name=message.skill_name,
                attachments_json=message.attachments_json,
                created_at=message.created_at,
            )
        )

    copy_focus(session, source.id, row.id)
    copy_session_attachments(source.id, row.id)
    copy_chat_captures(source.id, row.id)
    session.commit()
    session.refresh(row)
    return row


def get_chat_session(
    session: Session, owner: ChatOwner, session_id: str
) -> BaxterChatSession | None:
    """Scoped on purpose: an id from another workspace, or a global thread read
    through a workspace's routes, is a 404, not a read."""
    row = session.get(BaxterChatSession, session_id)
    if not row or not owner.owns(row):
        return None
    return row


class ChatSessionHasUnpublishedWork(ValueError):
    """Deleting this thread would strand the work sitting in its worktree."""


class ChatSessionHasUnpublishedCommits(ValueError):
    """The thread's branch holds commits nothing else does; the operator decides."""

    def __init__(self, unpublished: UnpublishedThreadCommits) -> None:
        self.unpublished = unpublished
        noun = "commit" if unpublished.commits == 1 else "commits"
        super().__init__(
            f"{unpublished.branch} has {unpublished.commits} {noun} that neither the base "
            "nor any remote holds. Deleting the chat keeps the branch, but nothing will "
            "point at it again."
        )


def delete_chat_session(
    session: Session, chat_session: BaxterChatSession, *, confirm_unpublished: bool = False
) -> None:
    """Delete a thread, once its worktree has been released.

    A thread that has acted owns a checkout and a branch, and `worktrees`
    references it, so this cannot simply drop the row. `release_chat_worktree`
    keeps a tree holding uncommitted changes rather than deleting work nobody
    has seen — and when it does, this refuses too, naming where the work is.
    Silently detaching the row instead would leave a checkout on disk that
    nothing owns and no sweeper reaps.

    Three holds, three messages, chosen from the hold's own members — never
    from the operator prose a `Retirement` also carries, so a wording tweak
    cannot silently change which sentence an operator meets. A removal that was
    *attempted* and failed must not borrow the wording written for work the
    server chose to keep: there may be no uncommitted work at all behind a
    permission error or a busy file, and "commit or discard it" cannot clear
    either. A checkout outside the worktrees folder must not borrow the
    retryable wording either: clearing the path is not the remedy, and no retry
    on this row can work, so the message says so instead of pointing at a
    control. A checkout the gate PARKED is the loud one: the directory is
    neither where its row says it is nor deleted, and the parked path is the
    only thing that knows where it went. All four keep the row, which is the
    only thing that owns the directory.
    """
    # Asked before the release, which is the step that forgets the branch.
    # `confirm_unpublished` is the operator's answer to this exact question.
    if not confirm_unpublished:
        unpublished = unpublished_thread_commits(session, chat_session)
        if unpublished is not None:
            raise ChatSessionHasUnpublishedCommits(unpublished)
    held = release_chat_worktree(session, chat_session)
    if held is not None and held.cause is CleanupRefusal.OUTSIDE_BASE:
        # The path is LAST: the toast clamps at four lines with no ellipsis and
        # an out-of-base path has no bounded length, so the clause saying a
        # retry cannot work must survive the cut. Measured, not counted
        # (lg-external-harness-1165 AC9) — tightening is allowed, lengthening
        # or moving the path forward re-runs that measurement.
        raise ChatSessionHasUnpublishedWork(
            "Chat kept. Its checkout is outside the worktrees folder, so no retry "
            f"can remove it: {held.worktree.worktree_path}"
        )
    if held is not None and held.outcome.refusal is RemovalFailure.CLEANUP_FAILED:
        # One sentence for a failed removal whether or not the gate managed to
        # park a copy, and the path it names is the one the ROW points at. A
        # second path in this string is room the four-line clamp does not have
        # (measured by lg-external-harness-954 and re-measured by -1208, which
        # this ticket's AC17 defers to), and the one the operator needs here is
        # the one they can act on. The parked name is not lost: it is on
        # `Retirement.parked_path`, in the `parked_at` column, and in the
        # sweep's and the branch-triage endpoints' own reports.
        raise ChatSessionHasUnpublishedWork(
            "Could not remove this chat's checkout. Chat kept. Clear the path, then "
            f"delete again. It is at: {held.worktree.worktree_path}"
        )
    if held is not None:
        # The path is LAST: the toast clamps at four lines with no ellipsis and
        # the path has no bounded length, so the instruction saying what to do
        # must survive the cut. Measured, not counted
        # (lg-external-harness-1167 AC8/AC9) — tightening is allowed, while
        # lengthening the literal prefix or moving the path forward re-runs
        # that measurement. The branch is gone: it is recoverable from the
        # path, and the path is not recoverable from the branch.
        raise ChatSessionHasUnpublishedWork(
            f"Commit or discard this chat's unpublished work, then delete the chat. It is at: {held.worktree.worktree_path}"
        )

    for message in session.exec(
        select(BaxterChatMessage).where(BaxterChatMessage.session_id == chat_session.id)
    ).all():
        session.delete(message)
    delete_focus(session, chat_session.id)
    delete_feature_loop(session, chat_session.id)
    delete_chat_plans(session, chat_session.id)
    session.flush()
    session.delete(chat_session)
    session.commit()
    delete_session_attachments(chat_session.id)
    delete_chat_captures(chat_session.id)


def touch_chat_session(session: Session, chat_session: BaxterChatSession) -> None:
    """Bump the archive's ordering key. Called by turns, never by a rename."""
    chat_session.updated_at = utcnow()
    session.add(chat_session)
    session.commit()


def list_chat_messages(
    session: Session, session_id: str, *, limit: int = 500
) -> list[BaxterChatMessage]:
    """Settled messages only — a pending assistant row has no content yet and is
    surfaced through ``baxter_chat_run_status`` instead."""
    return list(
        session.exec(
            select(BaxterChatMessage)
            .where(
                BaxterChatMessage.session_id == session_id,
                BaxterChatMessage.status != "pending",
            )
            .order_by(col(BaxterChatMessage.created_at).asc())
            .limit(limit)
        ).all()
    )


def latest_pending_turn(session: Session, session_id: str) -> BaxterChatMessage | None:
    return session.exec(
        select(BaxterChatMessage)
        .where(
            BaxterChatMessage.session_id == session_id,
            BaxterChatMessage.status == "pending",
        )
        .order_by(col(BaxterChatMessage.created_at).desc())
        .limit(1)
    ).first()


def list_home_chat_pending_approvals(
    session: Session, chat_session: BaxterChatSession
) -> list[dict]:
    """Pending permission/question cards for this Home thread's in-flight turn.

    Approvals raised by Home chat are workspace-scoped (``stage_key=home-chat``).
    They belong on the thread that currently holds the pending assistant row —
    idle threads must not inherit another conversation's asks.
    """
    if not latest_pending_turn(session, chat_session.id):
        return []
    active = find_active_chat_thread_run(session, chat_session.id)
    if active is None:
        # Threads run in parallel, so an unfiltered list would hand this one
        # another thread's asks; with no run of its own it has none yet.
        return []
    query = (
        select(Approval)
        .where(
            Approval.workspace_id == chat_session.workspace_id,
            Approval.status == ApprovalStatus.PENDING,
            Approval.stage_key == HOME_CHAT_STAGE_KEY,
        )
        .order_by(col(Approval.created_at).asc())
    )
    query = query.where(Approval.run_id == active.id)
    rows = list(session.exec(query).all())
    return approval_views(session, rows)


def baxter_chat_run_status(
    session: Session, chat_session: BaxterChatSession
) -> tuple[str, str | None]:
    """Return (run_status, active_turn_id) for the thread's latest turn."""
    pending = latest_pending_turn(session, chat_session.id)
    if pending:
        active = find_active_chat_thread_run(session, chat_session.id)
        if active is not None and active.status == RunStatus.AWAITING_PERMISSION:
            return "awaiting_input", pending.id
        return "running", pending.id
    if outstanding_for(session, ChatSurface.HOME, chat_session.id) is not None:
        return "waiting", None
    return "idle", None


def chat_session_summary(session: Session, chat_session: BaxterChatSession) -> dict:
    """One archive row: enough to recognise a thread without loading it."""
    messages = list_chat_messages(session, chat_session.id)
    last = messages[-1] if messages else None
    return {
        "id": chat_session.id,
        "title": chat_session.title or UNTITLED_SESSION_TITLE,
        "message_count": len(messages),
        "preview": _clip(reply_preview(last.content), 160) if last else "",
        "created_at": chat_session.created_at.isoformat(),
        "updated_at": chat_session.updated_at.isoformat(),
    }


def chat_session_snapshot(session: Session, chat_session: BaxterChatSession) -> dict:
    """The thread as the client polls it: its newest page of messages, not all of them."""
    page = latest_chat_messages(session, chat_session.id)
    messages = page.messages
    wakes = (
        wake_views_by_message(session, (m.id for m in messages if m.role == "assistant"))
        if chat_session.initiative_id
        else {}
    )
    run_status, active_turn_id = baxter_chat_run_status(session, chat_session)
    wait = outstanding_for(session, ChatSurface.HOME, chat_session.id)
    workspace = session.get(Workspace, chat_session.workspace_id)
    caps = {
        "adapter": "claude",
        "permission_bridge": True,
        "inbox_approvals": True,
        "plan_execute": True,
        "stream_thinking": True,
        "steer": True,
    }
    if workspace:
        caps = adapter_capabilities(home_chat_adapter(workspace, chat_session)).as_dict()
    return {
        "id": chat_session.id,
        "workspace_id": chat_session.workspace_id,
        "scope": chat_session.scope.value,
        "initiative_id": chat_session.initiative_id,
        # Where a global thread runs; the same workspace's slug on a scoped one.
        "host_workspace_slug": workspace.slug if workspace else None,
        "title": chat_session.title or UNTITLED_SESSION_TITLE,
        "messages": [
            *(chat_message_view(message, wakes.get(message.id)) for message in messages),
            *(queued_view(row) for row in queued_for(session, ChatSurface.HOME, chat_session.id)),
        ],
        # Settled messages older than `messages`; `chat_message_page` serves them.
        "earlier_count": page.earlier_count,
        "pending_approvals": list_home_chat_pending_approvals(session, chat_session),
        "runtime": parse_runtime_settings(chat_session.runtime_json).model_dump(),
        "adapter_capabilities": caps,
        "mode": chat_session.mode.value,
        "chat_mode": _thread_chat_mode(chat_session, str(caps.get("adapter", "claude"))),
        "run_status": run_status,
        "active_turn_id": active_turn_id,
        "wait": wait_payload(wait) if wait is not None else None,
        "focus": focus_view(session, chat_session),
        "feature": feature_loop_view(session, chat_session),
        "chat_branch": chat_branch_view(session, chat_session),
        "created_at": chat_session.created_at.isoformat(),
        "updated_at": chat_session.updated_at.isoformat(),
    }


def chat_message_page(
    session: Session, chat_session: BaxterChatSession, before_id: str, *, limit: int
) -> dict:
    """The page of settled messages just older than ``before_id``, as the snapshot draws them."""
    page = chat_messages_before(session, chat_session.id, before_id, limit=limit)
    wakes = (
        wake_views_by_message(session, (m.id for m in page.messages if m.role == "assistant"))
        if chat_session.initiative_id
        else {}
    )
    return {
        "messages": [chat_message_view(m, wakes.get(m.id)) for m in page.messages],
        "earlier_count": page.earlier_count,
    }


def _thread_chat_mode(chat_session: BaxterChatSession, adapter: str) -> dict[str, object]:
    if is_research(chat_session):
        return research_mode(adapter).as_dict()
    return resolve_chat_mode(adapter).as_dict()


def set_chat_mode(
    session: Session, chat_session: BaxterChatSession, mode: ChatThreadMode
) -> BaxterChatSession:
    """Switch a thread between general and research; the next turn gets that mode's tools."""
    chat_session.mode = mode
    session.add(chat_session)
    session.commit()
    session.refresh(chat_session)
    return chat_session


def get_chat_runtime(chat_session: BaxterChatSession) -> WorkspaceRuntimeSettings:
    return parse_runtime_settings(chat_session.runtime_json)


def set_chat_runtime(
    session: Session, chat_session: BaxterChatSession, runtime: WorkspaceRuntimeUpdate
) -> WorkspaceRuntimeSettings:
    if runtime.cli_adapter not in VALID_CLI_ADAPTERS:
        raise ValueError(f"Invalid cli_adapter: {runtime.cli_adapter}")
    payload = {
        "cli_adapter": runtime.cli_adapter,
        "claude_model": runtime.claude_model.strip(),
        "cursor_model": runtime.cursor_model.strip(),
        "codex_model": require_available_codex_model(runtime.codex_model),
        "lmstudio_base_url": runtime.lmstudio_base_url.strip(),
        "lmstudio_model": runtime.lmstudio_model.strip(),
        **validated_effort_pins(runtime),
    }
    chat_session.runtime_json = json.dumps(payload)
    session.add(chat_session)
    session.commit()
    session.refresh(chat_session)
    return get_chat_runtime(chat_session)


def _stamp(moment: datetime | None) -> str:
    return moment.isoformat(sep=" ", timespec="seconds") if moment else "—"


def _ticket_reference_lines(
    ticket: Ticket, workspace_slugs: dict[str, str], stage_agents: dict[str, str]
) -> list[str]:
    lines = [
        f"- ticket {ticket.id} ({ticket.external_id or 'no external id'}) "
        f"in workspace {workspace_slugs.get(ticket.workspace_id, ticket.workspace_id)}",
        f"  title: {ticket.title}",
        f"  state: {ticket.state.value} | stage: {ticket.workflow_stage_key or '—'}"
        f"/{ticket.workflow_stage_status.value} | next agent: "
        f"{stage_agents.get(ticket.id) or '—'}",
        f"  locked: {'yes' if ticket.state_locked else 'no'} | updated: {_stamp(ticket.updated_at)}",
    ]
    if ticket.blocking_issues:
        lines.append(f"  blocking issues: {_clip(ticket.blocking_issues, 400)}")
    return lines


def _reference_section(references: ResolvedReferences | None) -> list[str]:
    if not references:
        return []
    lines = ["", "## Resolved references", "Looked up from the ids in the operator's message."]
    for ticket in references.tickets:
        lines.extend(
            _ticket_reference_lines(ticket, references.workspace_slugs, references.stage_agents)
        )
    for run in references.agent_runs:
        lines.append(
            f"- agent run {run.run_code} (id {run.id}) agent={run.agent_id} "
            f"stage={run.stage_key or '—'} status={run.status.value} "
            f"started={_stamp(run.started_at)} finished={_stamp(run.finished_at)} "
            f"ticket={run.ticket_id or '—'}"
        )
    for run in references.orchestration_runs:
        lines.append(
            f"- orchestration {run.run_code} (id {run.id}) driver={run.driver.value} "
            f"status={run.status.value} stage={run.current_stage_key or '—'} "
            f"started={_stamp(run.started_at)} finished={_stamp(run.finished_at)} "
            f"ticket={run.ticket_id}"
        )
        if run.error_message:
            lines.append(f"  error: {_clip(run.error_message, 400)}")
    return lines


def _scope_lines(workspace: Workspace, context: GlobalChatContext | None) -> list[str]:
    if context is None:
        return [f"Workspace: {workspace.slug}"]
    if context.workspace_ids is None:
        reach = "Scope: every workspace (global chat)."
    else:
        names = sorted(context.workspace_slugs.get(i, i) for i in context.workspace_ids)
        reach = (
            f"Scope: the workspaces {', '.join(names)}, chosen by the operator for this chat. "
            "Answer about these, not every workspace."
        )
    return [
        f"{reach} This turn runs in the "
        f"`{context.host_slug}` checkout, which is only where file tools read; it does "
        "not limit what you answer about.",
        "Tickets here come from different workspaces. Pass each ticket's own "
        "`workspace_slug` to Loregarden tools, and put ticket UUIDs (not external ids, "
        "which repeat across workspaces) in ticket refs.",
    ]


def _workspace_label(workspace_id: str | None, context: GlobalChatContext | None) -> str:
    if context is None:
        return ""
    if workspace_id is None:
        return " workspace=— (cross-workspace)"
    return f" workspace={context.workspace_slugs.get(workspace_id, workspace_id)}"


def _initiative_section(context: GlobalChatContext | None) -> list[str]:
    if context is None:
        return []
    lines: list[str] = []
    for focused in context.initiatives:
        initiative = focused.ticket
        lines.extend(
            [
                "",
                f"## Focused initiative: {initiative.title}",
                "The operator opened this chat to finish this initiative. Its milestones "
                "can live in any workspace.",
                f"id: `{initiative.id}`",
                f"external id: {initiative.external_id}",
                f"title: {initiative.title}",
                _clip(initiative.description) or "(no description)",
                "",
                "### Current plan (computed now; re-read with "
                "loregarden_get_initiative_plan after acting)",
                focused.plan,
                *initiative_drive_blocks(initiative.title, focused.ledger),
            ]
        )
    return lines


def build_baxter_chat_prompt(
    *,
    workspace: Workspace,
    history: list[BaxterChatMessage],
    latest_user_message: str,
    approvals: list[Approval],
    tickets: list[Ticket],
    agent: dict | None = None,
    references: ResolvedReferences | None = None,
    interactive: bool = False,
    approval_bridge: bool = False,
    skill_name: str = "",
    global_context: GlobalChatContext | None = None,
    extra_sections: Sequence[str] = (),
    chat_session_id: str = "",
    research: bool = False,
) -> str:
    """Assemble one Home chat turn's system prompt.

    ``agent`` is the resolved agent config; its ``role_body`` is what an operator
    edits in Studio, and rendering it here is what makes that editor mean
    something on this rail. The caller passes it rather than the builder looking
    it up, so the builder stays pure and testable.

    ``global_context`` makes this a global thread's prompt: the snapshot spans
    every workspace, rows are labelled with theirs, and a focused initiative's
    plan is included.

    ``research`` replaces the acting posture (fix things directly, git is in
    scope) with nothing: a research thread's own posture arrives in
    ``extra_sections`` (`baxter_chat_research.research_prompt_lines`).

    ``extra_sections`` are rendered after the snapshot, e.g. a feature loop's
    criteria (``chat_feature_loop.feature_prompt_lines``).
    """
    sections = [
        "# Baxter — Home chat",
        "",
        *_scope_lines(workspace, global_context),
        "",
    ]
    # The operator picked this skill from the composer's `/` menu for this turn.
    # It leads the prompt: a skill is instructions for *how* to do the work, so
    # it has to be read before the request it applies to.
    sections.extend(skill_prompt_block(skill_name, get_skill(skill_name) or ""))
    sections.extend(chat_role_blocks(agent or {}, surface=ChatSurface.HOME))
    sections.append("")
    if not research:
        sections.extend(
            chat_posture_blocks(
                surface=ChatSurface.HOME,
                interactive=interactive,
                approval_bridge=approval_bridge,
            )
        )
    if interactive and chat_session_id and not research:
        sections.append(
            f"This thread's chat_session_id is {chat_session_id}. Pass it as "
            "chat_session_id when calling loregarden_register_chat_wait, "
            "loregarden_attach_chat_image or loregarden_propose_ticket_plan."
        )
    if not interactive:
        sections.append(
            "Every id in the operator's message has already been resolved for you under "
            "Resolved references."
        )
    sections.append("")
    sections.extend(raw_block(build_studio_prompt_sections(agent or {})))
    sections.append("## Live snapshot")
    if approvals:
        sections.append(f"Pending approvals ({len(approvals)}):")
        for approval in approvals:
            title = approval.title or approval.tool_name or "Approval"
            where = _workspace_label(approval.workspace_id, global_context)
            sections.append(f"- {title} [{approval.kind.value}] ticket={approval.ticket_id}{where}")
    else:
        sections.append("Pending approvals: none")

    if tickets:
        sections.append(f"Active tickets ({len(tickets)}):")
        for ticket in tickets:
            # Both ids, always. Rendering only ``external_id`` left an operator who
            # pasted a ticket UUID unmatchable against a row that was right there.
            label = f"{ticket.external_id} (id {ticket.id})" if ticket.external_id else ticket.id
            where = _workspace_label(ticket.workspace_id, global_context)
            sections.append(
                f"- [{ticket.state.value}] p{ticket.priority} {label}: {ticket.title}{where}"
            )
    else:
        sections.append("Active tickets: none")

    sections.extend(_initiative_section(global_context))
    sections.extend(extra_sections)

    sections.extend(_reference_section(references))

    trimmed = history[-MAX_HISTORY:]
    if trimmed:
        sections.extend(["", "## Conversation"])
        for message in trimmed:
            role = message.role if message.role in {"user", "assistant"} else "user"
            sections.append(f"{role}: {_clip(message.content)}")

    sections.extend(["", "## Latest operator message", _clip(latest_user_message)])
    sections.extend(chat_ui_primitives_blocks())
    return "\n".join(sections)


@dataclass(frozen=True)
class ChatTurnOutcome:
    """A finished turn, and what still has to happen to the work it did.

    The reply used to carry the publish note inline, which meant the turn could
    not settle until the commit and the push had finished. A push runs lefthook's
    pre-push suite — measured at 37 minutes for a change reaching a
    widely-imported backend module — and the assistant row stays `pending` that
    whole time, which disables the composer. So the run id travels out instead
    and publishing follows the reply; see `baxter_chat_run_service`.
    """

    reply: str
    #: The run whose worktree holds the work, or "" when the turn opened none.
    run_id: str
    #: Whether this turn could write at all. An advisory turn has nothing to
    #: publish, and must not be handed a publish job that would find an empty tree.
    acting: bool


class BaxterChatConflictError(ValueError):
    """Raised when a Home chat turn can't start because one is already running."""


def home_chat_adapter(workspace: Workspace, chat_session: BaxterChatSession) -> str:
    """The adapter this conversation's next turn would run on.

    ``workspace`` is the thread's host; chat does not inherit its pipeline
    ``cli_adapter`` (see ``resolve_chat_adapter``).
    """
    _ = workspace
    return resolve_chat_adapter(
        surface_default=CHAT_SURFACE_DEFAULT,
        override_json=chat_session.runtime_json,
    )


def _scope_turn(
    session: Session,
    workspace: Workspace,
    chat_session: BaxterChatSession | None,
    agent: dict,
) -> tuple[dict, GlobalChatContext | None]:
    """The agent and cross-workspace context for this thread's scope.

    A workspace thread with nothing ticked gets both back unchanged. A global
    one, or a workspace thread widened by its focus, gets the planner's tools
    added and the context its prompt needs.
    """
    if chat_session is None:
        return agent, None
    focus = load_focus(session, chat_session)
    if not spans_workspaces(chat_session, focus):
        return agent, None
    context = load_global_context(
        session,
        workspace,
        workspace_ids=scope_workspace_ids(chat_session, focus),
        initiative_ids=scope_initiative_ids(chat_session, focus),
    )
    return global_chat_agent(agent), context


def invoke_baxter_chat_model(
    session: Session,
    workspace: Workspace,
    *,
    content: str,
    chat_session: BaxterChatSession | None = None,
    history: list[BaxterChatMessage] | None = None,
    turn_id: str = "",
    skill_name: str = "",
    attachments: Sequence[ChatAttachment] = (),
    extra_sections: Sequence[str] = (),
    run_id: str = "",
) -> ChatTurnOutcome:
    """Run one Home chat turn against the workspace's current CLI/model runtime.

    ``turn_id`` is the pending assistant row this turn will settle onto. Passing
    it streams the agent's reasoning to that turn's thinking channel; omitting
    it runs the turn silently, which is all the one-shot adapters can do anyway.

    ``skill_name`` is the skill the operator picked from the composer's `/` menu
    for this turn; its body is rendered into the prompt the same way a stage
    run's skill is.

    ``chat_session`` is the thread this turn belongs to. Passing it is what gives
    an acting turn its own worktree and a branch to publish from; without it the
    turn falls back to writing in the shared workspace checkout, which is what
    every Home chat turn used to do.

    ``attachments`` are the files uploaded with this turn. Text is inlined into
    the prompt; images are named by path and their directory granted to claude.
    They stay out of ``message`` itself, which also decides the turn's intent
    and its ``@`` references — a pasted log must not read as "run the plan".
    """
    message = (content or "").strip()
    if not message and not attachments:
        raise ValueError("Message content is required")
    session_id = chat_session.id if chat_session else ""
    if attachments and not session_id:
        raise ValueError("Attachments belong to a conversation; none was given")

    stub = stub_response(BAXTER_CHAT_CLI_PROFILE)
    if stub is not None:
        return ChatTurnOutcome(reply=stub, run_id="", acting=False)

    agent = get_agent(TRIAGE_AGENT_ID) or {}
    selected = resolve_chat_adapter(
        surface_default=CHAT_SURFACE_DEFAULT,
        override_json=chat_session.runtime_json if chat_session else "",
    )
    caps = adapter_capabilities(selected)
    # Same as ticket triage: execute-capable adapters act. Cursor/Codex have no
    # inbox, but they run writable oneshot so the operator can get a code change
    # or a git action from a normal message, not only from pressing Run on a plan.
    intent = resolve_chat_intent(
        selected,
        wants_execute=is_agent_plan_execute_message(message),
    )
    interactive = intent == "execute"

    if has_image(list(attachments)) and selected != CliAdapter.CLAUDE:
        raise ValueError(image_adapter_refusal(selected))
    agent, global_context = _scope_turn(session, workspace, chat_session, agent)
    # A cross-workspace thread's snapshot spans its focus (None: every workspace);
    # its host is only where it runs.
    snapshot_workspace_ids = (
        global_context.workspace_ids if global_context is not None else {workspace.id}
    )
    agent = with_feature_loop_tools(session, chat_session, agent)
    agent, research_lines, research = research_turn(session, chat_session, agent, selected)
    prompt = build_baxter_chat_prompt(
        workspace=workspace,
        history=list(history or []),
        latest_user_message=message + render_attachments_for_prompt(session_id, list(attachments)),
        approvals=_pending_approvals(session, snapshot_workspace_ids),
        tickets=_active_tickets(session, snapshot_workspace_ids),
        global_context=global_context,
        extra_sections=[
            *feature_prompt_lines(session, chat_session),
            *extra_sections,
            *research_lines,
        ],
        chat_session_id=chat_session.id if chat_session else "",
        agent=agent,
        references=resolve_references(session, message),
        interactive=interactive,
        approval_bridge=caps.permission_bridge,
        skill_name=skill_name,
        research=research,
    )
    request = AgentTurnRequest(
        session=session,
        workspace=workspace,
        prompt=prompt,
        profile=BAXTER_CHAT_CLI_PROFILE,
        agent=agent,
        intent=intent,
        adapter=selected,
        user_prompt=DEFAULT_BAXTER_CHAT_USER_PROMPT,
        turn_id=turn_id,
        stage_key=HOME_CHAT_STAGE_KEY,
        agent_id=TRIAGE_AGENT_ID,
        run_id=run_id,
        manage_run=interactive,
        workspace_stage_key=HOME_CHAT_STAGE_KEY,
        claude_model_env="LOREGARDEN_BAXTER_CHAT_CLAUDE_MODEL",
        chat_session_id=chat_session.id if chat_session else "",
        surface=ChatSurface.HOME,
        conflict_error=BaxterChatConflictError,
        track_workflow_stage=False,
        extra_dirs=(session_attachments_dir(session_id),) if has_image(list(attachments)) else (),
    )

    def outcome(turn: AgentTurnResult) -> ChatTurnOutcome:
        # A research turn runs like an acting one but has nothing to publish.
        return ChatTurnOutcome(
            reply=turn.reply, run_id=turn.run_id, acting=interactive and not research
        )

    result = run_agent_turn(request)
    if research or not interactive or not is_agent_plan_execute_message(message):
        return outcome(result)

    plan_id = _agent_plan_id(message)
    for _attempt in range(1, MAX_AGENT_PLAN_ATTEMPTS):
        completion = _agent_plan_reply_complete(result.reply, plan_id)
        if completion is True or completion is None:
            return outcome(result)
        request = replace(
            request,
            prompt=_agent_plan_continuation_prompt(prompt, result.reply, plan_id),
        )
        result = run_agent_turn(request)

    if _agent_plan_reply_complete(result.reply, plan_id) is not False:
        return outcome(result)
    raise RuntimeError(
        f"Agent execution plan did not reach completion after {MAX_AGENT_PLAN_ATTEMPTS} attempts"
    )
