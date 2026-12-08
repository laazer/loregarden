"""A fake `claude -p` process for one-shot CLI turns, and the stream it writes.

`run_cli_agent_turn` is the only thing between a one-shot surface and a
subprocess, so a test about what that turn *carries* (argv) or *records*
(`agent_runs.model`, tokens) has to stand where the subprocess would. Patching
`subprocess.Popen` inside `loregarden.services.cli_agent_runner` is where the
defect in lg-milestone-that-1428 lives; patching `run_cli_agent_turn` on a
caller module sits above it and would pass with the bug in place.

`claude_stream` is the real shape, not an invented one: the event bodies were
captured on 2026-11-12 from `claude -p --verbose --include-partial-messages
--output-format stream-json`, built by `_claude_triage_invocation` itself, and
`agents.run_usage.parse_run_usage` was run over that capture and returned
model `claude-sonnet-5` with input/output/cache token counts (MEASURED). Only
the reply text, the model id and the token figures are parameterised.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

#: The model Claude reported for the captured turn, as `modelUsage` names it.
CAPTURED_MODEL = "claude-sonnet-5"


def claude_stream(
    reply: str,
    *,
    model: str = CAPTURED_MODEL,
    input_tokens: int = 2,
    output_tokens: int = 4,
    cache_write_tokens: int = 38558,
    cache_read_tokens: int = 0,
) -> str:
    """One claude stream-json turn: an assistant message and its `result` event."""
    assistant = {
        "type": "assistant",
        "message": {
            "model": model,
            "id": "msg_fake",
            "type": "message",
            "role": "assistant",
            "content": [{"type": "text", "text": reply}],
            "stop_reason": None,
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        },
        "session_id": "fake-session",
        "uuid": "fake-assistant",
    }
    result = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": reply,
        "session_id": "fake-session",
        "uuid": "fake-result",
        "num_turns": 1,
        "duration_ms": 1870,
        "total_cost_usd": 0.231414,
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_creation_input_tokens": cache_write_tokens,
            "cache_read_input_tokens": cache_read_tokens,
            "service_tier": "standard",
        },
        "modelUsage": {
            model: {
                "inputTokens": input_tokens,
                "outputTokens": output_tokens,
                "cacheReadInputTokens": cache_read_tokens,
                "cacheCreationInputTokens": cache_write_tokens,
                "costUSD": 0.231414,
                "canonicalModel": model,
                "provider": "firstParty",
            }
        },
    }
    return "".join(f"{json.dumps(event)}\n" for event in (assistant, result))


class _Lines:
    """stdout as the streaming reader sees it: `readline()`, and no `fileno`.

    `SubprocessLineReader` only reaches for `select`/`os.read` when its handle
    has a `fileno`, so withholding one keeps the drain deterministic — no real
    pipe, no scheduler, and the loop ends when the lines run out.
    """

    def __init__(self, text: str) -> None:
        self._lines = text.splitlines(keepends=True)

    def readline(self) -> str:
        return self._lines.pop(0) if self._lines else ""


class _Bytes:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload


class FakeCliProcess:
    """A finished `claude -p`: its stdout, its stderr and its exit code.

    `never_exits` holds `poll()` at None so the streaming drain hits its own
    deadline — the timeout exit, with no clock to patch.
    """

    def __init__(
        self,
        stdout_text: str,
        *,
        returncode: int = 0,
        stderr_text: str = "",
        never_exits: bool = False,
        timeout_on_communicate: bool = False,
    ) -> None:
        self.stdout = _Lines(stdout_text)
        self.stderr = _Bytes(stderr_text.encode("utf-8"))
        self.stdin = None
        self.returncode = returncode
        self.killed = False
        self._stdout_text = stdout_text
        self._stderr_text = stderr_text
        self._never_exits = never_exits
        self._timeout_on_communicate = timeout_on_communicate
        self._communicated = False

    def poll(self) -> int | None:
        return None if self._never_exits else self.returncode

    def kill(self) -> None:
        self.killed = True
        self._never_exits = False

    def communicate(self, timeout: float | None = None):
        if self._timeout_on_communicate and not self._communicated:
            self._communicated = True
            raise subprocess.TimeoutExpired(cmd="claude", timeout=timeout or 0)
        return self._stdout_text.encode("utf-8"), self._stderr_text.encode("utf-8")


#: The flag only `build_triage_invocation`'s one-shot builders put in argv, for
#: every adapter that takes a prompt file. Identifying the turn by its own flags
#: rather than by a binary path keeps the fake working when `LOREGARDEN_*_BIN`
#: points somewhere else.
_ONE_SHOT_MARKERS = ("--append-system-prompt-file", "--output-format")


def _is_one_shot_cli(argv: list[str]) -> bool:
    return any(marker in argv for marker in _ONE_SHOT_MARKERS)


@dataclass
class CapturedTurn:
    """Every subprocess a turn started, in order, with the argv and cwd it used."""

    process: Callable[[str], FakeCliProcess]
    argvs: list[list[str]] = field(default_factory=list)
    cwds: list[str] = field(default_factory=list)

    @property
    def argv(self) -> list[str]:
        assert self.argvs, "no CLI process was started"
        return self.argvs[-1]

    @property
    def cwd(self) -> Path:
        assert self.cwds, "no CLI process was started"
        return Path(self.cwds[-1])

    def model_flag(self) -> str:
        """The value argv carries after `--model`, or "" when it carries none."""
        argv = self.argv
        if "--model" not in argv:
            return ""
        return argv[argv.index("--model") + 1]

    #: Every other subprocess — git, above all — still starts for real. The
    #: runner reaches `Popen` through the `subprocess` module it imported, so
    #: the patch is module-wide whether or not the test means it to be; a fake
    #: that answered `git` too would make a merge turn's worktree unreadable.
    real_popen: Callable[..., object] = subprocess.Popen

    def __call__(self, argv, **kwargs):
        listed = list(argv)
        if not _is_one_shot_cli(listed):
            return self.real_popen(argv, **kwargs)
        self.argvs.append(listed)
        self.cwds.append(str(kwargs.get("cwd") or ""))
        return self.process(str(kwargs.get("cwd") or ""))


def captured_turn(
    stdout_text: str,
    *,
    returncode: int = 0,
    stderr_text: str = "",
    never_exits: bool = False,
    timeout_on_communicate: bool = False,
    on_start: Callable[[Path], None] | None = None,
) -> CapturedTurn:
    """A `Popen` replacement that records argv and answers with one canned turn.

    `on_start` runs in the process's cwd before it "exits", which is how a fake
    merge turn stages a resolution the way a real one would.
    """

    def process(cwd: str) -> FakeCliProcess:
        if on_start is not None and cwd:
            on_start(Path(cwd))
        return FakeCliProcess(
            stdout_text,
            returncode=returncode,
            stderr_text=stderr_text,
            never_exits=never_exits,
            timeout_on_communicate=timeout_on_communicate,
        )

    return CapturedTurn(process=process)
