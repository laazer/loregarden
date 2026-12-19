"""The prompt the Ticket Studio scoper reads, and the per-mode task that closes it.

Lifted out of ``ticket_studio_service`` whole, with no change to what any mode
produces: that module reached its size limit, and the prompt is the one piece of
it that answers a different question from the rest (what the model is told,
rather than what the session does with the reply).

``build_studio_prompt`` is still re-exported from ``ticket_studio_service``, so
every caller and test keeps its import.
"""

from __future__ import annotations

import json

from loregarden.agents.mcp_context import resolve_mcp_url
from loregarden.mcp.tool_ids import TICKET_STUDIO_MCP_TOOLS, mcp_tool_values
from loregarden.models.domain import (
    VALID_HIERARCHY,
    Ticket,
    TicketStudioMessage,
    TicketStudioSession,
    Workspace,
)
from loregarden.models.domain.enums import StudioPromptMode
from loregarden.services.reference_repo_service import ReferenceRepoService, is_cloned
from loregarden.services.tickets.ticket_studio_state import (
    ANSWERS_MESSAGE_HEADER,
    MAX_STUDIO_BRIEF_CHARS,
    MAX_STUDIO_HISTORY_MESSAGES,
    MAX_STUDIO_MESSAGE_CHARS,
    SCOPE_JSON_SCHEMA,
    SURVEY_JSON_SCHEMA,
    load_clarifying_answers,
    load_draft,
    load_plan_workspaces,
    load_reference_repo_ids,
    load_survey,
)
from sqlmodel import Session


def reference_repo_block(session: Session, session_row: TicketStudioSession) -> list[str]:
    repos = ReferenceRepoService(session).get_many(load_reference_repo_ids(session_row))
    available = [repo for repo in repos if repo.local_path and is_cloned(repo.local_path)]
    if not available:
        return []
    lines = [
        "## Reference repos",
        "Read-only checkouts of other projects, outside this repo. Read and grep them "
        "freely; never edit them, and never copy a file across without saying so in the "
        "scope.",
    ]
    for repo in available:
        lines.append(f"- {repo.slug} ({repo.url}) at `{repo.local_path}`")
        if repo.notes:
            lines.append(f"  Operator note: {repo.notes}")
    return lines


def selected_findings_block(session_row: TicketStudioSession) -> list[str]:
    selected = [finding for finding in load_survey(session_row) if finding.selected]
    if not selected:
        return []
    lines = [
        "## Reference parts the operator selected",
        "These are the surveyed parts to build tickets around. Anything not listed here "
        "was reviewed and dropped — do not scope it.",
    ]
    for finding in selected:
        paths = ", ".join(finding.source_paths) or "—"
        lines.append(
            f"- [{finding.ref}] {finding.title} ({finding.verdict}, effort {finding.effort or '?'})"
        )
        lines.append(f"  Source: {finding.repo_slug or '—'} :: {paths}")
        if finding.what_it_gives:
            lines.append(f"  Value: {finding.what_it_gives}")
        if finding.fit:
            lines.append(f"  Fit: {finding.fit}")
        if finding.risks:
            lines.append(f"  Risks: {finding.risks}")
    return lines


def _clarifications_block(questions: list[str], answers: list[str]) -> list[str]:
    if not questions:
        return []
    lines = ["## Operator clarifications"]
    for index, question in enumerate(questions):
        answer = answers[index].strip() if index < len(answers) else ""
        lines.append(f"Q: {question}")
        lines.append(f"A: {answer or '—'}")
    return lines


def _settled_rounds_block(history: list[TicketStudioMessage]) -> list[str]:
    """Answered rounds that have scrolled out of the conversation window.

    Grilling runs many rounds, and each one replaces the stored questions, so
    without this an early decision drops out of the prompt before scope is
    generated, and the ticket ends up with an invented answer in its place.
    """
    older = history[:-MAX_STUDIO_HISTORY_MESSAGES]
    rounds = [
        msg.content
        for msg in older
        if msg.role == "user" and msg.content.startswith(ANSWERS_MESSAGE_HEADER)
    ]
    if not rounds:
        return []
    return ["## Settled decisions (earlier rounds)", *rounds]


def _plan_vocabulary_block(session_row: TicketStudioSession, workspace: Workspace) -> list[str]:
    """What a cross-workspace plan may carry, named for the scoper.

    `TicketStudioDraftItem` carries `workspace_slug`, `depends_on` and `related_to`,
    the session carries a planning-document index, and `parse_scope_payload` /
    `parse_scope_documents` read all four off a reply -- but a field the prompt
    never names cannot appear in one. Measured before this block existed: a real
    scope turn over four plan workspaces returned 96 items, every one of them with
    an empty `workspace_slug`, no edges and no documents, so the whole vocabulary
    was reachable only from a draft a person wrote by hand.

    Emitted for the scope mode, which is both the first scope turn and every
    `expand_ref` turn after it (`STUDIO_TURN_SCOPE` maps to this one mode), so an
    expansion is told the same vocabulary as the turn it expands.
    """
    plan_workspaces = load_plan_workspaces(session_row)
    lines = [
        "## Plan vocabulary: workspaces, edges and documents",
        "Beyond the fields above, each ticket may carry:",
        "- `workspace_slug`: the workspace the ticket is created in. Empty means this "
        f"session's own workspace, `{workspace.slug}`. An `initiative` item belongs to NO "
        "workspace at all -- leave its `workspace_slug` empty whatever else the plan says.",
        "- `depends_on`: what this ticket waits for, as refs of other items in this same "
        "draft, or the external ids of tickets that already exist (for example "
        "`lg-carry-product-820`). Dependencies ACROSS workspaces are expected, not an error.",
        "- `related_to`: the same addressing, for work that is related rather than blocking.",
        "NEVER name an ANCESTOR in `depends_on`. An item's parent, grandparent or root "
        "initiative is not something it waits for: a parent is complete only once its "
        "children are, so an item waiting on its own ancestor deadlocks both, and the "
        "draft reports every such edge at once and refuses to commit the WHOLE plan. "
        "Measured on a real run of this prompt: 83 of 179 dependency edges named an "
        "ancestor, and nothing could be created until they were gone.",
        "Depend instead on SIBLINGS, on items under other parents, and on items in other "
        "workspaces -- those are the edges that say something an operator cannot read off "
        "the hierarchy already. Self-edges and cycles are refused on the same pass.",
        "A top-level `documents` array records the planning documents the plan needs, as an "
        "INDEX only -- `{ref, ticket_ref, kind, title, summary}`, no bodies. `ticket_ref` is "
        "the ref of the item the document is recorded against, normally the plan's root.",
    ]
    if plan_workspaces:
        lines.extend(
            [
                "",
                "Workspaces in play for this plan, and the only slugs `workspace_slug` may "
                "name: " + ", ".join(f"`{slug}`" for slug in plan_workspaces) + ".",
                "This plan spans all of them. Every one of those workspaces carries at "
                "least one milestone of its own and the tickets under it, placed by their "
                "own `workspace_slug` -- a plan that names one workspace and leaves the "
                "rest empty is the wrong answer to this brief. Give a workspace TWO OR "
                "MORE milestones where the brief gives it distinct bodies of work; one "
                "milestone per workspace is a floor, not the shape to aim for.",
                "Keep the milestone count proportionate, about two per workspace and no "
                "more than eleven in the whole plan: past that a milestone is really a "
                "feature, and the operator reading the plan cannot see the shape of the "
                "work at all.",
                "Root the plan in a single `initiative` item with no parent and no "
                "workspace, put those milestones under it, and the work under them. A "
                "milestone's children stay in the milestone's own workspace; "
                "cross-workspace links are edges, never parent links.",
                "Edges are most of what makes this plan usable, so do not leave "
                "`depends_on` empty by default: an item that cannot start until another "
                "lands says so. A plan of this size carries about three dependency edges "
                "for every two tickets, and roughly one relation edge for every four -- "
                "counting only the edges that survive the ancestor rule above.",
                "A feature or a capability with NO `depends_on` at all is the exception, "
                "not the rule: it claims nothing in the plan has to land before it, which "
                "of a mid-plan body of work is almost never true. Measured on a real run "
                "of this prompt: 49 of 160 work items named nothing they wait for, and 40 "
                "of those were features and capabilities, so the plan read as a hierarchy "
                "with a few edges rather than an ordered one.",
                "Keep each milestone's subtree PROPORTIONATE: about ten to twenty items "
                "under one milestone, and about a hundred to a hundred and fifty items in "
                "the whole plan. Measured on a real run: one expansion returned a 35-item "
                "subtree beside peers of eight, which took the plan past the size an "
                "operator can review in one sitting without making it any better ordered. "
                "Work that does not fit belongs under a second milestone, not piled under "
                "one.",
                "That initiative is the ONLY item with a null `parent_ref`. Measured on a "
                "real run of this prompt: one feature left without a parent grew a "
                "synthesized milestone beside the initiative, a second root nobody planned.",
            ]
        )
    return lines


def _parent_block(session_row: TicketStudioSession, session: Session) -> list[str]:
    if not session_row.parent_ticket_id:
        return []
    parent = session.get(Ticket, session_row.parent_ticket_id)
    if not parent:
        return []
    return [
        f"Parent work item: {parent.external_id} · {parent.title} ({parent.work_item_type.value})",
        "Root scoped tickets must be valid children of this parent.",
        f"Allowed root types: {[t.value for t in VALID_HIERARCHY.get(parent.work_item_type, [])]}",
        "",
    ]


def _draft_lines(current_draft: list) -> list[str]:
    return [
        f"- [{item.ref}] {item.work_item_type.value}: {item.title}"
        + (f" (parent: {item.parent_ref})" if item.parent_ref else "")
        for item in current_draft
    ]


def _conversation_lines(history: list[TicketStudioMessage]) -> list[str]:
    if not history:
        return []
    lines = ["## Conversation"]
    for msg in history[-MAX_STUDIO_HISTORY_MESSAGES:]:
        speaker = "Operator" if msg.role == "user" else "Assistant"
        content = msg.content
        if len(content) > MAX_STUDIO_MESSAGE_CHARS:
            content = content[:MAX_STUDIO_MESSAGE_CHARS] + "…"
        lines.append(f"{speaker}: {content}")
    lines.append("")
    return lines


def build_studio_prompt(
    session_row: TicketStudioSession,
    workspace: Workspace,
    history: list[TicketStudioMessage],
    latest_user_message: str,
    *,
    session: Session,
    mode: StudioPromptMode | str = StudioPromptMode.CHAT,
) -> str:
    # Normalized once, up front: every later comparison is against the enum, and a
    # caller passing the bare string (which most do) is accepted here rather than
    # compared as a string three times further down.
    prompt_mode = StudioPromptMode(mode)
    parent_block = _parent_block(session_row, session)

    brief = (session_row.brief or "—")[:MAX_STUDIO_BRIEF_CHARS]
    if session_row.brief and len(session_row.brief) > MAX_STUDIO_BRIEF_CHARS:
        brief += "…"

    current_draft = load_draft(session_row)
    draft_lines = _draft_lines(current_draft)

    questions = json.loads(session_row.clarifying_questions_json or "[]")
    answers = load_clarifying_answers(session_row)

    sections = [
        "# Loregarden Ticket Studio",
        "You are the Ticket Studio scoping assistant.",
        "Help the operator break a feature or initiative into a hierarchy of Loregarden work items.",
        "Respond in concise prose. When emitting structured scope, use a single fenced JSON block only — no markdown tables.",
        "",
        "Valid hierarchy — the only parent each type may have:",
        "- milestone → feature | bug",
        "- feature → capability | bug",
        "- capability → task | bug",
        "",
        "Never skip a layer. A task's parent must be a capability, a capability's parent must",
        "be a feature, and a feature's parent must be a milestone. A task hanging directly off",
        "a feature or milestone is rejected, as is any ticket parented to a task or a bug.",
        "",
        "## Loregarden MCP",
        f"MCP endpoint: `{resolve_mcp_url()}`",
        f"workspace: `{workspace.slug}`",
        "Ticket MCP tools are wired in and callable directly — use them to look up existing "
        "tickets, create missing ones the operator asks for mid-chat, or update titles/"
        "descriptions/acceptance criteria. Prefer MCP over guessing ids from memory.",
        "Tools: " + ", ".join(mcp_tool_values(TICKET_STUDIO_MCP_TOOLS)),
        "",
        f"Workspace: {workspace.slug}",
        f"Session title: {session_row.title}",
        *parent_block,
        "## Feature brief",
        brief,
        "",
    ]

    reference_lines = reference_repo_block(session, session_row)
    if reference_lines:
        sections.extend([*reference_lines, ""])

    if prompt_mode != StudioPromptMode.SURVEY:
        findings_lines = selected_findings_block(session_row)
        if findings_lines:
            sections.extend([*findings_lines, ""])

    if current_draft:
        sections.extend(["## Current draft tickets", *draft_lines, ""])

    clarification_lines = _clarifications_block(questions, answers)
    if clarification_lines:
        sections.extend([*clarification_lines, ""])

    settled_lines = _settled_rounds_block(history)
    if settled_lines:
        sections.extend([*settled_lines, ""])

    sections.extend(_conversation_lines(history))

    sections.extend(["## Latest operator message", latest_user_message, ""])

    # Both scoping modes emit SCOPE_JSON_SCHEMA, so both have to be told what the
    # three ticket fields and the documents array in it mean.
    if prompt_mode in (StudioPromptMode.SCOPE, StudioPromptMode.CLARIFY):
        sections.extend([*_plan_vocabulary_block(session_row, workspace), ""])

    sections.extend(_task_section(prompt_mode))
    return "\n".join(sections)


def _task_section(mode: StudioPromptMode) -> list[str]:
    """The per-mode instructions that close the scoper prompt."""
    if mode == StudioPromptMode.SURVEY:
        return [
            "## Task",
            "Survey the reference repos above against this repo and report which parts "
            "are worth bringing over for the brief. This is the only job this turn — "
            "do not propose tickets.",
            "Work from the actual source: read and grep both the reference repo and "
            "this repo before judging anything. A finding that does not name real "
            "paths in the reference repo is worthless.",
            "For each candidate part, decide honestly between:",
            "- adopt: port it largely as-is, it fits our stack",
            "- adapt: the idea and much of the code carry over, but it needs reshaping "
            "to our models/services",
            "- inspire: worth copying the approach, not the code",
            "- skip: looked at it, not worth it here (say why — a skipped finding saves "
            "the next person the same look)",
            "Reject parts we already have. Check this repo first and say so in `fit` "
            "when something duplicates existing code.",
            "Reuse before you port. Find the module here that already does the nearest "
            "thing — a service, a model, a client component — and name it in `fit` as what "
            "the work would extend. A finding that rebuilds a primitive we own is a defect, "
            "not a finding.",
            "Carry only what the brief needs. A capability the reference repo is proud of, "
            "that nothing in the brief asks for, is a `skip` — say so and move on.",
            "We build what we keep. A finding is a pattern to reimplement here on our own "
            "components — not a dependency to take on. Say in `risks` what porting it costs "
            "us to own, not whether to own it.",
            "Order findings by value to this project, highest first. Ten sharp findings "
            "beat forty shallow ones.",
            "Output JSON with `summary`, `clarifying_questions` (usually empty), and `findings`.",
            SURVEY_JSON_SCHEMA,
        ]
    if mode == StudioPromptMode.CLARIFY:
        return [
            "## Task",
            "Grill the operator on the feature brief until the scope is complete. "
            "Completeness beats speed: a decision left open here gets invented downstream.",
            "You have real Read/Grep/Bash access to this repo. Investigate existing code, "
            "similar features, and config defaults first, and never ask what the repo answers.",
            "Walk the decision tree branch by branch, most foundational first. Ask the next "
            "3-5 open decisions, each with your recommended answer and its reason, so the "
            "operator can accept it in one word. There is no cap on rounds; follow the new "
            "branches each answer opens.",
            "Before stopping, check the scope covers: the question it answers for the operator "
            "and the action it leads to; what is out of scope; a testable acceptance criterion "
            "per outcome; how failures surface; data and migration effects; dependencies; and, "
            "for a user-facing surface, its loading, empty, error, in-flight and keyboard states.",
            "Output JSON with `summary`, `clarifying_questions`, and `tickets: []`.",
            "Do not propose tickets yet.",
            "The operator's answers and settled decisions may appear above; never re-ask them. "
            "A point the operator deferred takes your recommendation as a stated assumption.",
            "Once nothing material is open, return an empty `clarifying_questions` array and "
            "list the settled decisions in `summary`.",
            SCOPE_JSON_SCHEMA,
        ]
    if mode == StudioPromptMode.SCOPE:
        return [
            "## Task",
            "Produce the full ticket breakdown using operator clarifications when provided.",
            "Output JSON with `summary`, `clarifying_questions: []`, and populated `tickets`.",
            "Do not ask new clarifying questions — use reasonable defaults for anything still ambiguous.",
            SCOPE_JSON_SCHEMA,
            "",
            "Rules:",
            "- Size the hierarchy to the brief: a small, self-contained change should be a single",
            "  task or bug ticket rather than a deep tree, and work scoped under an existing parent",
            "  should start as close to that parent as the hierarchy allows.",
            "- Keeping it small means fewer siblings, never a skipped layer. Do not invent extra",
            "  capabilities to fill out the tree — but every task you emit still needs a capability",
            "  parent, and every capability a feature parent, up to the root.",
            "- Use unique `ref` values and `parent_ref` pointers (null for roots).",
            "- Each ticket needs testable acceptance_criteria.",
            "- Keep tasks small enough for one agent run.",
            "- When a ticket comes from a selected reference part, name the reference "
            "  repo and the exact source paths in its description, and say whether the "
            "  implementer should port, adapt, or merely take the approach. The "
            "  implementer cannot see this survey.",
        ]
    return [
        "## Task",
        "Reply conversationally in 2–6 sentences to refine the scope.",
        "You have real Read/Grep/Bash access to this repo — before asking the operator "
        "anything, check whether the codebase already answers it (existing similar "
        "features, models/services, naming conventions, config defaults).",
        "If the conversation leaves a decision open that would change the hierarchy, the "
        "scope or an acceptance criterion, ask it, with your recommended answer. "
        "Completeness beats speed.",
        "If the operator asks to generate tickets, remind them to answer clarifying questions first,",
        "then use Generate tickets. Only include JSON when explicitly asked to draft tickets.",
    ]
