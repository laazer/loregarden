"""A run's CLI transcript, reduced to what is read back after the run ends.

`agent_runs.stdout` stored every byte a CLI printed: 6.8 GB over 7,846 runs on
the live database on 2026-12-07, 65% of the file, growing ~185 MB a day, with
nothing ever pruning it. Measured on an 8.8 MB claude transcript, 76% was tool
results (half of that the CLI's own `tool_use_result` echo of the same result)
and 18% `stream_event` token deltas that repeat the `assistant` message they
build. Every later reader wants something else: the closing `result`
envelope (stage report, usage, terminal reason), the assistant's text, the
tool calls it made (paths, Bash commands), and the tail of a test run's
output. Compaction keeps those and cuts the rest:

- `stream_event` lines are dropped; the `assistant` line they assemble stays.
- a `user` line loses `tool_use_result`; its `message.content` keeps every
  tool result with each long string cut to head and tail.
- an `assistant` line keeps its text and thinking whole; long strings inside a
  `tool_use` input (a file `Write` carries) are cut.
- a `result` line is kept byte for byte.
- any other JSON line (codex, cursor, opencode events) has long strings cut,
  except under `text`/`result`, which is where those CLIs put what they said.
- a plain-text line longer than the cap is cut the same way.

What is left is then held under `MAX_TRANSCRIPT_BYTES` by dropping whole lines
from the middle, so the closing envelope always survives. That bound is what
lets the invariant (`transcript_invariant`) find a row nobody compacted with
`octet_length`, which SQLite answers from the record header without reading
the value.

Compaction is idempotent: a cut string is shorter than the threshold that cut
it, and a line it did not change is kept as the CLI wrote it.
"""

from __future__ import annotations

import json
from typing import Any

#: A string at most this long is kept whole.
MAX_STRING_CHARS = 18_000
#: Of a longer one, this much of its start ...
_HEAD_CHARS = 2_000
#: ... and this much of its end, where a test run prints its summary.
_TAIL_CHARS = 15_000
#: The bound on a stored transcript, in UTF-8 bytes (what `octet_length` counts).
MAX_TRANSCRIPT_BYTES = 1_000_000
#: Of an over-bound transcript, the lines kept from its start; the rest of the
#: budget goes to its end.
_HEAD_BYTES = 200_000

_CUT = "\n…[{n} characters cut from the stored transcript]…\n"
_DROPPED = "…[{n} transcript lines ({b} bytes) cut from the middle of the stored transcript]…"
#: Keys whose value is what a non-claude CLI said, not what a tool returned.
_SPOKEN_KEYS = frozenset({"text", "result"})


def compact_transcript(text: str) -> str:
    """`text` with the parts no reader uses after the run removed; see the module docstring."""
    if not text:
        return text
    lines = text.split("\n")
    kept = [compacted for line in lines if (compacted := _compact_line(line)) is not None]
    return _bound("\n".join(kept))


def _cut(value: str) -> str:
    if len(value) <= MAX_STRING_CHARS:
        return value
    removed = len(value) - _HEAD_CHARS - _TAIL_CHARS
    return value[:_HEAD_CHARS] + _CUT.format(n=removed) + value[-_TAIL_CHARS:]


def _cut_strings(value: Any, *, spare_spoken: bool) -> Any:
    """`value` with every long string cut, recursively."""
    if isinstance(value, str):  # py-org: allow-isinstance - a foreign CLI's JSON
        return _cut(value)
    if isinstance(value, list):  # py-org: allow-isinstance - a foreign CLI's JSON
        return [_cut_strings(item, spare_spoken=spare_spoken) for item in value]
    if isinstance(value, dict):  # py-org: allow-isinstance - a foreign CLI's JSON
        return {
            key: (
                item
                if spare_spoken and key in _SPOKEN_KEYS
                else _cut_strings(item, spare_spoken=spare_spoken)
            )
            for key, item in value.items()
        }
    return value


def _compact_assistant(event: dict[str, Any]) -> dict[str, Any]:
    message = event.get("message")
    if not isinstance(message, dict):  # py-org: allow-isinstance - a foreign CLI's JSON
        return event
    content = message.get("content")
    if not isinstance(content, list):  # py-org: allow-isinstance - a foreign CLI's JSON
        return event
    blocks = [
        _cut_strings(block, spare_spoken=False)
        if isinstance(block, dict)  # py-org: allow-isinstance - a foreign CLI's JSON
        and block.get("type") == "tool_use"  # py-org: allow-string - the CLI's block type
        else block
        for block in content
    ]
    return {**event, "message": {**message, "content": blocks}}


def _compact_event(event: dict[str, Any]) -> dict[str, Any] | None:
    kind = event.get("type")
    # py-org: allow-string - the CLI's own event types, not a vocabulary we own
    if kind == "stream_event":
        return None
    if kind == "result":  # py-org: allow-string - the CLI's own event type
        return event
    if kind == "user":  # py-org: allow-string - the CLI's own event type
        trimmed = {key: value for key, value in event.items() if key != "tool_use_result"}
        return _cut_strings(trimmed, spare_spoken=False)
    if kind == "assistant":  # py-org: allow-string - the CLI's own event type
        return _compact_assistant(event)
    return _cut_strings(event, spare_spoken=True)


def _compact_line(line: str) -> str | None:
    """The line as stored, or None to drop it."""
    stripped = line.strip()
    if not stripped.startswith("{"):
        return _cut(line)
    try:
        event = json.loads(stripped)
    except ValueError:  # silent-ok: not an event line; kept as plain text, cut like one
        return _cut(line)
    if not isinstance(event, dict):  # py-org: allow-isinstance - a foreign CLI's JSON
        return _cut(line)
    compacted = _compact_event(event)
    if compacted is None:
        return None
    if compacted == event:
        return line
    return json.dumps(compacted, ensure_ascii=False, separators=(",", ":"))


def _bound(text: str) -> str:
    """`text` under `MAX_TRANSCRIPT_BYTES`, its middle lines dropped if need be."""
    encoded = text.encode("utf-8")
    if len(encoded) <= MAX_TRANSCRIPT_BYTES:
        return text
    budget = MAX_TRANSCRIPT_BYTES - 200  # room for the marker line itself
    # A line no drop can fit (only a `result` line, which is otherwise kept
    # whole, gets this big) is cut as plain text; the cut leaves it short
    # enough that a second pass keeps it as it is.
    lines = [
        _cut(line) if len(line.encode("utf-8")) > budget - _HEAD_BYTES else line
        for line in text.split("\n")
    ]
    sizes = [len(line.encode("utf-8")) + 1 for line in lines]
    head: list[int] = []
    used = 0
    for index, size in enumerate(sizes):
        if used + size > _HEAD_BYTES:
            break
        head.append(index)
        used += size
    tail: list[int] = []
    for index in range(len(lines) - 1, len(head) - 1, -1):
        if used + sizes[index] > budget:
            break
        tail.append(index)
        used += sizes[index]
    tail.reverse()
    dropped_to = tail[0] if tail else len(lines)
    dropped = sizes[len(head) : dropped_to]
    marker = _DROPPED.format(n=len(dropped), b=sum(dropped))
    return "\n".join([lines[i] for i in head] + [marker] + [lines[i] for i in tail])
