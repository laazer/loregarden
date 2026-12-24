"""Log Claude Code in from the running server, so a login skipped at start is not lost.

`scripts/check-claude-login.sh` offers `claude auth login` only while `task dev`
starts; skip it, and the only way back was a terminal. This drives the same
command from the server: `claude auth login` opens the default browser (where
claude.ai offers Google sign-in) and waits for its localhost callback. It also
prints a manual URL whose page shows a code, which it reads from stdin; that is
the fallback when the browser could not be opened, and `submit_code` feeds it.

Success is what `claude auth status` reports afterwards, not the exit code: a
login whose credential this process cannot store or read is still a failure.
`CLAUDE_CODE_OAUTH_TOKEN` is unset for both commands, because `auth status`
reports that inference-only token as logged in.
"""

from __future__ import annotations

import atexit
import logging
import os
import re
import subprocess
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import IO, Literal

from loregarden.agents.cli_invocation import cli_bin
from loregarden.models.domain.enums import utcnow
from pydantic import BaseModel, Field, StrictBool, ValidationError

logger = logging.getLogger(__name__)

LOGIN_TIMEOUT_SECONDS = 600
STATUS_TIMEOUT_SECONDS = 15
MAX_CODE_LENGTH = 2048
_MANUAL_URL = re.compile(r"(https://\S+/oauth/authorize\S*)")
_OUTPUT_TAIL_LINES = 20

LoginPhase = Literal["idle", "waiting", "succeeded", "failed", "cancelled"]


class ClaudeLoginNotRunning(ValueError):
    """A code or cancel arrived with no login waiting for it."""


class ClaudeLoginCodeInvalid(ValueError):
    """The pasted code is empty or not a single token."""


def _claude_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
    env.pop("ANTHROPIC_API_KEY", None)
    return env


def _claude_bin() -> str:
    return cli_bin("claude", "LOREGARDEN_CLAUDE_BIN")


class _StatusJson(BaseModel):
    """The part of `claude auth status --json` this reads."""

    logged_in: StrictBool = Field(alias="loggedIn")
    auth_method: str | None = Field(default=None, alias="authMethod")


@dataclass(frozen=True)
class ClaudeAuthStatus:
    """`logged_in` is None when the status could not be read; `error` says why."""

    logged_in: bool | None
    auth_method: str | None = None
    error: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "logged_in": self.logged_in,
            "auth_method": self.auth_method,
            "error": self.error,
        }


def claude_auth_status() -> ClaudeAuthStatus:
    """What `claude auth status --json` says about the interactive login."""
    try:
        result = subprocess.run(
            [_claude_bin(), "auth", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=STATUS_TIMEOUT_SECONDS,
            env=_claude_env(),
            check=False,
        )
    except FileNotFoundError:
        return ClaudeAuthStatus(None, error="The `claude` CLI is not installed on this machine.")
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("could not run `claude auth status`: %s", exc)
        return ClaudeAuthStatus(None, error=f"Could not run `claude auth status`: {exc}")
    raw = (result.stdout or "").strip()
    try:
        parsed = _StatusJson.model_validate_json(raw)
    except ValidationError:
        detail = (result.stderr or raw or "no output").strip()[:300]
        logger.warning("`claude auth status` printed no usable JSON: %s", detail)
        return ClaudeAuthStatus(None, error=f"Could not read Claude login status: {detail}")
    return ClaudeAuthStatus(parsed.logged_in, auth_method=parsed.auth_method)


@dataclass
class _LoginSession:
    process: subprocess.Popen[str] | None = None
    phase: LoginPhase = "idle"
    manual_url: str | None = None
    error: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    code_submitted: bool = False
    output_tail: deque[str] = field(default_factory=lambda: deque(maxlen=_OUTPUT_TAIL_LINES))

    def as_dict(self) -> dict[str, object]:
        return {
            "phase": self.phase,
            "manual_url": self.manual_url,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "code_submitted": self.code_submitted,
        }


_lock = threading.Lock()
_session = _LoginSession()


def login_state() -> dict[str, object]:
    with _lock:
        return _session.as_dict()


def start_login() -> dict[str, object]:
    """Start `claude auth login`, or return the one already waiting."""
    global _session
    with _lock:
        if _session.phase == "waiting":
            return _session.as_dict()
        session = _LoginSession(phase="waiting", started_at=utcnow().isoformat())
        try:
            process = subprocess.Popen(
                [_claude_bin(), "auth", "login"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                env=_claude_env(),
            )
        except OSError as exc:
            logger.warning("could not start `claude auth login`: %s", exc)
            session.phase = "failed"
            session.error = f"Could not start `claude auth login`: {exc}"
            session.finished_at = utcnow().isoformat()
            _session = session
            return session.as_dict()
        session.process = process
        _session = session
    threading.Thread(
        target=_watch, args=(session, process), name="claude-login", daemon=True
    ).start()
    return login_state()


def _read_output(session: _LoginSession, stream: IO[str]) -> None:
    for line in stream:
        text = line.strip()
        if not text:
            continue
        with _lock:
            session.output_tail.append(text)
            match = _MANUAL_URL.search(text)
            if match and session.manual_url is None:
                session.manual_url = match.group(1)


def _watch(session: _LoginSession, process: subprocess.Popen[str]) -> None:
    reader: threading.Thread | None = None
    if process.stdout is not None:
        reader = threading.Thread(target=_read_output, args=(session, process.stdout), daemon=True)
        reader.start()
    try:
        returncode = process.wait(timeout=LOGIN_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        _terminate(process)
        _finish(session, "failed", "Login timed out after 10 minutes. Start it again.")
        return
    if reader is not None:
        reader.join(timeout=5)
    with _lock:
        if session.phase != "waiting":
            return  # cancelled: the cancel already recorded the outcome
        tail = " / ".join(list(session.output_tail)[-3:])
    if returncode != 0:
        logger.warning("`claude auth login` exited %s: %s", returncode, tail)
        _finish(session, "failed", f"Login did not complete (exit {returncode}). {tail}".strip())
        return
    status = claude_auth_status()
    if status.logged_in:
        _finish(session, "succeeded", None)
        return
    reason = status.error or (
        "`claude auth login` finished, but `claude auth status` still reports logged out. "
        "The server may not be able to write the macOS Keychain; run `claude auth login` "
        "in a terminal instead."
    )
    logger.warning("Claude login finished without a usable login: %s", reason)
    _finish(session, "failed", reason)


def _finish(session: _LoginSession, phase: LoginPhase, error: str | None) -> None:
    with _lock:
        if session.phase != "waiting":
            return
        session.phase = phase
        session.error = error
        session.finished_at = utcnow().isoformat()


def _terminate(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        logger.warning("`claude auth login` ignored SIGTERM; killing it")
        process.kill()


def submit_code(code: str) -> dict[str, object]:
    """Feed the code the manual-URL page shows to the waiting login."""
    cleaned = code.strip()
    if not cleaned or len(cleaned) > MAX_CODE_LENGTH or any(ch.isspace() for ch in cleaned):
        raise ClaudeLoginCodeInvalid("Paste the single code the sign-in page shows.")
    with _lock:
        process = _session.process
        if _session.phase != "waiting" or process is None or process.stdin is None:
            raise ClaudeLoginNotRunning("No Claude login is waiting for a code.")
        try:
            process.stdin.write(cleaned + "\n")
            process.stdin.flush()
        except OSError as exc:
            raise ClaudeLoginNotRunning(
                f"The login stopped before the code arrived: {exc}"
            ) from exc
        _session.code_submitted = True
        return _session.as_dict()


def cancel_login() -> dict[str, object]:
    with _lock:
        if _session.phase != "waiting" or _session.process is None:
            raise ClaudeLoginNotRunning("No Claude login is running.")
        process = _session.process
        _session.phase = "cancelled"
        _session.finished_at = utcnow().isoformat()
    _terminate(process)
    return login_state()


def _terminate_on_exit() -> None:
    with _lock:
        process = _session.process if _session.phase == "waiting" else None
    if process is not None:
        _terminate(process)


atexit.register(_terminate_on_exit)
