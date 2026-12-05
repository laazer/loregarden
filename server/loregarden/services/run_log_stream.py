"""Persist run logs incrementally so the IDE logs tab updates during execution."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from typing import Any, Literal, get_args

from loregarden.core.terminal_text import safe_cut, strip_ansi
from loregarden.db.session import engine
from loregarden.dot_line import (
    CMD,
    ERR,
    FAIL,
    OK,
    OUT,
    RUN,
    SYS,
    THINK,
    TOOL,
    LogLine,
    clip,
    kv,
    kv_space,
    shell,
    size,
)
from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ArtifactKind,
    RunLogLine,
    RunStatus,
    Ticket,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.artifact_records import run_log_artifact_title
from loregarden.services.log_storage import (
    LOG_STORAGE_ROWS,
    read_log_lines,
    stored_as_rows,
)
from loregarden.services.sqlite_retry import sqlite_write_retry
from loregarden.services.tool_body import command_outcome, with_tool_output
from loregarden.services.tool_call_line import (
    TOOL_RESULT_BLOCK,
    tool_call_lines,
    tool_result_line,
)
from sqlmodel import Session, select


def _format_codex_stream_payload(msg_type: str, payload: dict[str, Any]) -> LogLine | None:
    """Format Codex ``exec --json`` events (thread/turn/item.*)."""
    if msg_type == "thread.started":
        thread_id = payload.get("thread_id") or ""
        if thread_id:
            return SYS / "codex thread" / thread_id
        return SYS / "codex thread started"
    if msg_type == "turn.started":
        return SYS / "codex turn started"
    if msg_type == "turn.completed":
        usage = payload.get("usage") or {}
        if isinstance(usage, dict) and usage:
            return (
                SYS
                / "codex turn done"
                / kv_space(
                    in_=usage.get("input_tokens", "?"),
                    out=usage.get("output_tokens", "?"),
                )
            )
        return SYS / "codex turn done"
    if msg_type not in {"item.started", "item.completed"}:
        return None

    item = payload.get("item") or {}
    if not isinstance(item, dict):
        return SYS / msg_type
    item_type = str(item.get("type") or "item")
    if item_type == "agent_message":
        return OUT.maybe(item.get("text"))
    if item_type == "command_execution":
        command = str(item.get("command") or "").strip()
        status = str(item.get("status") or item.get("exit_code") or "").strip()
        if msg_type == "item.started":
            return TOOL / shell(command)
        return with_tool_output(
            TOOL / shell(command) / status,
            command=command,
            output=item.get("aggregated_output"),
            outcome=command_outcome(status),
        )
    return TOOL / item_type


# OpenCode's own event names, so a payload is routed to its formatter rather than
# falling through to the Claude/Cursor shapes that share none of its field names.
# A `Literal` and not an enum: this vocabulary belongs to the OpenCode CLI, and an
# enum here would imply Loregarden gets a say in when it changes.
OpencodeEvent = Literal["step_start", "step_finish", "tool_use", "text"]

_OPENCODE_EVENT_TYPES = frozenset(get_args(OpencodeEvent))

#: The CLIs' own names for a tool exchange — as an event type, and as a content
#: block inside a `user` message. Named here for the same reason `OpencodeEvent`
#: is a `Literal`: the vocabulary is the adapter's, and an enum would imply
#: Loregarden gets a say in when it changes.
#: `TOOL_RESULT_BLOCK` is re-exported from `tool_call_line`, which owns both halves of the
#: exchange: the call line and the result line are written from the same vocabulary.
TOOL_USE_BLOCK = "tool_use"  # py-org: allow-string - adapter vocabulary
TOOL_CALL_EVENT = "tool_call"  # py-org: allow-string - adapter vocabulary
_TOOL_EXCHANGE_EVENTS = frozenset({TOOL_USE_BLOCK, TOOL_RESULT_BLOCK})
#: Every event that ends a partial-output message. Built once: `append_stream_line`
#: tests it against every line of the stream.
_TOOL_TURN_EVENTS = _TOOL_EXCHANGE_EVENTS | {TOOL_CALL_EVENT}

#: Cursor's flag for token-by-token output. Each delta arrives as its own event, so a
#: streamer must know the flag was given to coalesce them; one that does not writes a
#: log line per word. The executor reads it off the argv it launches, and a run
#: re-supervised after a restart off the command stored from that same argv.
PARTIAL_OUTPUT_FLAG = "--stream-partial-output"  # py-org: allow-string - Cursor CLI flag


def streams_partial_output(argv: Iterable[str]) -> bool:
    """Whether an agent launched with ``argv`` streams token deltas."""
    return PARTIAL_OUTPUT_FLAG in argv


def _format_opencode_stream_payload(
    msg_type: OpencodeEvent, payload: dict[str, Any]
) -> LogLine | None:
    """Format OpenCode ``run --format json`` events.

    Every event carries its real content in ``part``, so the generic fallbacks at
    the end of ``format_stream_payload`` — which read a top-level ``text`` or
    ``tool_name`` — see an empty envelope and drop the whole turn from the log.
    """
    part = payload.get("part") or {}
    if not isinstance(part, dict):  # py-org: allow-isinstance - third-party CLI payload
        return None
    if msg_type == "text":
        return OUT.maybe(part.get("text"))
    if msg_type == "tool_use":  # py-org: allow-string - OpenCode's event name, not ours
        return TOOL / clip(str(part.get("tool") or "tool"), 200)
    if msg_type == "step_finish":
        tokens = part.get("tokens") or {}
        if isinstance(tokens, dict) and tokens:  # py-org: allow-isinstance - third-party payload
            return (
                SYS
                / "opencode step done"
                / kv_space(in_=tokens.get("input", "?"), out=tokens.get("output", "?"))
            )
        return SYS / "opencode step done"
    return None


def _format_user_event(payload: dict[str, Any]) -> LogLine | None:
    """A `user` event is what went *into* the agent, not what came out of it.

    Its `message` is a dict, and the generic fallback below used to `str()` it,
    writing Python reprs — `{'role': 'user', 'content': [{...}]}` — into the
    log under OUT as though the agent had said them. Measured over 300 run
    logs, that was 1.6M characters, a third of the whole corpus, in the one
    shape no reader can parse.

    What survives is what the operator cannot get elsewhere: a tool's result,
    because the Claude adapter logs no body for a tool call. The opening prompt
    is the run's input, reconstructible from the ticket and the stage, so it is
    recorded by size rather than stored again.

    The result line itself — including whether the call failed, which this
    function used to drop — is `tool_call_line.tool_result_line`.
    """
    message = payload.get("message") or {}
    content = message.get("content")
    if isinstance(content, str):  # py-org: allow-isinstance - third-party CLI payload
        return SYS / "prompt" / size(len(content))
    if not isinstance(content, list):  # py-org: allow-isinstance - third-party CLI payload
        return None
    result = tool_result_line(content)
    if result is not None:
        return result
    prompt_chars = 0
    for block in content:
        if not isinstance(block, dict):  # py-org: allow-isinstance - third-party CLI payload
            continue
        if block.get("type") != TOOL_RESULT_BLOCK and block.get("text"):
            prompt_chars += len(str(block["text"]))
    if prompt_chars:
        return SYS / "prompt" / size(prompt_chars)
    return None


def _untyped_stream_payload(payload: dict[str, Any]) -> LogLine | None:
    """Last resort for an event no adapter's formatter claimed.

    Also the tail of the Claude/Cursor shapes: an `assistant` event carrying no
    text, or a `result` whose payload is neither string nor object, historically
    fell through to exactly this, and a stream nobody has characterised is worth
    more in the log verbatim than dropped.

    Verbatim means *text*, though. A structured envelope reaching `str()` here
    is what produced the Python reprs; an event whose payload is a container
    has not been characterised, and its repr is not a reading of it.
    """
    text = payload.get("text") or payload.get("message")
    if isinstance(text, (dict, list)):  # py-org: allow-isinstance - third-party CLI payload
        return None
    return OUT.maybe(text)


def _format_assistant_message(payload: dict[str, Any]) -> LogLine | None:
    """A Claude `assistant` message's answer, or its reasoning when it has none.

    The two used to share the OUT tag, which made them indistinguishable to
    every reader: `cli_output` treats OUT as the agent's reply, so reasoning
    arriving under it became part of the answer the operator was shown.
    """
    message = payload.get("message") or {}
    text_parts: list[str] = []
    thinking_parts: list[str] = []
    for block in message.get("content") or []:
        if isinstance(block, dict):  # py-org: allow-isinstance - third-party CLI payload
            if block.get("text"):
                text_parts.append(str(block["text"]))
            elif block.get("thinking"):
                thinking_parts.append(str(block["thinking"]))
    if text_parts:
        return OUT / " ".join(text_parts)
    if thinking_parts:
        return THINK / " ".join(thinking_parts)
    calls = tool_call_lines(message.get("content"))
    if calls:
        return calls[0]
    return _untyped_stream_payload(payload)


def _format_result_event(payload: dict[str, Any]) -> LogLine | None:
    """A terminal `result`, whose payload is a bare string on some CLIs and an
    object on others."""
    result = payload.get("result")
    if isinstance(result, str):  # py-org: allow-isinstance - third-party CLI payload
        return OUT.maybe(result)
    if isinstance(result, dict):  # py-org: allow-isinstance - third-party CLI payload
        return OUT.maybe(result.get("text") or result.get("output"))
    return _untyped_stream_payload(payload)


def _format_system_event(payload: dict[str, Any]) -> LogLine | None:
    """Only the init frame names a model worth a line; the rest is noise."""
    if (payload.get("subtype") or "") != "init":
        return None
    model = payload.get("model") or payload.get("permissionMode")
    return SYS / "session init" / model if model else None


def _format_content_block_delta(payload: dict[str, Any]) -> LogLine | None:
    delta = payload.get("delta") or {}
    if delta.get("text"):
        return OUT.maybe(delta["text"])
    return THINK.maybe(delta.get("thinking"))


# The Claude/Cursor stream-json shapes, each keyed by its own event name. A table
# rather than a chain: the shapes share no fields, so there is nothing for a
# chain's fallthrough to express.
_ASSISTANT_FORMATTERS: dict[str, Callable[[dict[str, Any]], LogLine | None]] = {
    "assistant": _format_assistant_message,
    "content_block_delta": _format_content_block_delta,
    "result": _format_result_event,
    "system": _format_system_event,
    "user": _format_user_event,
}

# Event types whose answer is "log nothing", as opposed to "not my shape".
# Cursor's stream-partial-output emits token deltas as `thinking`; those are
# coalesced by RunLogStreamer.append_stream_line, so a finished OUT line here
# would duplicate them.
_SILENT_EVENT_TYPES = frozenset({"thinking"})


def format_stream_payload(payload: dict[str, Any]) -> LogLine | None:
    """Extract a human-readable log line from Claude/Cursor/Codex/OpenCode stream events."""
    msg_type = payload.get("type", "")

    if msg_type in _SILENT_EVENT_TYPES:
        return None

    # OpenCode first: it reuses `text` and `tool_use` as envelope types, and both
    # would otherwise be read with Claude's field names and come out empty.
    # `sessionID` is the discriminator — no other adapter's events carry it.
    if msg_type in _OPENCODE_EVENT_TYPES and "sessionID" in payload:
        return _format_opencode_stream_payload(msg_type, payload)

    assistant_formatter = _ASSISTANT_FORMATTERS.get(msg_type)
    if assistant_formatter is not None:
        return assistant_formatter(payload)

    codex = _format_codex_stream_payload(msg_type, payload)
    if codex is not None or msg_type.startswith(("thread.", "turn.", "item.")):
        return codex

    if msg_type in _TOOL_EXCHANGE_EVENTS:
        name = payload.get("tool_name") or payload.get("name") or msg_type
        return TOOL / clip(name, 200)

    return _untyped_stream_payload(payload)


class RunLogStreamer:
    """Write/update a single live log artifact for an agent run."""

    #: Kept at 1000 deliberately. Reattachment resumes a run rather than
    #: replaying it, so the tail is what a new process needs; raising this would
    #: grow every log artifact for a post-mortem use case that `stdout` already
    #: serves on completion. Revisit when something actually needs the head.
    MAX_LINES = 1000
    MAX_LINE_CHARS = 32000
    MAX_LIVE_CHARS = 64000
    CHUNK_FLUSH_CHARS = 16000
    PARTIAL_FLUSH_CHARS = 500
    PARTIAL_SENTENCE_MIN_CHARS = 80
    #: The longest a line may sit in memory before it is written. Also the bound
    #: on what a killed process loses, and on how stale a reader in another
    #: process can be.
    PERSIST_INTERVAL_SECONDS = 0.4

    #: Rough ceiling on how many bytes a second this streamer rewrites.
    #:
    #: The log is one artifact row rewritten IN FULL on every flush, so the cost
    #: of a write grows with the run while the rate stayed fixed at 2.5/second.
    #: A 78-minute run persisted roughly 11,700 times, the later writes carrying
    #: tens of kilobytes each, and one of them lost a "database is locked" race
    #: and took the whole orchestration with it (lg-workflow-integrity-687).
    #:
    #: Scaling the interval by size keeps bytes-per-second roughly bounded. A
    #: small log is unaffected — at 75KB the computed interval is below the 0.4s
    #: floor — so early feedback, when a reader is actually watching, is exactly
    #: as responsive as before. It is the 300KB tail that slows down, and there
    #: nobody is reading each line as it lands.
    PERSIST_BYTES_PER_SECOND = 200_000

    def __init__(
        self,
        *,
        run_id: str,
        ticket_id: str,
        run_code: str,
        agent_id: str,
        skill_name: str,
        partial_output: bool = False,
    ) -> None:
        self.run_id = run_id
        self.ticket_id = ticket_id
        self.run_code = run_code
        self.agent_id = agent_id
        self.skill_name = skill_name
        self.partial_output = partial_output
        self.artifact_id: str | None = None
        self._lines: list[dict[str, str]] = []
        self._live = ""
        self._stream_buffer = ""
        # Which channel the buffer is accumulating. Reasoning and answer text
        # interleave in one stream, and a buffer that does not know which it is
        # holding writes one under the other's tag.
        self._stream_tag = OUT.name
        self._partial_output_text = ""
        self._partial_message_text = ""
        self._last_persist = 0.0
        #: Serialized size of the last write, so the interval can scale without
        #: re-serializing the log just to measure it.
        self._last_persist_bytes = 0
        #: Absolute sequence number of the last line written to `run_log_lines`.
        #: Lines are appended, so a flush writes only what is past this mark.
        self._persisted_seq = 0
        #: The artifact's ``(content_json, title)`` as last written or read back,
        #: so a flush with no new line and no changed tail can skip the write.
        self._persisted_artifact: tuple[str, str] | None = None
        #: How many lines the in-memory window has dropped off the front, so
        #: `seq` keeps counting from the run's start after MAX_LINES trimming.
        self._dropped_lines = 0
        #: Per-line row bookkeeping, index-aligned with `_lines`: the `seq` each
        #: line was written under (None until it is), and the text it was written
        #: with. `start()` rewrites an existing CMD line in place when a run is
        #: reattached, and an append-only store has to notice that and UPDATE the
        #: row — the old full-rewrite shape got in-place edits for free.
        self._line_seq: list[int | None] = []
        self._line_written: list[str] = []
        #: Bytes of this run's `.out` file that have been ingested. Set by the
        #: owner immediately after each `append_stream_line`, and written into
        #: the log artifact inside `_persist`'s own transaction — alongside the
        #: `RunLogLine` rows it points past. An offset that moved without its
        #: rows loses every line between them at the next restart; one that
        #: lagged them re-ingests. A byte offset rather than `_persisted_seq`
        #: because one raw stream line maps to 0..N formatted lines, so a
        #: sequence number cannot be converted back into a file position.
        self.tail_offset: int = 0

    def _persist_interval(self) -> float:
        """How long to wait before rewriting the log again.

        Never below the floor, so a short log behaves as it always did.
        """
        scaled = self._last_persist_bytes / self.PERSIST_BYTES_PER_SECOND
        return max(self.PERSIST_INTERVAL_SECONDS, scaled)

    def _timestamp(self) -> str:
        return datetime.now(timezone.utc).strftime("%H:%M:%S")

    def _hydrate(self) -> None:
        with Session(engine) as session:
            artifact = session.exec(
                select(Artifact).where(
                    Artifact.run_id == self.run_id,
                    Artifact.kind == ArtifactKind.LOG,
                )
            ).first()
            if not artifact:
                return
            self.artifact_id = artifact.id
            self._persisted_artifact = (artifact.content_json, artifact.title)
            content = json.loads(artifact.content_json or "{}")
            self._lines = list(read_log_lines(session, self.run_id, content))
            self._live = content.get("live") or ""
            # Absent on every artifact written before this key existed, which
            # means "nothing to tail" — no output file exists for such a run —
            # rather than "re-ingest from byte 0".
            self.tail_offset = int(content.get("tail_offset") or 0)
            self._stream_buffer = ""
            if stored_as_rows(content):
                # Resume the sequence where the rows end, so reattaching appends
                # rather than rewriting lines that are already durable.
                last = session.exec(
                    select(RunLogLine.seq)
                    .where(RunLogLine.run_id == self.run_id)
                    .order_by(RunLogLine.seq.desc())
                    .limit(1)
                ).first()
                self._persisted_seq = int(last or 0)
                self._dropped_lines = max(0, self._persisted_seq - len(self._lines))
                # The window read back is the tail of the sequence, so its seqs
                # run contiguously up to the last row. Recording them is what
                # lets an in-place edit find its row instead of appending a
                # duplicate.
                first_seq = self._persisted_seq - len(self._lines) + 1
                self._line_seq = [first_seq + i for i in range(len(self._lines))]
                self._line_written = [str(line.get("text") or "") for line in self._lines]
            else:
                # A pre-687 log: its lines are inline and have no rows behind
                # them. Treat them as unwritten so the first flush migrates this
                # run's window into `run_log_lines`.
                self._line_seq = [None] * len(self._lines)
                self._line_written = [""] * len(self._lines)

    def _append_chunks(self, tag: str, text: str, *, force: bool = False) -> None:
        # Tools colour their output for a terminal; stored and shown here, the
        # escape codes are noise (`[38;2;5;5;5m─`), and nothing reads the colour.
        text = strip_ansi(text).strip()
        if not text:
            return
        offset = 0
        while offset < len(text):
            chunk = text[offset : offset + self.MAX_LINE_CHARS]
            offset += self.MAX_LINE_CHARS
            self._lines.append({"time": self._timestamp(), "tag": tag, "text": chunk})
            self._line_seq.append(None)
            self._line_written.append("")
        if len(self._lines) > self.MAX_LINES:
            self._dropped_lines += len(self._lines) - self.MAX_LINES
            self._lines = self._lines[-self.MAX_LINES :]
            self._line_seq = self._line_seq[-self.MAX_LINES :]
            self._line_written = self._line_written[-self.MAX_LINES :]
        now = time.time()
        # Time alone decides, plus an explicit force. The tag allow-list that used
        # to sit here made durability depend on *what kind* of line arrived: a
        # burst of ordinary OUT inside the throttle window stayed in memory, so a
        # process that died lost it and a reader in another process could not see
        # it at all. Every tag now shares one bound, which is what makes the
        # unpersisted window a known quantity rather than a property of the
        # output. The throttle itself stays — it is the write-rate control.
        if force or now - self._last_persist >= self._persist_interval():
            self._persist()

    def _switch_channel(self, tag: str) -> None:
        """Close the buffer before its channel changes.

        Anything still buffered belongs to the channel that produced it, so it
        is written under the outgoing tag rather than the incoming one.
        """
        if tag == self._stream_tag:
            return
        self._flush_stream_buffer(force=True)
        self._stream_tag = tag

    def _prefer_stream_text(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        self._switch_channel(OUT.name)
        if len(text) >= len(self._stream_buffer):
            self._stream_buffer = text
        elif text and text not in self._stream_buffer:
            self._stream_buffer += text

    def _flush_stream_buffer(self, *, force: bool = False, keep_remainder: bool = False) -> None:
        text = self._stream_buffer.strip()
        if not text:
            return
        if keep_remainder and len(text) > self.CHUNK_FLUSH_CHARS:
            cut = safe_cut(text, self.CHUNK_FLUSH_CHARS)
            chunk = text[:cut]
            self._stream_buffer = text[cut:]
            self._append_chunks(self._stream_tag, chunk, force=force)
            return
        self._append_chunks(self._stream_tag, text, force=force)
        self._stream_buffer = ""

    def _maybe_chunk_flush(self, *, force: bool = False) -> None:
        if len(self._stream_buffer) >= self.CHUNK_FLUSH_CHARS:
            self._flush_stream_buffer(force=force, keep_remainder=True)

    def _append_partial_output(self, text: str) -> None:
        """Keep token deltas live, promoting only readable chunks to history."""
        self._stream_buffer += text
        stripped = self._stream_buffer.rstrip()
        sentence_complete = len(stripped) >= self.PARTIAL_SENTENCE_MIN_CHARS and stripped.endswith(
            (".", "!", "?", ":")
        )
        paragraph_complete = "\n\n" in self._stream_buffer
        if (
            sentence_complete
            or paragraph_complete
            or len(self._stream_buffer) >= self.PARTIAL_FLUSH_CHARS
        ):
            self._flush_stream_buffer(force=True)
            self.set_live("")
            return
        self.set_live(self._stream_buffer.lstrip())

    def _update_live_from_buffer(self) -> None:
        if not self._stream_buffer:
            return
        self.set_live(self._stream_buffer)

    def start(self, command: str = "") -> None:
        self._hydrate()
        has_run = any(line.get("tag") == "RUN" for line in self._lines)
        if not has_run:
            self.append_line(
                RUN / f"{self.agent_id} invoked" / kv("skill", self.skill_name or "—"),
                force=True,
            )
        cmd_updated = False
        if command:
            cmd_text = clip(command, 300)
            updated = False
            for line in self._lines:
                if line.get("tag") == "CMD":
                    if line["text"] != cmd_text:
                        line["text"] = cmd_text
                        cmd_updated = True
                    updated = True
                    break
            if not updated:
                self.append_line(CMD / cmd_text, force=True)
                cmd_updated = True
        if cmd_updated:
            self._persist()
        self.set_live("Agent running…")

    def append(self, tag: str, text: str, *, force: bool = False) -> None:
        self._append_chunks(tag, text, force=force)

    def append_line(self, line: LogLine, *, force: bool = False) -> None:
        self._append_chunks(line.tag, line.text, force=force)

    def _ingest_delta_text(self, text: str, *, tag: str = OUT.name) -> None:
        self._switch_channel(tag)
        if self.partial_output:
            self._append_partial_output(text)
            return
        self._stream_buffer += text
        self._maybe_chunk_flush()
        self._update_live_from_buffer()

    def _handle_thinking_event(self, payload: dict[str, Any]) -> None:
        # Thinking ends the assistant message it interleaves with, so the next
        # assistant snapshot is compared against a fresh accumulation.
        self._partial_message_text = ""
        if (payload.get("subtype") or "") == "completed":
            self._flush_stream_buffer(force=True)
            self.set_live("")
            return
        text = payload.get("text")
        if text:
            self._ingest_delta_text(str(text), tag=THINK.name)

    def _handle_assistant_event(self, payload: dict[str, Any]) -> None:
        message = payload.get("message") or {}
        parts: list[str] = []
        thinking: list[str] = []
        for block in message.get("content") or []:
            if isinstance(block, dict):
                if block.get("text"):
                    parts.append(str(block["text"]))
                elif block.get("thinking"):
                    thinking.append(str(block["thinking"]))
        if thinking:
            # Whole blocks, not deltas — nothing to accumulate, so they are
            # written straight out under their own tag.
            self._switch_channel(THINK.name)
            self.append_line(THINK / " ".join(thinking), force=True)
        if parts:
            self._append_assistant_text(parts)
        calls = tool_call_lines(message.get("content"))
        if calls:
            self._switch_channel(TOOL.name)
            for call in calls:
                self.append_line(call, force=True)

    def _append_assistant_text(self, parts: list[str]) -> None:
        self._switch_channel(OUT.name)
        if self.partial_output:
            chunk_text = "".join(parts)
            # Cursor closes a partial-output message by repeating it whole after
            # its token deltas; appending that replays the message.
            if chunk_text == self._partial_message_text:
                return
            self._partial_message_text += chunk_text
            self._partial_output_text += chunk_text
            self._append_partial_output(chunk_text)
            return
        self._prefer_stream_text(" ".join(parts))
        snapshot = self._stream_buffer
        self._flush_stream_buffer(force=True)
        self.set_live(snapshot)

    def _handle_result_event(self, payload: dict[str, Any]) -> None:
        result = payload.get("result")
        self._switch_channel(OUT.name)
        if self.partial_output and self._partial_output_text:
            if isinstance(result, str) and result.startswith(self._partial_output_text):
                self._stream_buffer += result[len(self._partial_output_text) :]
            self._flush_stream_buffer(force=True)
            self._partial_output_text = ""
            self._partial_message_text = ""
            self.set_live("")
            return
        if isinstance(result, str) and result.strip():
            self._prefer_stream_text(result.strip())
            self._flush_stream_buffer(force=True)
        elif isinstance(result, dict):
            text = result.get("text") or result.get("output")
            if text:
                self._prefer_stream_text(str(text))
                self._flush_stream_buffer(force=True)
        self._stream_buffer = ""
        self.set_live("")

    def append_stream_line(self, raw_line: str) -> None:
        raw_line = raw_line.strip()
        if not raw_line:
            return
        try:
            payload = json.loads(raw_line)
        except json.JSONDecodeError:
            self._flush_stream_buffer(force=True)
            self.append_line(OUT / raw_line, force=True)
            return
        if not isinstance(payload, dict):
            self._flush_stream_buffer(force=True)
            self.append_line(OUT / raw_line, force=True)
            return

        msg_type = payload.get("type", "")
        if msg_type == "content_block_delta":
            delta = payload.get("delta") or {}
            text = delta.get("text")
            thinking = delta.get("thinking")
            if text or thinking:
                self._switch_channel(OUT.name if text else THINK.name)
                self._stream_buffer += str(text or thinking)
                self._maybe_chunk_flush()
                self._update_live_from_buffer()
            return

        if msg_type == "thinking":
            self._handle_thinking_event(payload)
            return

        if msg_type == "assistant":
            self._handle_assistant_event(payload)
            return

        if msg_type == "result":
            self._handle_result_event(payload)
            return

        if self.partial_output and msg_type in _TOOL_TURN_EVENTS:
            self._partial_message_text = ""
            self._flush_stream_buffer(force=True)
            self.set_live("")

        formatted = format_stream_payload(payload)
        if formatted:
            if formatted.tag == "OUT":
                self._prefer_stream_text(formatted.text)
                self._flush_stream_buffer(force=True)
                self._update_live_from_buffer()
            else:
                self.append_line(formatted)
        elif payload.get("type") not in {"control_request", "sdk_control_request", "ping"}:
            self.set_live(f"{payload.get('type', 'event')}…")

    def set_live(self, text: str) -> None:
        text = strip_ansi(text)
        if len(text) > self.MAX_LIVE_CHARS:
            text = text[-self.MAX_LIVE_CHARS :]
        if text == self._live:
            return
        self._live = text
        self._persist()

    def output_so_far(self) -> list[dict[str, str]]:
        """This run's output as another process can see it.

        The read side of the durable store, named rather than left as
        `_hydrate`. A process reattaching to a run it did not spawn needs the
        tail that has been written, and reaching into a private method for it
        would make the store's shape part of the caller's contract.

        Bounded by MAX_LINES, so this is the tail rather than the whole history.
        """
        self._hydrate()
        return list(self._lines)

    def resume(self) -> None:
        """Adopt the durable log of a run this process did not start.

        The public name for reloading the rows, the live line and `tail_offset`
        off the log artifact. Public because the settlement path used to reach
        into `_hydrate` from another module, and a private seam reached across a
        module boundary is what made it look reasonable to build a SECOND
        streamer for one run — two copies of one run's buffer, sequence cursor
        and offset, of which `_hydrate` reconstructs only the durable half.
        """
        self._hydrate()

    def touch(self) -> None:
        """Re-persist the current log snapshot (heartbeat during long waits)."""
        self._update_live_from_buffer()
        self._persist()

    def finalize(self, *, status: RunStatus, stderr: str = "") -> None:
        self._flush_stream_buffer(force=True)
        # Both the executor and run_completion.finalize_run_log_artifact finalize
        # the same run; only the first may write the terminal marker and stderr.
        if any(line.get("tag") in {"OK", "FAIL"} for line in self._lines):
            self._stream_buffer = ""
            self._live = ""
            self._persist()
            return
        for line in stderr.strip().splitlines()[:30]:
            self.append_line(ERR / line, force=False)
        if status == RunStatus.SUCCEEDED:
            self.append_line(OK / "run completed", force=True)
        else:
            self.append_line(FAIL / "run failed", force=True)
        self._stream_buffer = ""
        self._live = ""
        self._persist()

    def _has_unwritten_lines(self) -> bool:
        """Whether any line still needs a row written or rewritten."""
        return any(
            seq is None or written != str(line.get("text") or "")
            for line, seq, written in zip(
                self._lines, self._line_seq, self._line_written, strict=True
            )
        )

    def _write_lines(self, session: Session) -> tuple[int, int]:
        """Add rows for unwritten lines and rewrite edited ones, in ``session``.

        Returns the last sequence number used and the bytes written. The caller
        commits; the bookkeeping here is only trusted once it has.
        """
        seq = self._persisted_seq
        written_bytes = 0
        for index, line in enumerate(self._lines):
            text_now = str(line.get("text") or "")
            assigned = self._line_seq[index]
            if assigned is None:
                seq += 1
                session.add(
                    RunLogLine(
                        run_id=self.run_id,
                        seq=seq,
                        time=str(line.get("time") or ""),
                        tag=str(line.get("tag") or ""),
                        text=text_now,
                    )
                )
                self._line_seq[index] = seq
                self._line_written[index] = text_now
                written_bytes += len(text_now)
            elif self._line_written[index] != text_now:
                # An in-place edit, which `start()` performs on the CMD
                # line when a queued run is reattached with its real
                # command. Rare and bounded — not a second write path for
                # ordinary output.
                row = session.exec(
                    select(RunLogLine).where(
                        RunLogLine.run_id == self.run_id,
                        RunLogLine.seq == assigned,
                    )
                ).first()
                if row:
                    row.text = text_now
                    session.add(row)
                self._line_written[index] = text_now
                written_bytes += len(text_now)
        return seq, written_bytes

    def _persist(self) -> None:
        """Append what is new and rewrite only the small tail.

        The log body used to be one JSON blob rewritten in full on every flush,
        so the cost of a write grew with the run: a 78-minute run rewrote a
        320KB row thousands of times and one of those writes lost a "database is
        locked" race, taking the orchestration with it
        (lg-workflow-integrity-687). Now the lines are rows and a flush writes
        only the ones added since the last, so write size tracks new output
        rather than run length.
        """
        content = {
            "live": self._live or None,
            "storage": LOG_STORAGE_ROWS,
            "tail_offset": self.tail_offset,
        }
        payload = json.dumps(content)
        title = run_log_artifact_title(self.run_code)
        if (
            self.artifact_id
            and not self._has_unwritten_lines()
            and (self._persisted_artifact == (payload, title))
        ):
            # Nothing new: no write, so no database lock. `touch()` heartbeats
            # every two seconds while an agent is silent, and each of those used
            # to rewrite an identical artifact and take SQLite's whole-file lock.
            self._last_persist = time.time()
            return

        def write() -> None:
            with Session(engine) as session:
                artifact = None
                if self.artifact_id:
                    artifact = session.get(Artifact, self.artifact_id)
                if not artifact:
                    artifact = session.exec(
                        select(Artifact).where(
                            Artifact.run_id == self.run_id,
                            Artifact.kind == ArtifactKind.LOG,
                        )
                    ).first()
                if artifact:
                    artifact.content_json = payload
                    artifact.title = title
                    session.add(artifact)
                    self.artifact_id = artifact.id
                else:
                    artifact = Artifact(
                        ticket_id=self.ticket_id,
                        run_id=self.run_id,
                        kind=ArtifactKind.LOG,
                        title=title,
                        content_json=payload,
                    )
                    session.add(artifact)
                    session.flush()
                    self.artifact_id = artifact.id

                seq, written_bytes = self._write_lines(session)

                # Activity, not an edit: `updated_at` moves, `revision` does not.
                # Log output is not a change to the ticket, and bumping its
                # revision on every flush made a person's `expected_revision`
                # edit conflict with whatever the agent happened to print.
                ticket = session.get(Ticket, self.ticket_id)
                if ticket:
                    ticket.updated_at = utcnow()
                    session.add(ticket)
                session.commit()
                self._persisted_artifact = (payload, title)
                self._persisted_seq = seq
                self._written_bytes = written_bytes

        self._written_bytes = 0
        sqlite_write_retry(write, what="run log append")
        self._last_persist = time.time()
        self._last_persist_bytes = len(payload) + self._written_bytes


def finalize_run_log_artifact(run: AgentRun, *, status: RunStatus, stderr: str = "") -> None:
    """Ensure live log tails are flushed and cleared when a run completes."""
    streamer = RunLogStreamer(
        run_id=run.id,
        ticket_id=run.ticket_id,
        run_code=run.run_code,
        agent_id=run.agent_id,
        skill_name=run.skill_name or "",
    )
    streamer.resume()
    if streamer.artifact_id or streamer._lines:
        streamer.finalize(status=status, stderr=stderr)


def bootstrap_run_log(run: AgentRun) -> RunLogStreamer:
    """Create the live log artifact as soon as a run is scheduled."""
    streamer = RunLogStreamer(
        run_id=run.id,
        ticket_id=run.ticket_id,
        run_code=run.run_code,
        agent_id=run.agent_id,
        skill_name=run.skill_name or "",
    )
    streamer.start("Queuing agent…")
    return streamer
