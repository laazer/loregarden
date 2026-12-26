"""Baxter's reasoning, delivered while he is still reasoning.

Every chat surface used to show one static line — "Baxter is looking…" — for
the whole of a turn that can run for minutes across a dozen tool calls. The CLI
was already telling us what it was doing; nothing was listening on the chat
path, because the only sink the permission bridge knew about writes a
ticket-scoped log artifact and a Home chat turn has no ticket.

This module is that listener. It reads the same stream-json the bridge reads,
keeps the reasoning and tool activity, and pushes both two ways:

* to ``chat_turn_thinking``, the durable copy a late or reloaded reader starts
  from;
* to the event hub, so an open panel sees each chunk as it lands rather than at
  the next poll.

When the turn settles, ``finish_chat_turn_thinking`` hands the transcript back
so it can be folded into the message as a collapsed thinking part — the
reasoning stays with the answer it produced instead of vanishing with the run.

The reply text rides alongside, in its own field. It is deliberately never
folded into the message — the settled message *is* the reply — but it has to
stream, because a read-only turn emits an empty thinking block and the reply is
then the only thing that moves. Without it those surfaces would show a live
panel with nothing in it.

The reply is also where an executing plan reports progress. Baxter re-emits its
`todo_list` card between tool calls as steps complete, but the CLI's settled
`result` is only its *final* message, so those re-emissions never reach the
stored reply. Each frame therefore carries the newest copy of every agent plan
seen in the reply so far, and settling folds the newest copy into the message
when the final reply did not re-emit it, so a plan's progress survives the turn
that made it, including one a restart killed.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from loregarden.core.json_payload import as_list, parse_object
from loregarden.db.session import engine
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BranchTriageMessage,
    ChatTurnThinking,
)
from loregarden.models.domain.chat_primitives import TextPart, ThinkingPart, TodoListPart
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from loregarden.services.chat_primitives.parser import parse_primitive_parts
from loregarden.services.event_hub import event_hub
from pydantic import BaseModel, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Cap on the retained transcript. Long enough to hold a real investigation,
#: short enough that a runaway loop cannot grow one row without bound. The tail
#: is what is kept: the last thing an agent thought explains where it is now.
MAX_THINKING_CHARS = 24_000

#: Cap on a single tool label, which can carry a whole command line.
MAX_ACTIVITY_CHARS = 160

#: How often an accumulating stream is written down and published. Token deltas
#: arrive far faster than anyone can read; at this rate the panel moves
#: continuously and the row is written a few times a second, not hundreds.
FLUSH_INTERVAL_SECONDS = 0.25


#: The title an agent plan takes when it carries none. Mirrors the client's
#: ``DEFAULT_AGENT_PLAN_TITLE``, which keys plans the same way.
DEFAULT_AGENT_PLAN_TITLE = "Agent execution plan"


def agent_plan_identity(part: TodoListPart) -> str:
    """The key that makes a re-emitted plan replace its earlier card.

    Mirrors ``agentPlanIdentity`` in the client: the agent's ``plan_id`` when it
    gave one, else the title, which is what the model varies least between turns.
    """
    plan_id = (part.plan_id or "").strip()
    if plan_id:
        return f"id:{plan_id.lower()}"
    title = (part.title or "").strip() or DEFAULT_AGENT_PLAN_TITLE
    return f"title:{title.lower()}"


def streamed_agent_plans(answer: str) -> list[TodoListPart]:
    """The newest copy of each agent plan in a streamed reply, in first-seen order."""
    latest: dict[str, TodoListPart] = {}
    for part in parse_primitive_parts(answer or ""):
        if part.primitive == "todo_list" and part.owner == "agent":
            latest[agent_plan_identity(part)] = part
    return list(latest.values())


@dataclass(frozen=True)
class SettledThinking:
    """What a finished turn's live row leaves for its message."""

    transcript: str = ""
    #: The newest copy of each agent plan the turn streamed.
    plans: tuple[TodoListPart, ...] = ()


def chat_turn_topic(turn_id: str) -> str:
    """The event-hub topic carrying one turn's reasoning."""
    return f"chat-turn:{turn_id}"


def _tool_label(name: str, tool_input: Any) -> str:
    """A tool call as one readable line: the name, plus what it is aimed at."""
    target = ""
    if isinstance(tool_input, dict):
        for key in ("file_path", "path", "pattern", "command", "url", "ticket_id", "query"):
            value = tool_input.get(key)
            if isinstance(value, str) and value.strip():
                target = value.strip().splitlines()[0]
                break
    label = f"{name} · {target}" if target else name
    return label[:MAX_ACTIVITY_CHARS]


class ChatTurnThinkingSink:
    """A ``RunStreamSink`` that turns one turn's stream-json into live thinking.

    Owns its own database sessions rather than borrowing the caller's: the
    service that started the turn is blocked inside the bridge for the whole
    run, and a session cannot be shared across that boundary.
    """

    def __init__(self, turn_id: str) -> None:
        self.turn_id = turn_id
        self._topic = chat_turn_topic(turn_id)
        self._content = ""
        self._answer = ""
        self._activity = ""
        self._seq = 0
        self._resume()
        self._pending = False
        self._last_flush = 0.0
        #: Once token deltas are seen, the completed ``assistant`` snapshot of
        #: the same blocks is ignored — otherwise every thought lands twice.
        self._saw_deltas = False

    def _resume(self) -> None:
        """Continue a turn that already streamed, rather than start it over.

        A plan execution re-runs the agent under the same turn id until the
        plan is complete. A fresh sink restarted ``seq`` at zero, and every
        reader drops a frame older than one it has shown, so the panel froze
        for the whole continuation, and the first attempt's plan progress was
        overwritten by an empty reply.
        """
        with Session(engine) as session:
            row = session.get(ChatTurnThinking, self.turn_id)
            if not row:
                return
            self._content = row.content
            self._answer = row.answer
            self._seq = row.seq

    # -- ingestion ---------------------------------------------------------

    def append_stream_line(self, raw_line: str) -> None:
        line = raw_line.strip()
        if not line:
            return
        try:
            payload = parse_object(line)
        except json.JSONDecodeError:  # silent-ok: a non-JSON stdout line carries no thinking
            return
        if payload is None:
            return
        self._ingest(payload)
        self._maybe_flush()

    def append(self, tag: str, text: str, *, force: bool = False) -> None:
        """Bridge-authored lines: what Loregarden decided, not what the agent did.

        The tool calls themselves come off the stream, where they carry their
        arguments; the bridge's version is name-only and would double every
        step. What it knows and the stream does not is when a call was refused,
        and when a human steered the run — both change what happens next, so
        both belong in the transcript.
        """
        if tag == "STEER":
            self._add_event(f"Steered: {text}")
        elif tag == "TOOL" and text.startswith("Denied"):
            self._add_event(text)
        else:
            return
        self._maybe_flush(force=True)

    def set_live(self, text: str) -> None:
        """Ignored: the activity line here is derived from the stream itself.

        The bridge's version of it is a fixed "Agent running…", which would
        overwrite the tool name the operator actually wants to see.
        """

    def touch(self) -> None:
        self._maybe_flush()

    def close(self) -> None:
        """Final write, so the last chunk is not lost to the flush interval."""
        self._maybe_flush(force=True)

    # -- stream-json -------------------------------------------------------

    def _ingest(self, payload: dict[str, Any]) -> None:
        kind = payload.get("type")
        # `--include-partial-messages` wraps raw Anthropic events in an envelope.
        if kind == "stream_event":
            inner = payload.get("event")
            if isinstance(inner, dict):
                self._ingest_partial(inner)
            return
        if kind in {"content_block_start", "content_block_delta", "content_block_stop"}:
            self._ingest_partial(payload)
            return
        if kind == "assistant":
            self._ingest_assistant(payload.get("message") or {})
            return
        # Cursor's `--stream-partial-output` emits token deltas as its own
        # top-level `thinking` events rather than Anthropic content blocks.
        if kind == "thinking":
            if (payload.get("subtype") or "") == "completed":
                self._set_activity("")
                return
            text = payload.get("text")
            if isinstance(text, str) and text:
                self._saw_deltas = True
                self._add_text(text)
                self._set_activity("Thinking")
            return
        if kind == "item.completed":
            self._ingest_codex_item(payload.get("item") or {})
            return
        if kind == "result":
            self._set_activity("")

    def _ingest_codex_item(self, item: dict[str, Any]) -> None:
        """Make each completed Codex commentary/final message visible live.

        Codex emits both as ``agent_message`` items. Each message is a fresh
        user-facing update, not a delta, so the newest replaces the previous
        one. The reply extractor applies the same rule when the turn settles.
        """
        if item.get("type") != "agent_message":
            return
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():  # py-org: allow-isinstance
            return
        self._answer = text
        self._trim()
        self._pending = True
        self._set_activity("Writing the reply")

    def _ingest_partial(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "content_block_start":
            block = event.get("content_block") or {}
            block_type = str(block.get("type") or "")
            if block_type == "thinking":
                self._saw_deltas = True
                self._set_activity("Thinking")
            elif block_type == "tool_use":
                # Name only, and no arguments yet — they arrive as their own
                # deltas. The completed message carries both, so the step is
                # written from there; this just moves the header along.
                self._saw_deltas = True
                self._set_activity(str(block.get("name") or "Working"))
            elif block_type == "text":
                # Each text block is its own paragraph. Text written after a
                # tool call is a new block; appended bare, "fixes." and "Now
                # the fix." stream as "fixes.Now the fix."
                if self._answer and not self._answer.endswith("\n\n"):
                    self._answer = self._answer.rstrip("\n") + "\n\n"
                self._set_activity("Writing the reply")
            return

        if kind == "content_block_delta":
            delta = event.get("delta") or {}
            thinking = delta.get("thinking")
            if isinstance(thinking, str) and thinking:
                self._saw_deltas = True
                self._add_text(thinking)
            elif delta.get("type") == "text_delta":
                self._saw_deltas = True
                text = delta.get("text")
                if isinstance(text, str) and text:
                    self._answer += text
                    self._trim()
                    self._pending = True
                self._set_activity("Writing the reply")

    def _ingest_assistant(self, message: dict[str, Any]) -> None:
        """A completed assistant message.

        Tool calls are always taken from here — this is the first event that
        has their arguments, and "Read" says much less than "Read · runner.py".

        Reasoning is taken from here only when no deltas have been seen. With
        partial messages on, this event repeats text already streamed; with
        them off (an older CLI, or a turn that did not ask for them) it is the
        only source there is.
        """
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "tool_use":
                self._add_event(_tool_label(str(block.get("name") or "tool"), block.get("input")))
            elif self._saw_deltas:
                continue
            elif block_type == "thinking":
                thinking = block.get("thinking")
                if isinstance(thinking, str) and thinking:
                    self._add_text(thinking)
                    self._set_activity("Thinking")
            elif block_type == "text":
                text = block.get("text")
                if isinstance(text, str) and text:
                    self._answer = text
                    self._pending = True
                self._set_activity("Writing the reply")

    # -- accumulation ------------------------------------------------------

    def _add_text(self, text: str) -> None:
        self._content += text
        self._trim()
        self._pending = True

    def _add_event(self, label: str) -> None:
        """A tool call, marked so the client can render it as a step, not prose."""
        clean = " ".join(label.split())[:MAX_ACTIVITY_CHARS]
        if not clean:
            return
        if not self._content:
            prefix = ""
        elif self._content.endswith("\n"):
            prefix = "\n"
        else:
            prefix = "\n\n"
        self._content += f"{prefix}· {clean}\n"
        self._trim()
        self._activity = clean
        self._pending = True

    def _set_activity(self, activity: str) -> None:
        if activity == self._activity:
            return
        self._activity = activity
        self._pending = True

    def _trim(self) -> None:
        if len(self._content) > MAX_THINKING_CHARS:
            self._content = "…" + self._content[-MAX_THINKING_CHARS:]
        if len(self._answer) > MAX_THINKING_CHARS:
            self._answer = self._answer[-MAX_THINKING_CHARS:]

    # -- delivery ----------------------------------------------------------

    def _maybe_flush(self, *, force: bool = False) -> None:
        if not self._pending:
            return
        if force or time.time() - self._last_flush >= FLUSH_INTERVAL_SECONDS:
            self._flush()

    def _flush(self) -> None:
        self._pending = False
        self._last_flush = time.time()
        self._seq += 1
        payload = {
            "turn_id": self.turn_id,
            "content": self._content,
            "answer": self._answer,
            "activity": self._activity,
            "seq": self._seq,
            "plans": [plan.model_dump() for plan in streamed_agent_plans(self._answer)],
        }
        try:
            self._persist(payload)
        except Exception:  # noqa: BLE001 - a thinking panel is an aid, never the work
            # A failed write must not take down the turn that produced the text,
            # but it is a real defect and must be visible in the logs.
            logger.warning("Failed to persist thinking for turn %s", self.turn_id, exc_info=True)
        event_hub.publish(self._topic, {"type": "chat_thinking", "data": payload})

    def _persist(self, payload: dict[str, Any]) -> None:
        with Session(engine) as session:
            row = session.get(ChatTurnThinking, self.turn_id)
            if not row:
                row = ChatTurnThinking(turn_id=self.turn_id)
            row.content = payload["content"]
            row.answer = payload["answer"]
            row.activity = payload["activity"]
            row.seq = payload["seq"]
            row.updated_at = datetime.now(timezone.utc)
            session.add(row)
            session.commit()


def read_chat_turn_thinking(session: Session, turn_id: str) -> dict[str, Any]:
    """The turn's reasoning so far, or an empty frame if it has produced none."""
    row = session.get(ChatTurnThinking, turn_id)
    if not row:
        return {
            "turn_id": turn_id,
            "content": "",
            "answer": "",
            "activity": "",
            "seq": 0,
            "plans": [],
        }
    return {
        "turn_id": row.turn_id,
        "content": row.content,
        "answer": row.answer,
        "activity": row.activity,
        "seq": row.seq,
        "plans": [plan.model_dump() for plan in streamed_agent_plans(row.answer)],
    }


def finish_chat_turn_thinking(session: Session, turn_id: str) -> SettledThinking:
    """Take the turn's transcript and streamed plans, and drop the live row.

    Called as the turn settles, on the failure path as well as the success one:
    what an agent was doing when it died is the most useful thing it produced.
    """
    if not turn_id:
        return SettledThinking()
    row = session.get(ChatTurnThinking, turn_id)
    if not row:
        return SettledThinking()
    settled = SettledThinking(
        transcript=row.content.strip(),
        plans=tuple(streamed_agent_plans(row.answer)),
    )
    session.delete(row)
    session.commit()
    event_hub.publish(chat_turn_topic(turn_id), {"type": "chat_thinking_done", "data": {}})
    return settled


def with_thinking_part(parts_json: str, thinking: SettledThinking, *, content: str) -> str:
    """Fold a settled turn's reasoning and plan progress into its message's parts.

    Reasoning goes first rather than last because the parts render in order and
    reasoning that reads after the conclusion it produced is backwards.
    Collapsed, because the conclusion is what the operator came for.

    A plan the turn streamed but its final reply did not re-emit is appended, so
    its card shows the steps that were checked off. One the final reply did
    re-emit is left alone: that copy is the newest. ``content`` becomes a text
    part when the parts held none, because a message with a card and no text
    part renders without its prose (a failed turn's parts start empty).
    """
    text = thinking.transcript.strip()
    if not text and not thinking.plans:
        return parts_json
    try:
        parts = as_list(json.loads(parts_json or "[]")) or []
    except json.JSONDecodeError:
        # Dropping unreadable parts loses rendered content, not just formatting.
        logger.warning("Unreadable parts_json; rebuilding parts from the thinking text only")
        parts = []
    plans = _plans_missing_from(parts, thinking.plans)
    if plans and not any(_primitive(part) == "text" for part in parts) and content.strip():
        parts = [TextPart(content=content).model_dump(), *parts]
    leading = [ThinkingPart(content=text).model_dump()] if text else []
    return json.dumps([*leading, *parts, *(plan.model_dump() for plan in plans)])


class _StoredPart(BaseModel):
    """Just enough of a stored part to say what kind it is."""

    primitive: str = ""


def _primitive(part: Any) -> str:
    try:
        return _StoredPart.model_validate(part).primitive
    except ValidationError:
        # Not a part at all (the stored list held a bare value): no kind to match.
        logger.warning("Unreadable stored chat part while folding streamed plans")
        return ""


def _plans_missing_from(parts: list[Any], plans: tuple[TodoListPart, ...]) -> list[TodoListPart]:
    """The streamed plans whose identity the stored parts do not already carry."""
    present: set[str] = set()
    for part in parts:
        if _primitive(part) != "todo_list":
            continue
        try:
            stored = TodoListPart.model_validate(part)
        except ValidationError:
            # A malformed stored card cannot be matched; the streamed copy is
            # then appended beside it, which shows progress rather than hiding it.
            logger.warning("Unreadable todo_list part while folding streamed plans")
            continue
        if stored.owner == "agent":
            present.add(agent_plan_identity(stored))
    return [plan for plan in plans if agent_plan_identity(plan) not in present]


def clear_orphaned_chat_turn_thinking(session: Session) -> int:
    """Drop the rows of ended turns at startup. Returns how many rows went.

    Every settle path deletes its own row, and the surfaces settle the turns the
    process died in the middle of just before this, so what is left belongs to a
    turn nothing will settle, or to one the reapers spared. The spared turn's row
    stays: it is the record a turn picked up later is told from
    (`chat_turn_resume`).
    """
    unsettled: set[str] = set(
        session.exec(
            select(AgentRun.id).where(col(AgentRun.status).in_(UNFINISHED_RUN_STATUSES))
        ).all()
    )
    for table in (BaxterChatMessage, BranchTriageMessage):
        unsettled.update(session.exec(select(table.id).where(table.status == "pending")).all())
    orphaned = [
        row for row in session.exec(select(ChatTurnThinking)).all() if row.turn_id not in unsettled
    ]
    for row in orphaned:
        session.delete(row)
    if orphaned:
        session.commit()
    return len(orphaned)


class ReplyRow(Protocol):
    """An assistant message row a turn's reply is written onto."""

    id: str
    content: str
    parts_json: str


def write_turn_reply(session: Session, row: ReplyRow, *, content: str, parts_json: str) -> None:
    """Write a finished turn's reply onto ``row``, with its reasoning folded in, and commit.

    The caller sets ``row.status`` first, in its own surface's vocabulary.

    The turn's thinking is always taken, failure paths included: what the
    agent was working through when it died is the most useful thing a failed
    turn produced.
    """
    thinking = finish_chat_turn_thinking(session, row.id)
    row.content = content
    row.parts_json = with_thinking_part(parts_json, thinking, content=content)
    session.add(row)
    session.commit()
