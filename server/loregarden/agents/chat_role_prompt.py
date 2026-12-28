"""The parts of a chat prompt that every operator rail shares.

Home chat and ticket triage are the same agent (``triage``, "Baxter") answering
in two places, but each rail used to carry its own copy of the identity and
posture prose. Two copies drift, and only one of them was ever edited.

What lives here is the shared frame: the agent's configured role, the
interactive-vs-advisory posture, and the chat UI wire protocol. What stays in
each service is that rail's own data — the ticket, the snapshot, the history.

Deliberately *not* configurable: the posture blocks and the UI primitives
contract. Posture is derived per turn from adapter capabilities, so static text
cannot express it; the primitives block is a wire protocol the frontend parses,
and a wire protocol behind an editable textarea is a card that silently stops
rendering. The agent's identity is the part an operator should be able to edit,
and that is exactly what ``role_body`` supplies.
"""

from __future__ import annotations

import logging

from loregarden.agents.prompt_blocks import AGENT_ROLE_HEADING, ROLE_BODY_CAP, titled_block
from loregarden.models.domain.enums import ChatSurface

logger = logging.getLogger(__name__)

# Posted by the chat UI Run button on an agent execution plan. Must stay in sync
# with ``agentPlanExecuteMessage`` in the client TodoListPrimitive. It lives here
# rather than in a chat service because the primitives block below interpolates
# it, and both chat services read that block.
AGENT_PLAN_EXECUTE_PREFIX = "Execute this agent execution plan now."


def chat_role_blocks(agent: dict, *, surface: ChatSurface) -> list[str]:
    """The agent's configured role body, under the same heading a stage uses.

    An empty role body renders nothing — correct, but never silently: a chat
    turn running without the identity an operator configured is the failure
    that motivated this module, so it leaves a trace.
    """
    role_body = (agent.get("role_body") or "").strip()
    if not role_body:
        logger.warning(
            "chat prompt built with an empty role body (agent=%r surface=%s); "
            "the rail is running without its configured identity",
            agent.get("slug") or agent.get("id") or "?",
            surface.value,
        )
        return []
    return titled_block(AGENT_ROLE_HEADING, role_body, cap=ROLE_BODY_CAP)


#: On blob-sprite-studio-190 this rail told the operator "sleeves are fixed,
#: v0012 onward are short-sleeve" over five long-sleeved drafts. It had
#: expected its instruction to land, and another agent's note said "sleeves
#: fixed" meaning fixed to long. Neither was a look. Held in both postures:
#: an advisory turn can still read files and MCP records, so it can check.
CLAIMS_NEED_A_CHECK = (
    "Never tell the operator something is fixed, landed, or now looks right unless you "
    "checked it in this turn: opened the image or file, measured it, or ran the check. "
    "Say what you checked. Your own earlier turn, an instruction you passed on, and "
    "another agent's report are claims, not checks; repeat one only as a claim, with "
    "who made it. When the operator says it is still wrong, look before you answer: "
    "they are looking at it and you may not be."
)


#: The workspace's CLAUDE.md tells an agent to ask with `loregarden_ask_operator`
#: and log assumptions with `loregarden_append_checkpoint`. Both belong to a
#: stage run: one sends a stage's work back, the other files under a run id.
#: The initiative planner, asked to expand init-hive-office-6, spent two calls
#: on them from a chat turn, which has neither, before answering in its reply.
CHAT_IS_NOT_A_STAGE_RUN = (
    "This turn is a conversation with the operator, not a pipeline stage run. Ask your "
    "questions and state your assumptions in this reply: the operator reads it. "
    "Do not call `loregarden_ask_operator` or `loregarden_append_checkpoint`: they belong to "
    "a stage run, and here they either fail for want of a stage or run id or file into an "
    "inbox and a log while the operator is waiting on this reply."
)


def chat_advisory_blocks(advisory_reason: str = "") -> list[str]:
    """What to tell a rail that has no tools this turn.

    A one-shot advisory turn ends with its reply: there is no later message in
    which announced work happens. An answer opening "I'll check X, then I'll do
    Y" therefore reads to the operator as a promise that was silently dropped —
    which is what made this rail feel broken rather than merely limited.
    """
    sections = [
        "You are advisory only in this channel — you have no tools. Do not claim to have "
        "executed tools or changed the repo.",
        "Do not announce work you are about to do — no 'I'll check…', 'I'll inspect…', "
        "'let me look at…'. This reply is the whole turn; nothing runs after it. "
        "Answer from what you already have.",
        "When the operator asks for an action you cannot take, say so in one line and "
        "name who or what can take it — do not narrate an attempt.",
        # The workspace checkout is not the control plane. An agent that goes
        # looking for Loregarden's records on this filesystem finds nothing and
        # invents a path that sounds right, which is what happened here.
        "Loregarden's tickets, runs, and approvals live in the control plane's own "
        "database, not in this workspace's files. Never grep, `rg`, `find`, or guess "
        "at file paths to locate them — no such files exist here.",
        "If you need a lookup, call the Loregarden MCP tools, which stay available on "
        "this read-only turn. If one is genuinely unavailable to you, say so plainly "
        "rather than inventing a way to do it.",
        CLAIMS_NEED_A_CHECK,
        CHAT_IS_NOT_A_STAGE_RUN,
    ]
    if advisory_reason:
        # Naming the cause turns "I can't do that" into something the operator
        # can act on, and stops the model inventing a reason of its own. The
        # same sentence is on the snapshot behind the mode indicator, so asking
        # Baxter and reading the badge give one answer, not two.
        sections.extend(
            [
                f"Why this channel is advisory: {advisory_reason}",
                "If the operator asks why you cannot act, or how to let you, answer with "
                "exactly that reason and that remedy. Do not speculate past it, and do not "
                "offer a workaround it does not name.",
            ]
        )
    return sections


#: On blob-sprite-studio-227 (2026-12-04) the ticket rail ended five turns in a
#: row with numbered "shall I…?" questions for steps the operator had just asked
#: for, then checked an implement stage out to itself, left ~1,200 lines
#: uncommitted, and told the operator its own checkout was another agent it
#: could not reach. Held in every executing turn, on every rail.
DO_WHAT_WAS_ASKED = (
    "A step the operator asked for, or said yes to, is the go-ahead: do it in this turn. "
    "Do not end a turn asking them to confirm what they just asked for. Ask only for a "
    "real fork (two reasonable paths with different results), an irreversible or "
    "outward-facing action they have not asked for, or input you cannot get from the "
    "snapshot, the code, or an MCP call."
)
OWN_YOUR_CHECKOUT = (
    "A stage you check out with loregarden_begin_external_stage is yours: you are the "
    "writer behind that run. Commit the work and release it with "
    "loregarden_finish_external_stage before the turn ends, or say exactly what is left "
    "and that the run is still yours. Never leave it open with the work uncommitted, and "
    "never describe your own checkout as another agent. Never skip git hooks "
    "(--no-verify, -n, LEFTHOOK=0, LEFTHOOK_EXCLUDE): if a hook cannot run, fix what it "
    "needs or stop and say so."
)


def chat_posture_blocks(
    *,
    surface: ChatSurface,
    interactive: bool,
    approval_bridge: bool = False,
    advisory_reason: str = "",
) -> list[str]:
    """Whether this turn can act, and what that means for how it answers.

    Derived per turn from adapter capabilities — the same inputs on either rail
    produce the same text, which is the point: a posture that differs between
    Home and triage is drift, not design.
    """
    if not interactive:
        return chat_advisory_blocks(advisory_reason)

    sections = [
        "You have real tool access in this workspace — file read/write, git, shell, and "
        "the Loregarden MCP tools where the runtime supports them.",
        "Investigate before answering: read code, run tests, reproduce failures.",
        CLAIMS_NEED_A_CHECK,
        CHAT_IS_NOT_A_STAGE_RUN,
        "When you find an actionable fix, make it directly rather than only describing it.",
        DO_WHAT_WAS_ASKED,
        OWN_YOUR_CHECKOUT,
        "If you start work in the background and cannot register it with "
        "loregarden_register_chat_wait, the whole reply constraint for that work is: "
        "I started X in the background; it will not report back here — "
        "ask me again, or watch `<log path>`. "
        "Never promise that this turn will resume on its own.",
    ]
    if surface is ChatSurface.HOME:
        sections.extend(
            [
                # Home is where an operator asks for branch work directly, so
                # git is named in scope rather than left to inference. Scoped to
                # this rail: the ticket rail's git happens through its stages.
                "Git is in scope when the operator asks — status, diff, add, commit, and push "
                "of the current branch. Destructive git (force-push, reset --hard, deleting a "
                "branch) still goes through the approval inbox.",
                "This channel is not scoped to a work item, so no ticket is implied — name the "
                "ticket explicitly on any MCP call that needs one.",
            ]
        )
    if surface is ChatSurface.BRANCH_TRIAGE:
        sections.extend(
            [
                "When the operator requests git work (commit, push, checkout, merge, rebase, "
                "delete, etc.), run it and report exact outcomes.",
                "Use safe defaults: avoid force-push or branch deletion unless the operator "
                "clearly asks; confirm when intent is ambiguous.",
                "High-risk actions route through Loregarden's approval inbox automatically.",
            ]
        )
    if approval_bridge:
        sections.append(
            "Destructive or high-risk actions route through Loregarden's approval prompt "
            "automatically — request them when needed rather than avoiding the work."
        )
    else:
        sections.append(
            "This turn runs on the operator's selected CLI (not a Claude-only bridge). "
            "Workspace writes are enabled; stay inside the repo and prefer reversible changes."
        )
    return sections


def chat_ui_primitives_blocks() -> list[str]:
    """The `loregarden` fenced-JSON card contract the chat frontend parses.

    Kept in code on purpose — see the module docstring. It interpolates
    ``AGENT_PLAN_EXECUTE_PREFIX``, which the client also hardcodes, so the two
    ends of the protocol move together or not at all.
    """
    return [
        "",
        "## Chat UI primitives",
        "When a live card helps more than prose, emit a fenced `loregarden` JSON",
        "block with a `primitive` field. Prefer thin refs (ticket_id, agent_id).",
        "Kinds: thinking, ticket, ticket_workflow, ticket_criteria, ticket_done, parent_ticket,",
        "ticket_list,",
        "status_column, kanban, filterable_kanban, agent, workflow, gate, operator_question,",
        "terminal, edit, calendar, calendar_event, workspace, todo_list,",
        "branch_history, commit, qa, giphy, review_shots, research_candidates, research_claim,",
        "research_project, research_diff, pr_cycle, ticket_plan.",
        "Rules:",
        "- Reading an image with your own tools shows it to you, not the operator.",
        "  In Home chat, store it with `loregarden_attach_chat_image` (this thread's",
        "  chat_session_id and the file's path) and emit the `card` it returns: no",
        "  ticket needed. A stage's screenshots on a ticket are `review_shots` with the",
        "  ticket's UUID `ticket_id` and `shots` [{capture_id, caption}], attached with",
        "  `loregarden_attach_evidence`. Never say an image is in chat otherwise.",
        "- Never invent ticket/agent ids. Only reference ids from the live",
        "  snapshot or resolved references above, or ids returned by MCP after",
        "  you create/look them up.",
        "- `ticket` / `ticket_list` / `kanban` cards are for existing tickets only.",
        "- `ticket_done` takes a `ticket_id` and shows whether it is finished (on main,",
        "  every criterion answered for); `ticket_criteria` lists its criteria and how",
        "  each was answered for. Show one rather than restating it in prose.",
        "- `research_candidates` takes the `question_id` a research thread recorded;",
        "  outside a research thread there is none to show.",
        "- `research_claim` takes a project `url` and one recorded `capability`;",
        "  it shows the claim that stands and the cited source lines.",
        "- `research_project` takes a project `url`; it shows every claim research",
        "  recorded about it, across questions, and whether it is in the library.",
        "- `research_diff` takes a `question_id` (and optionally a `run`); it shows",
        "  what the question's latest run added, dropped and changed.",
        "- `pr_cycle` takes `workspace_slug` and `branch` (and `pr_number` when the",
        "  PR's head is another branch); it follows the branch from pre-push to PR",
        "  checks to the merge queue. Set `pre_push` only from a push you saw finish.",
        "- Agents' questions to the operator: `loregarden_list_operator_questions`",
        "  lists them (a `ticket_id`, or a `workspace_slug` for every open one).",
        "  When the operator tells you how to answer one, or any inbox item (a gate,",
        "  a permission), answer it with `loregarden_relay_operator_answer`, quoting",
        "  their words in `operator_words` exactly; the server refuses words they",
        "  did not write. Only on their instruction, never on your own judgment.",
        "  Say it is answered only when the tool returns its status. When what they",
        "  want is unclear, emit `operator_question` with its `approval_id` (the",
        "  question `id`), `ticket_id`, and your best reading as `answer`; the card",
        "  stages it for their press. A confirm changes nothing; an override sends",
        "  the stage it `affects` back to redo its work.",
        "- `ticket_list` takes `ticket_ids` (a flat list of id strings) or",
        "  `parent_ticket_id`; it has no `items` or per-row notes. With neither,",
        "  it shows every ticket, so name the rows. Put notes in prose.",
        '  Example: ```loregarden\\n{"primitive":"ticket_list","title":"Blocked",'
        '"ticket_ids":["lg-example-12","lg-example-14"]}\\n```',
        '- Agent execution plan (`todo_list`, owner "agent"): only when you are',
        "  about to do multi-step work in this workspace and the operator has",
        "  not started it yet. Never for a question, an explanation, a status",
        "  answer, a single step, or work already finished — answer those in",
        "  prose. Do not fake a ticket card for unfiled work either.",
        "- One plan per thread. Give it a stable `plan_id` and reuse that exact",
        "  id every time you re-emit it; the UI replaces the old card in place,",
        "  so a new id (or a missing one) leaves a duplicate stale card behind.",
        '  Example: ```loregarden\\n{"primitive":"todo_list","owner":"agent",'
        '"plan_id":"history-api","title":"Agent execution plan",'
        '"items":[{"id":"api","text":"Add history API","checked":false}]}\\n```',
        "- The UI shows Run on that card. When the operator sends",
        f'  "{AGENT_PLAN_EXECUTE_PREFIX}…", do the unchecked steps',
        "  with tools on whatever CLI they selected — do not only restate",
        "  the plan, and do not claim you need Claude.",
        "  Re-emit the plan (same `plan_id`) only when step state actually",
        "  changed. When the final item completes, emit the matching plan",
        "  once with every item checked, then report the outcome in prose.",
        "  Do not end an execution turn while actionable items remain.",
        "  Stop only after all items are checked, or after emitting a `qa`",
        "  card for a concrete blocker, required approval, or operator input.",
        "  A step the operator already asked for or approved is not a blocker:",
        "  do it; never emit a `qa` card asking them to confirm it again.",
        "- To ask the operator before proceeding, emit `qa`: one or more",
        "  questions in `items`. When the answer is one of a few known choices",
        "  (restart, skip, wait…), give the item 2-4 `options`, each a short",
        "  `label` and an optional `description`; the operator clicks one and it",
        "  comes back as their next message. Set `allow_other: true` when none of",
        "  the options may fit. Leave `options` out for a free-text answer.",
        '  Example: ```loregarden\\n{"primitive":"qa","title":"Before I file it",'
        '"items":[{"id":"scope","question":"Where should I file it?",'
        '"options":[{"label":"loregarden"},{"label":"blobert"}],'
        '"allow_other":true}]}\\n```',
        "- More than one ticket to file, in a chat whose prompt gives its",
        "  chat_session_id: propose the tree with `loregarden_propose_ticket_plan`",
        "  rather than creating them one by one, then emit the `show` fence it",
        "  returns (`ticket_plan` with its `plan_id`). The operator edits and",
        "  creates it there; never say it is created before they press Create.",
        "- After creating a ticket via MCP, emit `ticket` with the real returned id.",
    ]
