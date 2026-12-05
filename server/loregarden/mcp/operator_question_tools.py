"""The operator-question tools' names and descriptions; their schemas come from
the operation's args model (`services/operations/operator_questions.py`)."""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool

OPERATOR_QUESTION_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.ASK_OPERATOR,
        "description": (
            "Ask the operator a question you would otherwise settle by assumption, and keep "
            "working on the default you name. Use it for every 'would have asked' in place of "
            "a checkpoint entry. The question goes to the inbox; a confirm closes it, an "
            "override sends the `affects` stage back with the operator's answer bound in its "
            "prompt. It stops the stage instead (blocking=true in the reply) when you ask it "
            "to, when confidence is 'low', when the default is 'irreversible', or when "
            "`affects` is an earlier stage that settles criteria, scope or tests; then report "
            "the stage blocked with blocked_kind 'decision'. The gate waits for any question "
            "below 'high' confidence to be answered. Stage runs only: from a chat turn, ask in your "
            "reply."
        ),
    },
    {
        "name": McpTool.LIST_OPERATOR_QUESTIONS,
        "description": (
            "The questions agents have asked the operator on a ticket: each one's default, "
            "confidence, the stage it affects, and whether it holds the gate; with "
            "include_settled, the answers too. With no ticket_id and a workspace_slug, every "
            "open question across that workspace. When the operator tells you how to answer one, "
            "answer it with loregarden_relay_operator_answer, quoting their words."
        ),
    },
    {
        "name": McpTool.RELAY_OPERATOR_ANSWER,
        "description": (
            "Answer an inbox item for the operator when they have told you to: an agent's "
            "question, a gate, a rework pause or a permission. Only on their instruction, never "
            "on your own judgment, and never from a pipeline stage. Pass their own words in "
            "operator_words, quoted exactly; they are kept on the answer. From a Loregarden "
            "chat the words must appear in one of their messages since the item was raised, or "
            "the answer is refused; if they said it elsewhere, pass source='outside_loregarden'. "
            "For a question, map its text to the option they chose (word for word) or to their "
            "own answer in `answers`, and put any reason in response_text."
        ),
    },
]
