"""Why a push was refused, in words a person can act on, read from what the push printed.

The first refusals recorded live (2026-12-17) all said "timed out after 600s"
and ended in lefthook's colour codes, although each hook had already failed a
check before the deadline. The check's name was in the output, on the line
`capacity-run.sh` prints as it exits (`capacity: '<label>' exited 1 …`) or on
lefthook's own summary line (`🥊 <name>`). This reads those lines, so a refusal
leads with what failed, and says whether the push was refused at all or only
ran out of time before anything had.

It then quotes the failing command's own output. lefthook runs a hook's commands
in parallel and prints each one's output as a block (`┃  <name> ❯`) when that
command finishes, so the end of the whole output is whichever command finished
last: on 2026-12-18 blobert's refusals named `py-tests-ci` and quoted the
frontend suite's passing summary, and the failing tests had to be found by
running the suite again.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: ANSI escape sequences: colours, cursor moves, and the private `?` modes.
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
#: `capacity-run.sh`'s exit line: `capacity: 'pre-push py-tests · repo@branch' exited 201 …`.
_CAPACITY_EXIT = re.compile(r"capacity: '(?P<label>[^'·]+?)\s*(?:·[^']*)?' exited (?P<code>\d+)")
#: lefthook's summary line for a failed command: 🥊 in colour, ✗ without it.
_LEFTHOOK_FAILED = re.compile(r"^\s*(?:🥊|✗)\s+(?P<name>\S+)")
#: The line that opens one command's block of output.
_BLOCK_HEADER = re.compile(r"^┃\s+(?P<name>\S+)\s+❯")
#: The rule lefthook prints after the last block, before its summary.
_BLOCKS_END = re.compile(r"^\s*─{3,}\s*$")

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
    return _last_lines(plain(output).strip().splitlines())


def _last_lines(lines: list[str]) -> str:
    kept = [line for line in lines if line.strip()]
    return "\n".join(kept[-_TAIL_LINES:])[-_TAIL_CHARS:]


def command_blocks(output: str) -> dict[str, list[str]]:
    """Each lefthook command's own lines of output, by command name."""
    blocks: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in plain(output).splitlines():
        header = _BLOCK_HEADER.match(line)
        if header:
            current = blocks.setdefault(header.group("name"), [])
        elif _BLOCKS_END.match(line):
            current = None
        elif current is not None:
            current.append(line)
    return blocks


def _failed_commands(output: str) -> list[str]:
    names: list[str] = []
    for line in plain(output).splitlines():
        failed = _LEFTHOOK_FAILED.match(line)
        if failed and failed.group("name") not in names:
            names.append(failed.group("name"))
    return names


def _quoted(output: str) -> str:
    """The failing commands' own output, or the end of all of it when none is told apart."""
    blocks = command_blocks(output)
    quoted = [
        f"Output of {name}:\n{_last_lines(blocks[name])}"
        for name in _failed_commands(output)
        if _last_lines(blocks.get(name, []))
    ]
    if quoted:
        return "\n".join(quoted)
    return f"Last output:\n{tail(output) or '(it printed nothing)'}"


def read_failed_push(returncode: int | None, output: str, timeout: float) -> PushOutcome:
    """What a failed push (``returncode`` None: killed at ``timeout``) means."""
    checks = failed_checks(output)
    last = tail(output) or "(it printed nothing)"
    if checks:
        stopped = f" (then stopped at {timeout:.0f}s)" if returncode is None else ""
        return PushOutcome(f"failed {', '.join(checks)}{stopped}. {_quoted(output)}", True)
    if returncode is None:
        return PushOutcome(
            f"unfinished: stopped at {timeout:.0f}s before any check failed. Last output:\n{last}",
            False,
        )
    return PushOutcome(f"git exited {returncode}. Last output:\n{last}", True)
