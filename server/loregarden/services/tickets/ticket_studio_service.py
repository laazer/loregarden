"""Ticket Studio — agent-assisted feature scoping into work item hierarchies."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone

from loregarden.mcp.shaped_errors import UnknownWorkspaceSlug
from loregarden.mcp.tool_ids import TICKET_STUDIO_MCP_TOOLS, mcp_tool_values
from loregarden.models.domain import (
    ReferenceRepo,
    Ticket,
    TicketStudioCommitResult,
    TicketStudioDraftItem,
    TicketStudioMessage,
    TicketStudioSession,
    TicketStudioSessionCreate,
    TicketStudioSessionStatus,
    TicketStudioSessionUpdate,
    TicketStudioSessionView,
    TicketStudioSurveyFinding,
    WorkItemType,
    Workspace,
    WorkspaceRuntimeSettings,
    WorkspaceRuntimeUpdate,
)
from loregarden.models.domain.ticket_studio_schemas import TicketStudioPlanDocument
from loregarden.services.chat_primitives import load_parts_json
from loregarden.services.chat_thinking import ChatTurnThinkingSink
from loregarden.services.cli_agent_runner import (
    CliAgentProfile,
    run_cli_agent_turn,
    stub_response,
)
from loregarden.services.cli_settings import (
    VALID_CLI_ADAPTERS,
    apply_runtime_overrides,
    parse_runtime_settings,
    resolve_effective_adapter,
)
from loregarden.services.codex_model_availability import require_available_codex_model
from loregarden.services.draft_hierarchy import (
    DraftHierarchyError,
    find_hierarchy_violations,
    repair_draft_hierarchy,
)
from loregarden.services.reference_repo_service import ReferenceRepoService, is_cloned
from loregarden.services.tickets.studio_plan_commit import PlanCommit, load_ledger
from loregarden.services.tickets.studio_plan_merge import merge_expansion
from loregarden.services.tickets.ticket_studio_prompt import (
    build_studio_prompt,
    selected_findings_block,
)
from loregarden.services.tickets.ticket_studio_state import (
    ANSWERS_MESSAGE_HEADER,
    MAX_STUDIO_BRIEF_CHARS,
    MAX_STUDIO_HISTORY_MESSAGES,
    MAX_STUDIO_MESSAGE_CHARS,
    SCOPE_JSON_SCHEMA,
    SCOPE_REPLY_CAP,
    SURVEY_JSON_SCHEMA,
    load_clarifying_answers,
    load_documents,
    load_draft,
    load_plan_workspaces,
    load_reference_repo_ids,
    load_survey,
)
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError
from sqlmodel import Session, col, select

#: Re-exported for the callers and tests that import them from here; they live in
#: `ticket_studio_state` and `ticket_studio_prompt` so the prompt builder and the
#: session readers can be shared without importing this module back.
__all__ = [
    "ANSWERS_MESSAGE_HEADER",
    "selected_findings_block",
    "MAX_STUDIO_BRIEF_CHARS",
    "MAX_STUDIO_HISTORY_MESSAGES",
    "MAX_STUDIO_MESSAGE_CHARS",
    "SCOPE_JSON_SCHEMA",
    "SCOPE_REPLY_CAP",
    "SURVEY_JSON_SCHEMA",
    "TicketStudioConflictError",
    "TicketStudioService",
    "VALID_SURVEY_VERDICTS",
    "apply_settled_turn",
    "build_studio_prompt",
    "extract_json_block",
    "has_open_questions",
    "invoke_ticket_studio_model",
    "parse_scope_documents",
    "parse_scope_payload",
    "parse_survey_payload",
]

logger = logging.getLogger(__name__)

TICKET_STUDIO_AGENT_ID = "ticket_scoper"

# Which scoper turn a pending row is, recorded on the row itself. The mode picks
# the prompt AND how the reply is applied to the session, so a worker that did
# not start the turn can still finish it exactly as the starter intended.
STUDIO_TURN_CHAT = "chat"
STUDIO_TURN_CLARIFY = "clarify"
# A clarify turn that generates the breakdown itself when nothing is unclear —
# how a brand-new session bootstraps without stranding the operator on an empty draft.
STUDIO_TURN_BOOTSTRAP_CLARIFY = "bootstrap_clarify"
STUDIO_TURN_SCOPE = "scope"

# The prompt (and reply cap) each turn mode runs with.
STUDIO_PROMPT_MODES = {
    STUDIO_TURN_CHAT: "chat",
    STUDIO_TURN_CLARIFY: "clarify",
    STUDIO_TURN_BOOTSTRAP_CLARIFY: "clarify",
    STUDIO_TURN_SCOPE: "scope",
}


TICKET_STUDIO_CLI_PROFILE = CliAgentProfile(
    agent_id=TICKET_STUDIO_AGENT_ID,
    assistant_label="Ticket studio assistant",
    cli_label="Ticket studio",
    stub_env="LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE",
    timeout_env="LOREGARDEN_TICKET_STUDIO_TIMEOUT",
    tmp_prefix="loregarden-ticket-studio-",
    reply_cap=12000,
)


VALID_SURVEY_VERDICTS = ("adopt", "adapt", "inspire", "skip")


def get_studio_runtime(session_row: TicketStudioSession) -> WorkspaceRuntimeSettings:
    return parse_runtime_settings(session_row.runtime_json)


def apply_studio_runtime_overrides(
    workspace: Workspace, session_row: TicketStudioSession
) -> Workspace:
    return apply_runtime_overrides(workspace, session_row.runtime_json)


def extract_json_block(text: str) -> dict | None:
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    raw = fenced.group(1) if fenced else None
    if not raw:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            raw = text[start : end + 1]
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _edge_refs(raw: object) -> list[str]:
    """An edge list out of a model reply, whatever the model actually sent.

    A string where a list belongs must not 500 the scope turn — this file
    already substitutes "task" for an unknown work_item_type rather than
    raising, and the same reply is the same single source of untrusted shape.
    A bare string is read as the one ref it plainly is; anything else is empty.

    Not a Pydantic model at the boundary, which is what the organization gate asks
    for and is waived below: a model would REJECT the string, and reading it as the
    one ref it plainly is — rather than dropping the operator's edge — is the whole
    behaviour. `work_item_type` above substitutes "task" for the same reason.
    """
    if isinstance(raw, str):  # py-org: allow-isinstance - see the docstring: untrusted reply
        return [raw.strip()] if raw.strip() else []
    if not isinstance(raw, list):  # py-org: allow-isinstance - same reply, same reason
        return []
    return [str(entry).strip() for entry in raw if str(entry).strip()]


def parse_scope_payload(text: str) -> tuple[str, list[str], list[TicketStudioDraftItem]]:
    payload = extract_json_block(text)
    if not payload:
        return "", [], []

    summary = str(payload.get("summary") or "").strip()
    questions_raw = payload.get("clarifying_questions") or []
    questions = [str(item).strip() for item in questions_raw if str(item).strip()]

    items: list[TicketStudioDraftItem] = []
    for raw in payload.get("tickets") or []:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        try:
            work_item_type = WorkItemType(str(raw.get("work_item_type") or "task"))
        except ValueError:
            # The draft the operator reviews will say "task" where the model said
            # something else, so the substitution has to be traceable.
            logger.warning(
                "Scoper proposed unknown work_item_type %r for %r; drafting it as a task",
                raw.get("work_item_type"),
                title,
            )
            work_item_type = WorkItemType.TASK
        ac_raw = raw.get("acceptance_criteria") or []
        acceptance = [str(line).strip() for line in ac_raw if str(line).strip()]
        priority = int(raw.get("priority") or 3)
        if priority < 1 or priority > 3:
            priority = 3
        parent_ref = raw.get("parent_ref")
        items.append(
            TicketStudioDraftItem(
                ref=str(raw.get("ref") or f"item-{len(items) + 1}"),
                work_item_type=work_item_type,
                parent_ref=str(parent_ref) if parent_ref else None,
                title=title,
                description=str(raw.get("description") or "").strip(),
                acceptance_criteria=acceptance,
                priority=priority,
                workspace_slug=str(raw.get("workspace_slug") or "").strip(),
                depends_on=_edge_refs(raw.get("depends_on")),
                related_to=_edge_refs(raw.get("related_to")),
                selected=bool(raw.get("selected", True)),
            )
        )
    return summary, questions, items


class _ScopeDocumentEntry(BaseModel):
    """One `documents` entry as a scope REPLY may actually write it.

    `TicketStudioPlanDocument` is what the session STORES, so `ref` and `title` are
    required on it; a model's reply is not the stored index, and an entry arriving
    short of one of them should cost that entry rather than the whole array. Every
    field therefore defaults here, and `parse_scope_documents` decides which entries
    survive into the stored shape.
    """

    model_config = ConfigDict(extra="ignore")

    ref: str = ""
    ticket_ref: str = ""
    kind: str = "document"
    title: str = ""
    summary: str = ""


_SCOPE_DOCUMENTS_ADAPTER = TypeAdapter(list[_ScopeDocumentEntry])


def parse_scope_documents(text: str) -> list[TicketStudioPlanDocument]:
    """The planning-document INDEX a scope reply carries, if any.

    Separate from `parse_scope_payload` rather than a fourth element of its tuple:
    the index is the session's, not the draft's, and every caller of that function
    wants the tickets. The reply is cheap to re-read, and nothing else about the
    draft changes when a document is added or dropped.

    An entry with no title is dropped the way a ticket with no title is -- it names
    nothing the operator could approve, and the index is a review surface.
    """
    payload = extract_json_block(text)
    if not payload:
        return []

    try:
        entries = _SCOPE_DOCUMENTS_ADAPTER.validate_python(payload.get("documents") or [])
    except ValidationError as exc:
        # Not silent: the stored index stays as it was, and the reason the reply's
        # own documents were dropped is in the log rather than nowhere.
        logger.warning("Scoper returned an unreadable `documents` array; ignoring it: %s", exc)
        return []

    documents: list[TicketStudioPlanDocument] = []
    for entry in entries:
        title = entry.title.strip()
        if not title:
            continue
        documents.append(
            TicketStudioPlanDocument(
                ref=entry.ref.strip() or f"doc-{len(documents) + 1}",
                ticket_ref=entry.ticket_ref.strip(),
                kind=entry.kind.strip() or "document",
                title=title,
                summary=entry.summary.strip(),
            )
        )
    return documents


def parse_survey_payload(text: str) -> tuple[str, list[str], list[TicketStudioSurveyFinding]]:
    payload = extract_json_block(text)
    if not payload:
        return "", [], []

    summary = str(payload.get("summary") or "").strip()
    questions = [
        str(item).strip()
        for item in (payload.get("clarifying_questions") or [])
        if str(item).strip()
    ]

    findings: list[TicketStudioSurveyFinding] = []
    for raw in payload.get("findings") or []:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        verdict = str(raw.get("verdict") or "adapt").strip().lower()
        if verdict not in VALID_SURVEY_VERDICTS:
            verdict = "adapt"
        paths = [str(path).strip() for path in (raw.get("source_paths") or []) if str(path).strip()]
        findings.append(
            TicketStudioSurveyFinding(
                ref=str(raw.get("ref") or f"find-{len(findings) + 1}"),
                title=title,
                repo_slug=str(raw.get("repo_slug") or "").strip(),
                source_paths=paths,
                what_it_gives=str(raw.get("what_it_gives") or "").strip(),
                fit=str(raw.get("fit") or "").strip(),
                risks=str(raw.get("risks") or "").strip(),
                verdict=verdict,
                effort=str(raw.get("effort") or "").strip(),
                # Pre-check everything the scoper did not dismiss: the operator
                # prunes a shortlist rather than re-selecting the whole survey.
                selected=verdict != "skip",
            )
        )
    return summary, questions, findings


def clarifying_questions_resolved(questions: list[str], answers: list[str]) -> bool:
    if not questions:
        return True
    if len(answers) < len(questions):
        return False
    return all(str(answers[index] or "").strip() for index in range(len(questions)))


def format_studio_reply_for_display(content: str) -> str:
    payload = extract_json_block(content)
    prose = re.sub(r"```(?:json)?\s*\{.*?\}\s*```", "", content, flags=re.DOTALL).strip()
    if not payload:
        return prose or content.strip()

    parts: list[str] = []
    if prose:
        parts.append(prose)

    summary = str(payload.get("summary") or "").strip()
    if summary and summary not in prose:
        parts.append(summary)

    questions = [
        str(item).strip()
        for item in (payload.get("clarifying_questions") or [])
        if str(item).strip()
    ]
    if questions:
        parts.append("**Questions**\n" + "\n".join(f"- {question}" for question in questions))

    tickets = payload.get("tickets") or []
    if tickets:
        parts.append(f"**Proposed {len(tickets)} draft ticket(s)** — see the draft panel.")

    if parts:
        return "\n\n".join(parts)
    return "Updated scope."


def _format_answers_message(questions: list[str], answers: list[str]) -> str:
    lines = [ANSWERS_MESSAGE_HEADER]
    for index, question in enumerate(questions):
        lines.append(f"- {question}")
        lines.append(f"  {answers[index] if index < len(answers) else ''}")
    return "\n".join(lines)


def _message_view(msg: TicketStudioMessage) -> dict:
    return {
        "id": msg.id,
        "role": msg.role,
        "content": msg.content,
        "display_content": format_studio_reply_for_display(msg.content)
        if msg.role == "assistant"
        else msg.content,
        "parts": load_parts_json(msg.parts_json),
        "created_at": msg.created_at.isoformat(),
    }


def _session_view(
    session: Session,
    session_row: TicketStudioSession,
    *,
    messages: list[TicketStudioMessage] | None = None,
) -> TicketStudioSessionView:
    workspace = session.get(Workspace, session_row.workspace_id)
    parent_title = ""
    if session_row.parent_ticket_id:
        parent = session.get(Ticket, session_row.parent_ticket_id)
        if parent:
            parent_title = parent.title
    if messages is None:
        messages = list_studio_messages(session, session_row.id)
    questions = json.loads(session_row.clarifying_questions_json or "[]")
    answers = load_clarifying_answers(session_row)
    imported_tickets = json.loads(session_row.imported_tickets_json or "[]")
    run_status, active_turn_id = studio_run_status(session, session_row.id)
    return TicketStudioSessionView(
        id=session_row.id,
        workspace_slug=workspace.slug if workspace else "",
        title=session_row.title,
        brief=session_row.brief,
        parent_ticket_id=session_row.parent_ticket_id,
        parent_ticket_title=parent_title,
        status=session_row.status,
        summary=session_row.summary,
        clarifying_questions=questions,
        clarifying_answers=answers,
        clarifying_resolved=clarifying_questions_resolved(questions, answers),
        draft=load_draft(session_row),
        messages=[_message_view(msg) for msg in messages],
        runtime=get_studio_runtime(session_row).model_dump(),
        is_preview=session_row.is_preview,
        imported_tickets=imported_tickets,
        run_status=run_status,
        active_turn_id=active_turn_id,
        reference_repos=ReferenceRepoService(session).views_for(
            load_reference_repo_ids(session_row)
        ),
        survey=load_survey(session_row),
        plan_workspaces=load_plan_workspaces(session_row),
        documents=load_documents(session_row),
        commit_ledger=load_ledger(session_row),
        created_at=session_row.created_at,
        updated_at=session_row.updated_at,
    )


def list_studio_messages(
    session: Session, session_id: str, *, limit: int = 200
) -> list[TicketStudioMessage]:
    """Settled messages only. A pending assistant row has no content yet — it is a
    turn in flight, surfaced through ``studio_run_status`` instead. Prompt history
    reads through here too, so an in-flight turn never feeds itself back.
    """
    return list(
        session.exec(
            select(TicketStudioMessage)
            .where(
                TicketStudioMessage.session_id == session_id,
                TicketStudioMessage.status != "pending",
            )
            .order_by(TicketStudioMessage.created_at.asc())
            .limit(limit)
        ).all()
    )


def latest_pending_studio_turn(session: Session, session_id: str) -> TicketStudioMessage | None:
    """The session's in-flight turn, if any."""
    return session.exec(
        select(TicketStudioMessage)
        .where(
            TicketStudioMessage.session_id == session_id,
            TicketStudioMessage.status == "pending",
        )
        .order_by(col(TicketStudioMessage.created_at).desc())
        .limit(1)
    ).first()


def studio_run_status(session: Session, session_id: str) -> tuple[str, str | None]:
    """Return (run_status, active_turn_id) for the session's latest scoper turn."""
    pending = latest_pending_studio_turn(session, session_id)
    if pending:
        return "running", pending.id
    return "idle", None


def _readable_reference_dirs(session: Session, session_row: TicketStudioSession) -> list[str]:
    repos: list[ReferenceRepo] = ReferenceRepoService(session).get_many(
        load_reference_repo_ids(session_row)
    )
    return [repo.local_path for repo in repos if repo.local_path and is_cloned(repo.local_path)]


def _assert_adapter_can_read_extra_dirs(workspace: Workspace) -> None:
    """Only the claude adapter takes --add-dir.

    Without this the survey still runs, reads nothing outside the workspace, and
    reports confident findings invented from the repo name alone.
    """
    adapter = resolve_effective_adapter(workspace=workspace)
    if adapter != "claude":
        raise ValueError(
            f"Reference repos need the claude CLI adapter to be readable (this session "
            f"runs '{adapter}'). Switch the session runtime to claude, or detach the "
            f"reference repos."
        )


def invoke_ticket_studio_model(
    session: Session,
    session_row: TicketStudioSession,
    latest_user_message: str,
    *,
    mode: str = "chat",
    turn_id: str = "",
) -> str:
    """Run one scoper turn.

    ``turn_id`` is the pending assistant row this turn settles onto. Passing it
    streams the scoper's reasoning to that turn's thinking channel — a scope
    turn returns a whole ticket hierarchy and is the longest wait in the app,
    so it is the surface with the most to gain from not being a blank spinner.
    """
    stub = stub_response(TICKET_STUDIO_CLI_PROFILE)
    if stub is not None:
        return stub

    workspace = session.get(Workspace, session_row.workspace_id)
    if not workspace:
        raise ValueError("Session workspace not found")

    effective_workspace = apply_studio_runtime_overrides(workspace, session_row)
    extra_dirs = _readable_reference_dirs(session, session_row)
    if extra_dirs:
        _assert_adapter_can_read_extra_dirs(effective_workspace)

    history = list_studio_messages(session, session_row.id)
    prompt = build_studio_prompt(
        session_row,
        workspace,
        history,
        latest_user_message,
        session=session,
        mode=mode,
    )
    thinking = ChatTurnThinkingSink(turn_id) if turn_id else None
    try:
        return run_cli_agent_turn(
            TICKET_STUDIO_CLI_PROFILE,
            workspace=effective_workspace,
            prompt=prompt,
            # "clarify"/"scope"/"survey" replies carry a JSON block whose size scales with
            # ticket count; truncating those mid-JSON breaks parsing, so only guard against
            # runaway output.
            reply_cap=None if mode == "chat" else SCOPE_REPLY_CAP,
            extra_dirs=extra_dirs,
            thinking_sink=thinking,
            # Ticket MCP floor — DB agent grants may lag (create_ticket was
            # missing from the seeded scoper). Claude/Cursor/Codex ignore this
            # list and pick up MCP via build_triage_invocation; LM Studio needs it.
            run_id=turn_id or "ticket-studio",
            workspace_slug=effective_workspace.slug or "",
            granted_tools=mcp_tool_values(TICKET_STUDIO_MCP_TOOLS),
        )
    finally:
        if thinking:
            thinking.close()


def _repair_draft_for_session(
    session_row: TicketStudioSession,
    items: list[TicketStudioDraftItem],
    *,
    parent_type: WorkItemType | None,
) -> list[TicketStudioDraftItem]:
    """Make a proposed draft legal before it reaches the session."""
    return repair_draft_hierarchy(
        items,
        parent_type=parent_type,
        root_title=session_row.title or "Untitled scope",
        root_description=session_row.brief,
    )


def _carry_over_answers(session_row: TicketStudioSession, questions: list[str]) -> list[str]:
    """Answers for a new round of questions, keeping only the ones still being asked.

    Answers used to be carried over by position, so a fresh round arrived pre-filled with
    the previous round's answers to entirely different questions.
    """
    previous_questions = json.loads(session_row.clarifying_questions_json or "[]")
    previous_answers = load_clarifying_answers(session_row)
    answers: list[str] = []
    for index, question in enumerate(questions):
        unchanged = index < len(previous_questions) and previous_questions[index] == question
        answers.append(
            previous_answers[index] if unchanged and index < len(previous_answers) else ""
        )
    return answers


def _apply_documents_to_session(
    session_row: TicketStudioSession, reply: str, *, expand_ref: str
) -> None:
    """Fold a scope reply's document index into the session, next to its draft.

    Replace and merge follow the draft exactly: an ordinary scope turn replaces the
    whole plan, so its documents replace the whole index, while an expansion only
    reshapes one subtree and so merges by `ref`, keeping the entries the earlier
    turns wrote. A reply that carries no `documents` key leaves the stored index
    alone either way -- a turn that mentions no document has not withdrawn one.
    """
    incoming = parse_scope_documents(reply)
    if not incoming:
        return
    if expand_ref:
        by_ref = {entry.ref: entry for entry in load_documents(session_row)}
        by_ref.update({entry.ref: entry for entry in incoming})
        incoming = list(by_ref.values())
    session_row.documents_json = json.dumps([entry.model_dump(mode="json") for entry in incoming])


def _apply_scope_to_session(
    session_row: TicketStudioSession,
    reply: str,
    *,
    apply_tickets: bool = True,
    parent_type: WorkItemType | None = None,
    clear_questions_when_empty: bool = False,
    expand_ref: str = "",
) -> bool:
    """Fold a scope reply into the session.

    With no ``expand_ref`` the reply REPLACES the draft, which is every ordinary
    scope turn and what `test_ticket_studio_scope_and_commit` asserts. With one,
    it replaces only the subtree under that ref and leaves every other item
    byte-identical — the TinkerCG plan rendered whole is 505,018 characters
    against a 200,000 reply cap, so a plan that size exists only as successive
    expansions (PLAN-SCOPE-LOSSLESS b). The empty string is the route's own
    default and means replace: reading it as "truthy-or-merge" would turn every
    ordinary turn into a merge against a ref that does not exist.
    """
    summary, questions, items = parse_scope_payload(reply)
    if not items and not summary and not questions:
        return False
    if summary:
        session_row.summary = summary
    if questions:
        # Read the carry-over before overwriting the questions it is compared against.
        answers = _carry_over_answers(session_row, questions)
        session_row.clarifying_questions_json = json.dumps(questions)
        session_row.clarifying_answers_json = json.dumps(answers)
    elif clear_questions_when_empty:
        # The scoper asked nothing this round: close the open round out rather than
        # leaving an answered card on screen blocking generation forever.
        session_row.clarifying_questions_json = "[]"
        session_row.clarifying_answers_json = "[]"
    if items and apply_tickets:
        if expand_ref:
            # Raises when the ref names nothing: appending the items at the root
            # instead would file them under whichever parent happened to be there.
            items = merge_expansion(load_draft(session_row), items, expand_ref=expand_ref)
        # An unrepairable proposal never becomes the draft: keep the previous one and
        # report why, rather than storing tickets that every later save would reject.
        items = _repair_draft_for_session(session_row, items, parent_type=parent_type)
        session_row.draft_json = json.dumps([item.model_dump(mode="json") for item in items])
        _apply_documents_to_session(session_row, reply, expand_ref=expand_ref)
        session_row.clarifying_questions_json = "[]"
        session_row.clarifying_answers_json = "[]"
    return bool(items or summary or questions)


class TicketStudioConflictError(ValueError):
    """Raised when a turn can't start because one is already in flight for the session."""


def apply_settled_turn(
    session: Session,
    session_row: TicketStudioSession,
    reply: str,
    *,
    mode: str,
    expand_ref: str = "",
) -> None:
    """Fold a finished scoper reply into the session, the way its mode requires.

    This is the half of each path that used to run inline after the model call.
    It lives here, keyed by mode, so the background worker applies exactly what
    the request thread used to — no second copy to drift.
    """
    if mode == STUDIO_TURN_CHAT:
        _apply_scope_to_session(session_row, reply, apply_tickets=False)
        return
    if mode in (STUDIO_TURN_CLARIFY, STUDIO_TURN_BOOTSTRAP_CLARIFY):
        _apply_scope_to_session(
            session_row, reply, apply_tickets=False, clear_questions_when_empty=True
        )
        return

    parent = (
        session.get(Ticket, session_row.parent_ticket_id) if session_row.parent_ticket_id else None
    )
    applied = False
    try:
        applied = _apply_scope_to_session(
            session_row,
            reply,
            apply_tickets=True,
            parent_type=parent.work_item_type if parent else None,
            expand_ref=expand_ref,
        )
    except DraftHierarchyError as exc:
        _report_unusable_scope(session_row, exc.violations)
        applied = True
    except ValueError as exc:
        # A merge whose `expand_ref` names nothing, which reads to the operator as
        # the same thing: the reply could not become the draft, and the stored one
        # is untouched. Reported rather than raised, because this runs on the
        # background turn and a raise there settles as "assistant unavailable".
        _report_unusable_scope(session_row, [str(exc)])
        applied = True
    if not applied:
        session_row.summary = (
            session_row.summary
            or "Scope generation did not return structured tickets — refine the brief or chat further."
        )


def _report_unusable_scope(session_row: TicketStudioSession, violations: list[str]) -> None:
    """Say why the reply was discarded, on the session the operator is looking at."""
    session_row.summary = (
        "Scope generation returned a ticket hierarchy that cannot be repaired, so the "
        "draft was left unchanged. Generate again, or fix the brief:\n"
        + "\n".join(f"- {violation}" for violation in violations)
    )


def has_open_questions(session_row: TicketStudioSession) -> bool:
    return bool(json.loads(session_row.clarifying_questions_json or "[]"))


def _validate_draft_hierarchy(
    items: list[TicketStudioDraftItem],
    *,
    parent_ticket: Ticket | None,
) -> None:
    violations = find_hierarchy_violations(
        items,
        parent_type=parent_ticket.work_item_type if parent_ticket else None,
    )
    if violations:
        raise DraftHierarchyError(violations)


class TicketStudioService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def list_sessions(self, *, workspace_slug: str | None = None) -> list[TicketStudioSessionView]:
        query = select(TicketStudioSession).order_by(TicketStudioSession.updated_at.desc())
        if workspace_slug:
            ws = self.session.exec(
                select(Workspace).where(Workspace.slug == workspace_slug)
            ).first()
            if not ws:
                return []
            query = query.where(TicketStudioSession.workspace_id == ws.id)
        rows = self.session.exec(query).all()
        return [_session_view(self.session, row) for row in rows]

    def get_session(self, session_id: str) -> TicketStudioSessionView | None:
        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            return None
        return _session_view(self.session, row)

    def _validated_session_parent(
        self, workspace_id: str | None, parent_ticket_id: str | None
    ) -> Ticket | None:
        """The work item this session may hang its draft off.

        An INITIATIVE is legal whatever workspace it belongs to — it belongs to
        none, and `ticket_service._validated_parent` already lets a null-workspace
        initiative own a workspace-bound child, so the cross-workspace tree was
        legal one layer down while this check refused to start it
        (PLAN-COMMIT-FIDELITY). Everything else still has to be in the session's
        own workspace: only the initiative case is widened.
        """
        if not parent_ticket_id:
            return None
        parent = self.session.get(Ticket, parent_ticket_id)
        if not parent:
            raise ValueError("Parent ticket not found in workspace")
        if parent.work_item_type == WorkItemType.INITIATIVE:
            return parent
        if parent.workspace_id != workspace_id:
            raise ValueError("Parent ticket not found in workspace")
        return parent

    def _validated_plan_workspaces(self, row: TicketStudioSession, slugs: list[str]) -> list[str]:
        """The plan's workspaces, each one real, the session's own always among them.

        Validated against `workspaces` because a scoper can invent a slug, and an
        item committed into a workspace nobody chose is not recoverable by reading
        the draft. The session's own workspace is always in the set: an item's
        `workspace_slug` defaults to "" meaning "this session's workspace", and
        without it that default would sit outside the set the edge check validates
        against. A refusal writes nothing.
        """
        home = self.session.get(Workspace, row.workspace_id)
        wanted = [slug.strip() for slug in slugs if slug.strip()]
        if not wanted:
            return []
        known = {
            workspace.slug
            for workspace in self.session.exec(
                select(Workspace).where(col(Workspace.slug).in_(wanted))
            ).all()
        }
        unknown = sorted(set(wanted) - known)
        if unknown:
            raise ValueError(
                f"These are not workspaces in this control plane: {unknown}. "
                "A plan can only span workspaces that exist."
            )
        ordered = list(dict.fromkeys(wanted))
        if home and home.slug not in ordered:
            ordered.append(home.slug)
        return ordered

    def update_plan_workspaces(self, session_id: str, slugs: list[str]) -> TicketStudioSessionView:
        """Set the workspaces this plan spans. Draft sessions only."""
        row = self._editable_session(session_id)
        row.plan_workspaces_json = json.dumps(self._validated_plan_workspaces(row, slugs))
        return self._save(row)

    def update_documents(self, session_id: str, documents: list[dict]) -> TicketStudioSessionView:
        """Set the approved planning-document INDEX. Bodies are out of scope here.

        Reached over REST through `update_session`'s `documents` field, not a route
        of its own; kept as a method because the index is its own thing to set and
        the plan's own tests drive it directly.
        """
        row = self._editable_session(session_id)
        index = [TicketStudioPlanDocument.model_validate(entry) for entry in documents]
        row.documents_json = json.dumps([entry.model_dump(mode="json") for entry in index])
        return self._save(row)

    def _editable_session(self, session_id: str) -> TicketStudioSession:
        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            raise ValueError("Ticket studio session not found")
        if row.status != TicketStudioSessionStatus.DRAFT:
            raise ValueError("Only draft sessions can be edited")
        return row

    def _save(self, row: TicketStudioSession) -> TicketStudioSessionView:
        row.updated_at = datetime.now(timezone.utc)
        self.session.add(row)
        self.session.commit()
        self.session.refresh(row)
        return _session_view(self.session, row)

    def create_session(self, body: TicketStudioSessionCreate) -> TicketStudioSessionView:
        title = body.title.strip()
        if not title:
            raise ValueError("Title is required")

        ws = self.session.exec(
            select(Workspace).where(Workspace.slug == body.workspace_slug)
        ).first()
        if not ws:
            raise UnknownWorkspaceSlug(body.workspace_slug)

        parent = self._validated_session_parent(ws.id, body.parent_ticket_id)

        now = datetime.now(timezone.utc)
        imported_tickets_json = json.dumps(body.imported_tickets) if body.imported_tickets else "[]"
        is_preview = body.is_preview or bool(body.imported_tickets)

        draft_items = []
        if body.imported_tickets:
            for idx, ticket in enumerate(body.imported_tickets):
                draft_items.append(
                    TicketStudioDraftItem(
                        ref=ticket.get("external_id", f"imported-{idx}"),
                        work_item_type=ticket.get("work_item_type", WorkItemType.TASK),
                        parent_ref=ticket.get("parent_external_id") or None,
                        title=ticket.get("title", "Imported ticket"),
                        description=ticket.get("description", ""),
                        acceptance_criteria=ticket.get("acceptance_criteria", []),
                        priority=ticket.get("priority", 3),
                        selected=True,
                    )
                )
            # Imports arrive as a flat batch of tasks far more often than as a hierarchy;
            # give them their milestone/feature/capability spine up front.
            draft_items = repair_draft_hierarchy(
                draft_items,
                parent_type=parent.work_item_type if parent else None,
                root_title=title,
                root_description=body.brief.strip(),
            )

        reference_repo_ids = self._validated_repo_ids(ws.id, body.reference_repo_ids)

        row = TicketStudioSession(
            workspace_id=ws.id,
            title=title,
            brief=body.brief.strip(),
            reference_repo_ids_json=json.dumps(reference_repo_ids),
            parent_ticket_id=body.parent_ticket_id,
            is_preview=is_preview,
            imported_tickets_json=imported_tickets_json,
            draft_json=json.dumps([item.model_dump(mode="json") for item in draft_items])
            if draft_items
            else "[]",
            created_at=now,
            updated_at=now,
        )
        self.session.add(row)
        self.session.commit()
        self.session.refresh(row)
        return _session_view(self.session, row)

    def update_session(
        self, session_id: str, body: TicketStudioSessionUpdate
    ) -> TicketStudioSessionView:
        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            raise ValueError("Ticket studio session not found")
        if row.status != TicketStudioSessionStatus.DRAFT:
            raise ValueError("Only draft sessions can be edited")

        if body.title is not None:
            title = body.title.strip()
            if not title:
                raise ValueError("Title is required")
            row.title = title
        if body.brief is not None:
            row.brief = body.brief.strip()
        if body.parent_ticket_id is not None:
            self._validated_session_parent(row.workspace_id, body.parent_ticket_id)
            row.parent_ticket_id = body.parent_ticket_id or None
        if body.plan_workspaces is not None:
            row.plan_workspaces_json = json.dumps(
                self._validated_plan_workspaces(row, body.plan_workspaces)
            )
        if body.documents is not None:
            row.documents_json = json.dumps(
                [entry.model_dump(mode="json") for entry in body.documents]
            )

        row.updated_at = datetime.now(timezone.utc)
        self.session.add(row)
        self.session.commit()
        self.session.refresh(row)
        return _session_view(self.session, row)

    def delete_session(self, session_id: str) -> None:
        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            raise ValueError("Ticket studio session not found")
        messages = self.session.exec(
            select(TicketStudioMessage).where(TicketStudioMessage.session_id == session_id)
        ).all()
        for msg in messages:
            self.session.delete(msg)
        self.session.delete(row)
        self.session.commit()

    def set_runtime(
        self, session_id: str, body: WorkspaceRuntimeUpdate
    ) -> WorkspaceRuntimeSettings:
        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            raise ValueError("Ticket studio session not found")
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
        row.runtime_json = json.dumps(payload)
        row.updated_at = datetime.now(timezone.utc)
        self.session.add(row)
        self.session.commit()
        self.session.refresh(row)
        return get_studio_runtime(row)

    def _validated_repo_ids(self, workspace_id: str, repo_ids: list[str]) -> list[str]:
        """Keep the given ids, in order, minus duplicates and anything outside this
        workspace — a session must not read a repo attached to another project."""
        seen: set[str] = set()
        valid: list[str] = []
        for repo_id in repo_ids:
            if repo_id in seen:
                continue
            repo = self.session.get(ReferenceRepo, repo_id)
            if not repo or repo.workspace_id != workspace_id:
                raise ValueError(f"Reference repo not found in workspace: {repo_id}")
            seen.add(repo_id)
            valid.append(repo_id)
        return valid

    def set_reference_repos(self, session_id: str, repo_ids: list[str]) -> TicketStudioSessionView:
        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            raise ValueError("Ticket studio session not found")
        if row.status != TicketStudioSessionStatus.DRAFT:
            raise ValueError("Only draft sessions can be edited")

        valid = self._validated_repo_ids(row.workspace_id, repo_ids)
        detached = set(load_reference_repo_ids(row)) - set(valid)
        row.reference_repo_ids_json = json.dumps(valid)
        if detached:
            # Findings cite a repo by slug and path; keeping them after that repo is
            # detached would scope tickets against source nobody can open.
            kept_slugs = {repo.slug for repo in ReferenceRepoService(self.session).get_many(valid)}
            survey = [finding for finding in load_survey(row) if finding.repo_slug in kept_slugs]
            row.survey_json = json.dumps([item.model_dump(mode="json") for item in survey])
        row.updated_at = datetime.now(timezone.utc)
        self.session.add(row)
        self.session.commit()
        self.session.refresh(row)
        return _session_view(self.session, row)

    def generate_survey(self, session_id: str) -> TicketStudioSessionView:
        """Have the scoper read the attached reference repos and report what is worth taking."""
        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            raise ValueError("Ticket studio session not found")
        if row.status != TicketStudioSessionStatus.DRAFT:
            raise ValueError("Cannot survey a committed session")
        if not _readable_reference_dirs(self.session, row):
            raise ValueError("Attach at least one cloned reference repo before surveying")

        prompt = (
            "Survey the attached reference repos against this project and this brief. "
            "Return findings in the JSON survey block."
        )
        self.session.add(TicketStudioMessage(session_id=row.id, role="user", content=prompt))
        row.updated_at = datetime.now(timezone.utc)
        self.session.add(row)
        self.session.commit()

        try:
            reply = invoke_ticket_studio_model(self.session, row, prompt, mode="survey")
        except Exception as exc:  # noqa: BLE001 - any provider error becomes a visible "unavailable" reply
            reply = f"Ticket studio assistant unavailable: {exc}"

        self.session.add(TicketStudioMessage(session_id=row.id, role="assistant", content=reply))
        summary, questions, findings = parse_survey_payload(reply)
        if findings:
            row.survey_json = json.dumps([item.model_dump(mode="json") for item in findings])
        if summary:
            row.summary = summary
        if questions:
            row.clarifying_questions_json = json.dumps(questions)
            row.clarifying_answers_json = json.dumps(_carry_over_answers(row, questions))
        if not findings and not summary:
            row.summary = (
                "The survey did not return structured findings — check the reference repo "
                "clone, or refine the brief and run it again."
            )
        row.updated_at = datetime.now(timezone.utc)
        self.session.add(row)
        self.session.commit()

        messages = list_studio_messages(self.session, row.id)
        self.session.refresh(row)
        return _session_view(self.session, row, messages=messages)

    def save_survey(
        self, session_id: str, findings: list[TicketStudioSurveyFinding]
    ) -> TicketStudioSessionView:
        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            raise ValueError("Ticket studio session not found")
        if row.status != TicketStudioSessionStatus.DRAFT:
            raise ValueError("Only draft sessions can be edited")

        row.survey_json = json.dumps([item.model_dump(mode="json") for item in findings])
        row.updated_at = datetime.now(timezone.utc)
        self.session.add(row)
        self.session.commit()
        self.session.refresh(row)
        return _session_view(self.session, row)

    def update_draft(
        self, session_id: str, items: list[TicketStudioDraftItem]
    ) -> TicketStudioSessionView:
        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            raise ValueError("Ticket studio session not found")
        if row.status != TicketStudioSessionStatus.DRAFT:
            raise ValueError("Only draft sessions can be edited")

        parent = self.session.get(Ticket, row.parent_ticket_id) if row.parent_ticket_id else None
        _validate_draft_hierarchy(items, parent_ticket=parent)

        row.draft_json = json.dumps([item.model_dump(mode="json") for item in items])
        row.updated_at = datetime.now(timezone.utc)
        self.session.add(row)
        self.session.commit()
        self.session.refresh(row)
        return _session_view(self.session, row)

    def _require_idle(self, row: TicketStudioSession) -> None:
        """Refuse a turn while one is in flight.

        Checked before a caller mutates the session as well as inside
        ``_start_turn``: ``save_clarifications`` writes the answers first, and a
        conflict raised after that would leave the request holding changes it
        never meant to keep.
        """
        if latest_pending_studio_turn(self.session, row.id):
            raise TicketStudioConflictError(
                "The scoper is still working on this session — wait for the current turn to finish."
            )

    def _start_turn(
        self,
        row: TicketStudioSession,
        *,
        user_content: str,
        mode: str,
        expand_ref: str = "",
    ) -> TicketStudioSessionView:
        """Record the operator's turn and a pending scoper turn, then return.

        Executes nothing — the caller schedules ``view.active_turn_id`` next.
        Every path that hands work to the scoper goes through here, so none of
        them can go back to running the model on the request thread.
        """
        self._require_idle(row)
        self.session.add(TicketStudioMessage(session_id=row.id, role="user", content=user_content))
        assistant_message = TicketStudioMessage(
            session_id=row.id,
            role="assistant",
            content="",
            status="pending",
            turn_mode=mode,
            expand_ref=expand_ref,
        )
        self.session.add(assistant_message)
        row.updated_at = datetime.now(timezone.utc)
        self.session.add(row)
        self.session.commit()
        self.session.refresh(row)
        return _session_view(self.session, row)

    def send_message(self, session_id: str, content: str) -> TicketStudioSessionView:
        text = content.strip()
        if not text:
            raise ValueError("Message cannot be empty")

        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            raise ValueError("Ticket studio session not found")
        if row.status != TicketStudioSessionStatus.DRAFT:
            raise ValueError("Cannot chat on a committed session")

        return self._start_turn(row, user_content=text, mode=STUDIO_TURN_CHAT)

    def request_clarifications(
        self, session_id: str, *, auto_scope: bool = False
    ) -> TicketStudioSessionView:
        """Ask the scoper what is unclear.

        ``auto_scope`` is what bootstrapping a brand-new session wants: if the
        scoper comes back with nothing to ask, generate the breakdown rather
        than leaving the operator on an empty draft. The chain lives on the
        turn, not in the caller, so it survives the reload that the caller's
        await would not.
        """
        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            raise ValueError("Ticket studio session not found")
        if row.status != TicketStudioSessionStatus.DRAFT:
            raise ValueError("Cannot clarify a committed session")

        prompt = "Review this feature brief and return clarifying questions only (no tickets yet)."
        mode = STUDIO_TURN_BOOTSTRAP_CLARIFY if auto_scope else STUDIO_TURN_CLARIFY
        return self._start_turn(row, user_content=prompt, mode=mode)

    def save_clarifications(self, session_id: str, answers: list[str]) -> TicketStudioSessionView:
        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            raise ValueError("Ticket studio session not found")
        if row.status != TicketStudioSessionStatus.DRAFT:
            raise ValueError("Only draft sessions can be edited")

        self._require_idle(row)

        questions = json.loads(row.clarifying_questions_json or "[]")
        if not questions:
            raise ValueError("No clarifying questions to answer")

        normalized = [
            str(answers[index] if index < len(answers) else "").strip()
            for index in range(len(questions))
        ]
        if not clarifying_questions_resolved(questions, normalized):
            raise ValueError("Answer every clarifying question before generating tickets")

        row.clarifying_answers_json = json.dumps(normalized)
        # The answers join the conversation so that a follow-up round can replace the open
        # questions without discarding what the operator already told the scoper. Answering
        # is the operator's turn; hand straight back to the scoper rather than making them
        # press a button to find out whether anything is still unclear.
        transcript = _format_answers_message(questions, normalized)
        return self._start_turn(row, user_content=transcript, mode=STUDIO_TURN_CLARIFY)

    def generate_scope(self, session_id: str, *, expand_ref: str = "") -> TicketStudioSessionView:
        """Hand the brief to the scoper.

        With an ``expand_ref`` the reply expands that one ref instead of
        replacing the draft, which is how a plan past `SCOPE_REPLY_CAP` is built
        over successive turns. The ref is recorded on the TURN, not held on the
        request, because the background worker is what folds the reply in.
        """
        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            raise ValueError("Ticket studio session not found")
        if row.status != TicketStudioSessionStatus.DRAFT:
            raise ValueError("Cannot scope a committed session")

        questions = json.loads(row.clarifying_questions_json or "[]")
        answers = load_clarifying_answers(session_row=row)
        if questions and not clarifying_questions_resolved(questions, answers):
            raise ValueError("Answer all clarifying questions before generating tickets")

        ref = expand_ref.strip()
        if ref and ref not in {item.ref for item in load_draft(row)}:
            raise ValueError(f"Cannot expand '{ref}': it is not a ref in this draft")
        prompt = (
            f"Expand '{ref}': return the full breakdown of the work under it, and only that. "
            "Output tickets in the JSON scope block."
            if ref
            else "Generate the full ticket breakdown for this feature. "
            "Output tickets in the JSON scope block."
        )
        return self._start_turn(row, user_content=prompt, mode=STUDIO_TURN_SCOPE, expand_ref=ref)

    def commit_session(self, session_id: str) -> TicketStudioCommitResult:
        """Create the approved plan — and nothing before it.

        Delegates to `studio_plan_commit`, which is where the cross-workspace,
        edged, resumable behaviour lives. This method's whole job is to decide
        that the session may be committed at all and to hand over what the plan
        is measured against: the home workspace an item with no slug of its own
        falls back to, the session's parent work item, the full draft (so an edge
        pointing at an UNSELECTED item can be refused rather than silently
        dropped), and the plan's workspace set.

        ``status != DRAFT`` still refuses, which is the stated guard against two
        concurrent commits of one session; resuming an INTERRUPTED commit is a
        re-run of a session that never left DRAFT, so the guard and the resume do
        not collide.
        """
        row = self.session.get(TicketStudioSession, session_id)
        if not row:
            raise ValueError("Ticket studio session not found")
        if row.status != TicketStudioSessionStatus.DRAFT:
            raise ValueError("Session already committed")

        workspace = self.session.get(Workspace, row.workspace_id)
        if not workspace:
            raise UnknownWorkspaceSlug(row.workspace_id)

        draft = load_draft(row)
        selected = [item for item in draft if item.selected]
        if not selected:
            raise ValueError("No selected tickets in draft")

        parent_ticket = (
            self.session.get(Ticket, row.parent_ticket_id) if row.parent_ticket_id else None
        )
        _validate_draft_hierarchy(selected, parent_ticket=parent_ticket)

        result = PlanCommit(
            self.session,
            row,
            home_workspace=workspace,
            parent_ticket=parent_ticket,
            selected=selected,
            full_draft=draft,
            # The session's own workspace is always in the plan set: an item's
            # slug defaults to "" meaning exactly that workspace.
            plan_workspaces=[
                *dict.fromkeys([*load_plan_workspaces(row), workspace.slug]),
            ],
            documents=load_documents(row),
        ).run()
        # Leaves DRAFT only now: `PlanCommit.run` returns once the ledger covers
        # every item and every edge, and raises otherwise.
        row.status = TicketStudioSessionStatus.COMMITTED
        row.is_preview = False
        row.updated_at = datetime.now(timezone.utc)
        self.session.add(row)
        self.session.commit()
        return result
