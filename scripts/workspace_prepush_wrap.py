"""Wrap each of a workspace's pre-push commands in loregarden's capacity queue.

Every repo on this machine pushes through one CPU and memory budget. A
workspace's own pre-push commands stay its own: this rewrites only each
command's `run:` value, prefixing it with `capacity-run.sh … --push-command
<name> --`, so the command runs exactly as before once the host has room for
the footprint recorded for it in the database (`services/push_footprint.py`).
The footprint is read at push time, so resizing one never needs this to run
again; it runs again only when a command is added.

Text surgery on someone else's config, like the pre-commit block beside it, and
refusing where a rewrite could change meaning: a `run:` that is a block or
quoted scalar, or holds shell syntax (`&&`, a pipe, a redirect, `$(…)`, a
leading `VAR=`), is reported and left alone. Wrapping it would hand the
operator to capacity-run and the rest to the hook's shell, and the queue would
then hold capacity for half a command. Move such a command into a script.

Stdlib only, like the installer that imports it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from workspace_launcher import launch

#: The comment written above every wrapped `run:`, so a reader of the
#: workspace's lefthook.yml knows where the prefix came from.
MANAGED_COMMENT = (
    "# loregarden capacity (managed): runs the command after `--` holding the host"
    " footprint recorded for it; install-workspace-hooks.sh rewrites this line"
)

WRAPPER = "capacity-run.sh"

#: The first form named one machine's checkout; matching it is what migrates it.
_WRAPPED = re.compile(
    r"^bash (?:\S+/\.lefthook/scripts/capacity-run\.sh"
    r"|\.lefthook/scripts/loregarden\.sh capacity-run\.sh) "
    r'"pre-push (?P<label>[^"]*)" --workspace (?P<slug>\S+) '
    r"--push-command (?P<command>\S+) (?:--run-timeout (?P<timeout>\d+) )?-- (?P<original>.+)$"
)

#: What replaces a wrapped command's lefthook `timeout:`. lefthook's timeout
#: starts when the command does, so it would count time spent waiting in line
#: and kill a push for being queued. The bound moves to `--run-timeout`, which
#: counts from the grant.
TIMEOUT_MOVED = (
    "# loregarden capacity (managed): moved to --run-timeout, which does not count time in line:"
)

_GO_DURATION = re.compile(r"^(?:\d+(?:\.\d+)?(?:h|m|s|ms))+$")
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(h|m|s|ms)")
_UNIT_SECONDS = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}

#: A lefthook command name that can go unquoted into a label and an argv word.
_COMMAND_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")

#: Shell syntax that makes a `run:` more than one command and its arguments.
_SHELL_SYNTAX = re.compile(r"&&|\|\||[;|<>`]|\$\(|(^|\s)#|^[A-Za-z_][A-Za-z0-9_]*=")


@dataclass
class PrepushResult:
    lines: list[str]
    #: Commands this rewrote (wrapped, or moved to the current form).
    changed: list[str] = field(default_factory=list)
    #: Commands left alone, each with the reason.
    refused: list[str] = field(default_factory=list)
    #: Why nothing could be looked at (no pre-push commands map); empty otherwise.
    skipped: str = ""


def wrapper_path(loregarden_root: Path) -> Path:
    return loregarden_root / ".lefthook" / "scripts" / WRAPPER


def render_run(slug: str, command: str, original: str, run_timeout: int | None = None) -> str:
    bound = f"--run-timeout {run_timeout} " if run_timeout else ""
    return (
        f'{launch(WRAPPER)} "pre-push {command}" --workspace {slug} '
        f"--push-command {command} {bound}-- {original}"
    )


def duration_seconds(value: str) -> int | None:
    """A lefthook (Go) duration as whole seconds, rounded up; None if it is not one."""
    text = value.strip().strip("\"'")
    if not _GO_DURATION.match(text):
        return None
    total = sum(float(n) * _UNIT_SECONDS[unit] for n, unit in _DURATION_PART.findall(text))
    return max(1, int(-(-total // 1)))


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _commands_map(lines: list[str]) -> tuple[int, int] | None:
    """(index of the pre-push `commands:` line, its indent), or None."""
    try:
        start = next(i for i, line in enumerate(lines) if line.startswith("pre-push:"))
    except StopIteration:
        return None
    for i in range(start + 1, len(lines)):
        line = lines[i]
        if line and not line[0].isspace() and not line.startswith("#"):
            return None
        if line.strip() == "commands:":
            return i, _indent(line)
    return None


def _entries(
    lines: list[str], commands_at: int, map_indent: int, refused: list[str]
) -> list[tuple[str, int, int]]:
    """Each block-style command as (name, first line, end line), in file order.

    A flow-style entry (`name: {run: x}`) is not rewritten; it goes in `refused`.
    """
    entries: list[tuple[str, int, int]] = []
    entry_indent: int | None = None
    for i in range(commands_at + 1, len(lines)):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = _indent(line)
        if indent <= map_indent:
            break
        if entry_indent is None:
            entry_indent = indent
        if indent == entry_indent and not line.rstrip().endswith(":"):
            refused.append(f"{line.strip()}: a flow-style entry (write it as a block)")
            continue
        if indent == entry_indent:
            if entries:
                entries[-1] = (entries[-1][0], entries[-1][1], i)
            entries.append((line.strip()[:-1], i, len(lines)))
    if entries:
        name, first, _ = entries[-1]
        end = next(
            (
                i
                for i in range(first + 1, len(lines))
                if lines[i].strip()
                and not lines[i].lstrip().startswith("#")
                and _indent(lines[i]) <= map_indent
            ),
            len(lines),
        )
        entries[-1] = (name, first, end)
    return entries


def _property_line(lines: list[str], first: int, end: int, key: str) -> int | None:
    key_indent = _indent(lines[first])
    for i in range(first + 1, end):
        stripped = lines[i].strip()
        if stripped.startswith(f"{key}:") and _indent(lines[i]) > key_indent:
            return i
    return None


def wrap_prepush(lines: list[str], *, slug: str) -> PrepushResult:
    """Return the file with every wrappable pre-push `run:` wrapped and current."""
    located = _commands_map(lines)
    if located is None:
        return PrepushResult(lines=lines, skipped="no pre-push commands map")
    commands_at, map_indent = located
    out = list(lines)
    result = PrepushResult(lines=out)
    flow: list[str] = []
    entries = _entries(lines, commands_at, map_indent, flow)
    # Bottom up, so inserting a comment line never moves an entry not yet seen.
    for name, first, end in reversed(entries):
        _wrap_entry(out, result, name, first, end, slug=slug)
    result.changed.reverse()
    result.refused.reverse()
    result.refused.extend(flow)
    return result


def _wrap_entry(
    out: list[str],
    result: PrepushResult,
    name: str,
    first: int,
    end: int,
    *,
    slug: str,
) -> None:
    run_at = _property_line(out, first, end, "run")
    if run_at is None:
        result.refused.append(f"{name}: no run: line (a script: or a job is not wrapped)")
        return
    if not _COMMAND_NAME.match(name):
        result.refused.append(f"{name}: a command name needs [A-Za-z0-9_.-] only")
        return
    line = out[run_at]
    indent = line[: _indent(line)]
    value = line.strip()[len("run:") :].strip()
    wrapped = _WRAPPED.match(value)
    original = wrapped.group("original") if wrapped else value
    if not wrapped:
        reason = _unwrappable(value)
        if reason:
            result.refused.append(f"{name}: {reason}")
            return
    timeout_at = _property_line(out, first, end, "timeout")
    run_timeout = int(wrapped.group("timeout")) if wrapped and wrapped.group("timeout") else None
    if timeout_at is not None:
        raw = out[timeout_at].strip()[len("timeout:") :].strip()
        run_timeout = duration_seconds(raw)
        if run_timeout is None:
            result.refused.append(f"{name}: timeout {raw!r} is not a duration this can move")
            return
    expected = f"{indent}run: {render_run(slug, name, original, run_timeout)}"
    commented = run_at > 0 and out[run_at - 1].strip() == MANAGED_COMMENT
    if line == expected and commented and timeout_at is None:
        return
    # The timeout first: it may sit below run:, and a comment inserted above run:
    # would move it.
    if timeout_at is not None:
        timeout_line = out[timeout_at]
        out[timeout_at] = (
            f"{timeout_line[: _indent(timeout_line)]}{TIMEOUT_MOVED} {timeout_line.strip()}"
        )
    out[run_at] = expected
    if not commented:
        out.insert(run_at, f"{indent}{MANAGED_COMMENT}")
    result.changed.append(name)


def _unwrappable(value: str) -> str:
    if not value:
        return "an empty run:"
    if value[0] in "|>\"'":
        return "a block or quoted run: (move the command into a script)"
    if _SHELL_SYNTAX.search(value):
        return f"shell syntax in {value!r} (move the command into a script)"
    return ""
