"""Why a push was refused, in words a person can act on, read from what the push printed.

The first refusals recorded live (2026-12-17) all said "timed out after 600s"
and ended in lefthook's colour codes, although each hook had already failed a
check before the deadline. The check's name was in the output, on the line
`capacity-run.sh` prints as it exits (`capacity: '<label>' exited 1 …`) or on
lefthook's own summary line (`🥊 <name>`). This reads those lines, so a refusal
leads with what failed, and says whether the push was refused at all or only
ran out of time before anything had.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: ANSI escape sequences: colours, cursor moves, and the private `?` modes.
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
#: `capacity-run.sh`'s exit line: `capacity: 'pre-push py-tests · repo@branch' exited 201 …`.
_CAPACITY_EXIT = re.compile(r"capacity: '(?P<label>[^'·]+?)\s*(?:·[^']*)?' exited (?P<code>\d+)")
#: lefthook's summary line for a failed command.
_LEFTHOOK_FAILED = re.compile(r"^\s*🥊\s+(?P<name>\S+)")

_TAIL_LINES = 15
_TAIL_CHARS = 1500


@dataclass(frozen=True)
class PushOutcome:
    """A failed push, read: what it said, and whether a check had refused it."""

    reason: str
    #: True when a hook check failed, so pushing the same tip again gets the same answer.
    refused: bool


def plain(output: str) -> str:
    """``output`` without terminal escape sequences or carriage-return redraws."""
    return _ANSI.sub("", output).replace("\r", "\n")


def failed_checks(output: str) -> list[str]:
    """The hook checks the output says failed, each once, in the order they reported."""
    found: list[str] = []
    for line in plain(output).splitlines():
        exited = _CAPACITY_EXIT.search(line)
        if exited and exited.group("code") != "0":
            name = f"{exited.group('label').strip()} (exit {exited.group('code')})"
        else:
            lefthook = _LEFTHOOK_FAILED.match(line)
            name = lefthook.group("name") if lefthook else ""
        # A check `capacity-run.sh` named is not named again by lefthook's summary.
        if name and not any(name in seen for seen in found):
            found.append(name)
    return found


def tail(output: str) -> str:
    lines = [line for line in plain(output).strip().splitlines() if line.strip()]
    return "\n".join(lines[-_TAIL_LINES:])[-_TAIL_CHARS:]


def read_failed_push(returncode: int | None, output: str, timeout: float) -> PushOutcome:
    """What a failed push (``returncode`` None: killed at ``timeout``) means."""
    checks = failed_checks(output)
    last = tail(output) or "(it printed nothing)"
    if checks:
        stopped = f" (then stopped at {timeout:.0f}s)" if returncode is None else ""
        return PushOutcome(f"failed {', '.join(checks)}{stopped}. Last output:\n{last}", True)
    if returncode is None:
        return PushOutcome(
            f"unfinished: stopped at {timeout:.0f}s before any check failed. Last output:\n{last}",
            False,
        )
    return PushOutcome(f"git exited {returncode}. Last output:\n{last}", True)
