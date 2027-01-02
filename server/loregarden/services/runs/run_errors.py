"""Shared run failure messages."""

from __future__ import annotations

import re
import subprocess
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

TIMEOUT_HARD_CAP_MULTIPLIER = 4


class RunTimeoutKind(StrEnum):
    """Which of a run's two budgets killed it.

    Both raise the same exception and both read as "timed out", but they are
    opposite failures: one process said nothing, the other would not stop. An
    operator reading only the elapsed seconds cannot tell a hang from a runaway,
    and a test cannot either — which is why the idle-kill test was asserting
    wall clock and failing under load (lg-workflow-integrity-736).
    """

    #: No output for the whole configured budget: a presumed hang.
    IDLE = "idle"
    #: Still streaming at `timeout * TIMEOUT_HARD_CAP_MULTIPLIER`: a runaway.
    HARD_CAP = "hard_cap"


class RunTimeout(subprocess.TimeoutExpired):
    """A `TimeoutExpired` that says which deadline fired.

    Subclasses rather than replaces it: every `except subprocess.TimeoutExpired`
    on the call path keeps working, and only the handlers that care read `kind`.
    """

    def __init__(
        self,
        cmd,
        timeout: float,
        *,
        kind: RunTimeoutKind,
        output: str | None = None,
    ) -> None:
        super().__init__(cmd, timeout, output=output)
        self.kind = kind


_LEGACY_TIMEOUT_SUFFIX = re.compile(
    r"^(Agent timed out after \d+s): Command .* timed out after \d+ seconds?$",
    re.DOTALL,
)


def agent_timeout_message(
    timeout_seconds: int | float,
    kind: RunTimeoutKind | None = None,
) -> str:
    """Why a run was killed, naming the budget when the caller ran two.

    `kind` is None for the call paths with a single deadline, where there is
    nothing to disambiguate — not for a caller that knows and did not say.
    """
    seconds = int(timeout_seconds)
    message = f"Agent timed out after {seconds}s"
    if kind is RunTimeoutKind.IDLE:
        return f"{message} with no output — killed as a presumed hang"
    if kind is RunTimeoutKind.HARD_CAP:
        return f"{message} at the hard cap — it kept streaming and would not stop"
    return message


def normalize_timeout_stderr(
    stderr: str,
    *,
    timeout_seconds: int | float | None = None,
) -> str:
    """Strip misleading subprocess TimeoutExpired suffixes from legacy messages."""
    cleaned = stderr.strip()
    legacy = _LEGACY_TIMEOUT_SUFFIX.match(cleaned)
    if legacy:
        return legacy.group(1)
    if timeout_seconds is not None:
        prefix = agent_timeout_message(timeout_seconds)
        if cleaned.startswith(prefix):
            return prefix
    return cleaned


#: What a FAILED run's stderr says when nothing said anything. Deliberately a
#: sentence about the absence rather than an empty string: "it failed" and "there
#: is nothing to report" must not collapse into one answer, and a blank
#: `blocking_issues` is what the workflow pane renders for a healthy ticket.
NO_RECORDED_REASON = (
    "Agent run failed with no reason recorded — the process produced neither an "
    "error nor any output. Check the run log; if it is also empty the failure "
    "happened before the agent wrote anything."
)


#: How `failure_reason` opens a reason it recovered from stdout. What follows it
#: is the CLI's last line, which may be the agent's own words, so a reader that
#: trusts stderr more than stdout (`run_failure.classify_run_failure`) checks it.
RECOVERED_FROM_STDOUT_PREFIX = "Agent run failed with no error output. Last line of its output: "


class _ResultEnvelope(BaseModel):
    """Claude's closing ``result`` event, as far as a failure's reason needs it."""

    model_config = ConfigDict(extra="ignore")

    type: Literal["result"]
    is_error: bool
    result: str = ""


def terminal_error(stdout: str) -> str:
    """What the CLI's own final envelope says went wrong, or "" when none does.

    Claude ends a stream with ``{"type":"result","is_error":true,"result":"…"}``.
    The sentence sits at the end of a line of usage counters, and a background-task
    notice can follow the line, so "the last line, cut to fit" lost it: on
    2026-12-14 four runs were refused with "You've hit your weekly limit", read as
    failures of the work, and nothing marked Claude as out.
    """
    for line in reversed(stdout.splitlines()):
        if '"is_error"' not in line:
            continue
        try:
            envelope = _ResultEnvelope.model_validate_json(line)
        except ValidationError:
            continue  # another event that mentions the field, or a cut line
        return envelope.result.strip() if envelope.is_error else ""
    return ""


def failure_reason(*, stderr: str, stdout: str) -> str:
    """The best available account of why a run failed, never "".

    Measured need: 19 of 179 failed runs in this installation carried an empty
    `stderr`. Two had no `stdout` either; the rest had output — one of them
    86,814 characters of it — that nothing ever looked at, so the operator got a
    blocked ticket whose stated cause was the empty string. That is the
    repository's own *no silent failures* rule broken in its own data, and it is
    broken at the moment of writing the row rather than anywhere a reader could
    recover from.

    The last non-blank line of stdout is a good account when there is one: the
    CLIs stream JSON and their final envelope is the result line, which carries
    the terminal reason when the process knew it (`terminal_error` reads the
    sentence out of it, wherever in the stream it landed). Falling back to a sentence
    about the absence, rather than to nothing, is what makes an unexplained
    failure legible as unexplained.
    """
    if stderr.strip():
        return stderr
    tail = terminal_error(stdout) or next(
        (line for line in reversed(stdout.splitlines()) if line.strip()), ""
    )
    if tail:
        return f"{RECOVERED_FROM_STDOUT_PREFIX}{tail[:1000]}"
    return NO_RECORDED_REASON
