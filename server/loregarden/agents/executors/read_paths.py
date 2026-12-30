"""What files a run READ, recovered from the CLI transcript.

`changed_paths_json` answers what a run wrote. Nothing answered what it read, and
a reviewer writes nothing — so every review run looked identical from the
outside. `lg-workflow-integrity-499` needs the difference: a lens that passed and
whose subject the rework did not touch has nothing to re-derive.

The reads were never missing, only unlooked-for. They are in the retained
transcript, in three schemas, and this module reads all of them:

  Claude   {"type":"assistant","message":{"content":[{"type":"tool_use",
            "name":"Read","input":{"file_path":"..."}}]}}
  Cursor   {"type":"tool_call","tool_call":{"readToolCall":{"args":{...}}}}
  Codex    {"type":"item.started","item":{"id":"item_1",
            "type":"command_execution","command":"/bin/zsh -lc \"sed -n ...\""}}

Codex has no read tool: everything it reads goes through `command_execution`,
each wrapped in a login shell (`/bin/zsh -lc "<script>"`), which is unwrapped
before the script is read for paths.

Measured before this was written, because a signal nobody has read from a real
run is a guess: of 60 Claude-schema runs, 58 used Read and all 58 yielded paths
(462 distinct, 526 Read calls); 6 cursor runs yielded 190 readToolCall events.

Shell commands count too. Agents read mostly through the shell (`sed -n`,
`grep`, `git diff -- path`): over runs since 2026-11-12 the transcripts held
13,165 shell calls against 247 Read calls, and 95 of 119 review runs recorded no
read at all. A file a command names (`shell_reads`) is kept when it exists in
the repo, which drops the flags, patterns and globs a command line also holds.
Pathspecs and searched directories are left out for the same reason as Grep.

Its own module rather than a method on `CliAgentExecutor`, which is at the
1000-line class cap that already forced `prompt_size` out.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
from datetime import datetime, timezone
from pathlib import Path

from loregarden.agents.executors.shell_reads import shell_reads
from loregarden.models.domain import AgentRun
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: Tools whose call means "this run looked at the contents of this file".
#:
#: Deliberately NOT Grep or Glob. Those name a search scope — a directory, a
#: pattern — not a file whose contents were examined, and folding them in would
#: inflate every run's list with whole trees. They are a different signal and
#: 499 can ask for them separately if intersecting on read files proves too
#: narrow.
CLAUDE_READ_TOOLS = frozenset({"Read", "NotebookRead"})

#: The cursor-agent equivalents, keyed by the wrapper name the schema uses.
CURSOR_READ_CALLS = frozenset({"readToolCall"})

#: Claude's shell tool, and the wrapper Cursor nests its shell call under.
CLAUDE_SHELL_TOOL = "Bash"
CURSOR_SHELL_CALL = "shellToolCall"
#: Their content-search tools, which name a scope rather than a file read.
CLAUDE_SEARCH_TOOL = "Grep"
CURSOR_SEARCH_CALL = "grepToolCall"

#: Codex writes each item twice, `item.started` and `item.completed`, under one id.
CODEX_ITEM_EVENTS = frozenset({"item.started", "item.completed"})
#: Codex's shell item; the only way it reads a file.
CODEX_SHELL_ITEM = "command_execution"
#: Codex items that are tool calls. Not `agent_message`, `reasoning` or
#: `todo_list`, which are the model talking, not acting.
CODEX_TOOL_ITEMS = frozenset({CODEX_SHELL_ITEM, "mcp_tool_call", "file_change", "web_search"})
#: Shells Codex wraps a command in, and the flags that take the script next.
_WRAPPING_SHELLS = frozenset({"sh", "bash", "zsh"})
_SCRIPT_FLAGS = frozenset({"-c", "-lc", "-ilc"})

#: Argument keys that carry a path in either schema.
PATH_KEYS = ("file_path", "notebook_path", "path")

#: Upper bound on stored paths. Observed usage is 17-43 per run, so this is far
#: above real traffic and exists to stop a pathological run writing an unbounded
#: blob. A list AT the cap must be read as possibly incomplete: for 499 that
#: means re-running the lens rather than assuming the missing paths were not
#: touched.
MAX_READ_PATHS = 1000


class ReadArgs(BaseModel):
    """The path-bearing arguments of a read call, in either schema.

    A model rather than dictionary probing: the transcript is a foreign payload,
    and `isinstance(args.get("path"), str)` is a schema check written by hand.
    Extra keys (`limit`, `toolCallId`) are ignored; a path that is not a string
    fails validation and the call is skipped rather than stringified into a
    plausible-looking wrong answer.
    """

    file_path: str | None = None
    notebook_path: str | None = None
    path: str | None = None

    def paths(self) -> list[str]:
        return [value for value in (self.file_path, self.notebook_path, self.path) if value]


class CursorRejected(BaseModel):
    """A hook or permission refusal Cursor records as result.rejected."""

    command: str = ""
    reason: str = ""


class CursorCallResult(BaseModel):
    """The outcome a cursor `completed` tool call records."""

    error: str = ""
    rejected: CursorRejected | None = None


class CursorCallBody(BaseModel):
    """The cursor schema nests the arguments one level deeper than Claude."""

    args: dict[str, object] = Field(default_factory=dict)
    result: CursorCallResult = Field(default_factory=CursorCallResult)


class ContentBlock(BaseModel):
    """One block of an assistant or user message. Claude puts tool calls here."""

    type: str = ""
    name: str = ""
    id: str = ""
    tool_use_id: str = ""
    is_error: bool = False
    input: dict[str, object] = Field(default_factory=dict)
    content: str = ""

    @field_validator("content", mode="before")
    @classmethod
    def _content_text(cls, value: object) -> object:
        # Claude tool_result content is sometimes a list of blocks, not a string.
        if value is None:
            return ""
        if isinstance(value, str):  # py-org: allow-isinstance — foreign tool_result payload
            return value
        return str(value)


class TranscriptMessage(BaseModel):
    content: list[ContentBlock] = Field(default_factory=list)

    @field_validator("content", mode="before")
    @classmethod
    def _list_content(cls, value: object) -> object:
        # Claude user turns store content as a string; tool_result blocks are a list.
        if isinstance(value, str):  # py-org: allow-isinstance — Claude string user content
            return []
        return value


class CodexItem(BaseModel):
    """The item a Codex `item.*` event carries; only what the readers need."""

    id: str = ""
    type: str = ""
    command: str = ""
    status: str = ""
    path: str = ""
    file_path: str = ""


class TranscriptEvent(BaseModel):
    """One line of the transcript, in whichever schema the adapter writes.

    `message.content` is a list of blocks on assistant events and a bare string
    on user events. The string form is coerced to an empty list so a Claude
    tool_result (a list) still validates and a prose user turn contributes no
    tool call.
    """

    type: str = ""
    #: Cursor writes each tool call twice, `started` and `completed`.
    subtype: str = ""
    call_id: str = ""
    message: TranscriptMessage | None = None
    tool_call: dict[str, object] = Field(default_factory=dict)
    #: Codex's payload on `item.started` / `item.completed`.
    item: CodexItem | None = None

    def codex_tool_item(self) -> CodexItem | None:
        """The Codex tool call this event reports, or None when it reports none."""
        if self.type not in CODEX_ITEM_EVENTS or self.item is None:
            return None
        return self.item if self.item.type in CODEX_TOOL_ITEMS else None


def unwrap_shell(command: str) -> str:
    """The script inside `/bin/zsh -lc "<script>"`, or `command` unchanged.

    Codex runs every command that way. Read as it stands, the whole script is one
    quoted token of the shell's argv, and the reads inside it are lost to
    quoting rather than seen.
    """
    try:
        argv = shlex.split(command)
    except ValueError:  # silent-ok: unbalanced quotes; the raw command is still scanned below
        return command
    if len(argv) == 3 and Path(argv[0]).name in _WRAPPING_SHELLS and argv[1] in _SCRIPT_FLAGS:
        return argv[2]
    return command


def codex_command(event: TranscriptEvent) -> str:
    """The shell script a Codex event ran, unwrapped, or "" when it ran none."""
    item = event.codex_tool_item()
    if item is None or item.type != CODEX_SHELL_ITEM:
        return ""
    return unwrap_shell(item.command)


class ShellArgs(BaseModel):
    command: str = ""


def shell_command(raw: object) -> str:
    """The command a shell tool call ran, or "" when its payload is unreadable."""
    try:
        return ShellArgs.model_validate(raw).command
    except ValidationError:
        logger.warning("ignoring an unparseable shell tool call in a transcript", exc_info=True)
        return ""


def _args_paths(raw: object) -> list[str]:
    try:
        return ReadArgs.model_validate(raw).paths()
    except ValidationError:
        # No paths and an unreadable payload look the same to the evidence
        # tracker, which then reports the agent read nothing at all.
        logger.warning("ignoring an unparseable Read tool call payload", exc_info=True)
        return []


def _claude_inputs(event: TranscriptEvent, tools: frozenset[str]) -> list[dict[str, object]]:
    """The arguments of each call this event makes to one of *tools*."""
    if event.message is None:
        return []
    return [
        block.input
        for block in event.message.content
        if block.type == "tool_use" and block.name in tools
    ]


def _started_cursor_args(event: TranscriptEvent, call: str) -> list[dict[str, object]]:
    """The arguments of a cursor call as it starts; at most one, once per call."""
    if event.type != "tool_call" or event.subtype != "started" or call not in event.tool_call:
        return []
    try:
        return [CursorCallBody.model_validate(event.tool_call[call]).args]
    except ValidationError:
        logger.warning("ignoring an unparseable cursor %s", call, exc_info=True)
        return []


def _paths_from_claude_event(event: TranscriptEvent) -> list[str]:
    return [path for args in _claude_inputs(event, CLAUDE_READ_TOOLS) for path in _args_paths(args)]


def commands_from_event(event: TranscriptEvent) -> list[str]:
    """Shell commands this event ran, in any of the three schemas."""
    shells = [
        *_claude_inputs(event, frozenset({CLAUDE_SHELL_TOOL})),
        *_started_cursor_args(event, CURSOR_SHELL_CALL),
    ]
    commands = [*map(shell_command, shells), codex_command(event)]
    return [command for command in commands if command]


def search_scopes_from_event(event: TranscriptEvent) -> list[str]:
    """The scope of each search-tool call in this event; "" is the working directory.

    Not reads (see `CLAUDE_READ_TOOLS`): `tree_scan` judges how much they covered.
    """
    searches = [
        *_claude_inputs(event, frozenset({CLAUDE_SEARCH_TOOL})),
        *_started_cursor_args(event, CURSOR_SEARCH_CALL),
    ]
    return [next(iter(_args_paths(args)), "") for args in searches]


def _existing_in_repo(raw: str, repo_root: Path) -> str | None:
    """`raw`'s repo-relative form when it names a file in the repo, else None.

    A command's argument is often not a path at all. One the OS cannot stat (a
    paragraph of prose is over the 255-byte name limit, ENAMETOOLONG) names no
    file, and Python 3.11's `is_file` raises on it rather than answering False:
    two finished plan lenses on lg-verdict-outcome-137 were failed as "Failed to
    spawn agent CLI: File name too long" by exactly that.
    """
    relative = _relative_to_repo(raw, repo_root)
    if relative is None:
        return None
    try:
        is_file = (repo_root / relative).is_file()
    # silent-ok: an argument the OS cannot stat names no file this run read; it is not a failure
    except OSError:
        return None
    return relative if is_file else None


def _paths_from_cursor_event(event: TranscriptEvent) -> list[str]:
    if event.type != "tool_call":
        return []
    found: list[str] = []
    for name in CURSOR_READ_CALLS:
        body = event.tool_call.get(name)
        if body is None:
            continue
        try:
            args = CursorCallBody.model_validate(body).args
        except ValidationError:
            continue
        found.extend(_args_paths(args))
    return found


def _resolved(path: Path) -> Path | None:
    try:
        return path.resolve()
    except (OSError, ValueError, RuntimeError):
        return None


def _relative_to_repo(raw: str, repo_root: Path) -> str | None:
    """The repo-relative form of a read path, or None if it is not in the repo.

    A run reads plenty that is not the workspace — `~/.cursor/...`, skill files,
    its own agent-tools scratch. Those say nothing about whether a rework touched
    what a lens examined, and keeping them would make every intersection true.

    Matched LEXICALLY first, and that is not a detail. A repo directory can be a
    symlink pointing outside the tree — `agent_context` in some workspaces is a
    symlink into iCloud — and `Path.resolve()` follows it, so a file the run read
    at `<repo>/agent_context/...` resolves somewhere else entirely and is dropped
    as foreign. Measuring the parser against real transcripts is what surfaced
    that: three runs showed `readToolCall` events and yielded nothing.

    The resolved comparison is kept as a fallback, because the other direction is
    also real: a repo root reached through a symlink (`/tmp` vs `/private/tmp` on
    macOS) needs resolution to match at all. `..` segments are collapsed before
    either comparison, so a path climbing out of the tree still fails both.
    """
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = repo_root / candidate

    targets = [Path(os.path.normpath(candidate))]
    resolved_target = _resolved(candidate)
    if resolved_target is not None:
        targets.append(resolved_target)

    bases = [Path(os.path.normpath(repo_root))]
    resolved_base = _resolved(repo_root)
    if resolved_base is not None:
        bases.append(resolved_base)

    for base in bases:
        for target in targets:
            try:
                return target.relative_to(base).as_posix()
            except ValueError:
                continue
    return None


def extract_read_paths(stdout: str, repo_root: Path) -> list[str]:
    """Repo-relative files this transcript shows the run reading, sorted.

    Unparseable lines are skipped rather than failing the whole extraction: a
    transcript is a stream that can be cut off mid-line when a run is killed, and
    losing every read because the last line is half-written would be worse than
    losing that line.
    """
    seen: set[str] = set()
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = TranscriptEvent.model_validate_json(line)
        except ValidationError:
            continue
        for raw in _paths_from_claude_event(event) + _paths_from_cursor_event(event):
            relative = _relative_to_repo(raw, repo_root)
            if relative:
                seen.add(relative)
        for command in commands_from_event(event):
            for raw in shell_reads(command).named:
                relative = _existing_in_repo(raw, repo_root)
                if relative:
                    seen.add(relative)
    paths = sorted(seen)
    if len(paths) > MAX_READ_PATHS:
        logger.warning(
            "run read %d files, above the %d cap; stored list is truncated",
            len(paths),
            MAX_READ_PATHS,
        )
        paths = paths[:MAX_READ_PATHS]
    return paths


def record_read_paths(session: Session, run: AgentRun, stdout: str, repo_root: Path) -> None:
    """Store what this run read, and stamp when the recorder ran.

    The stamp is written whatever the outcome, including an empty list, so that
    "read nothing in the repo" is distinguishable from "nobody looked" — the
    distinction `changed_paths_json` had to add later, having meant three things
    at once for 1086 rows (lg-workflow-integrity-675).
    """
    run.read_paths_json = json.dumps(extract_read_paths(stdout, repo_root))
    run.read_paths_recorded_at = datetime.now(timezone.utc)
    session.add(run)
    session.commit()
