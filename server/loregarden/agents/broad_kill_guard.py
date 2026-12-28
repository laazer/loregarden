#!/usr/bin/env python3
"""Refuse a `pkill` whose pattern reaches another session's push.

Every push on this machine runs the same `lefthook` and `capacity-run.sh`, from
any repository or worktree. On 2026-12-24 two sessions cleaned up a stuck push of
their own with `pkill -f "lefthook.*pre-push"` and `pkill -f "capacity-run.sh"`,
and each killed a blobert push as well. The victim sees `signal: terminated`,
with nothing to say who sent it, even when its suite passed.

Agents run `pkill` hundreds of times a week and nearly all of it is fair: a dev
server by its port, a script by its scratch path, a push by its branch. So this
asks what a pattern would *match*, not which words it contains: it is tried on
the command lines a stranger's push has running (`_STRANGERS`). A pattern that
matches one of those would match the real thing; one that names the session's own
branch, label or path matches none.

Refused, in any simple command the text would run (`sh -c`, `eval`, `$(…)`):

- `pkill`/`killall` with such a pattern, unless a process relation
  (`-P <pid>`, `-g`, `-s`, `-F <pidfile>`) limits it or the signal is 0;
- `pgrep` with one, when the same text kills what it prints
  (`kill $(pgrep …)`, `pgrep … | xargs kill`).

`kill <pid>` is always allowed. A `$VARIABLE` in a pattern counts as narrowing,
since nobody can read it. Like the stash guard it reads command text, so it stops
an agent that reaches for the command, not one set on hiding it in a script file.

Run by Claude Code (`--settings` from `cli_adapters`, `.claude/settings.json`,
the plugin's `hooks.json`) and, with ``--cursor``, by cursor-agent
(`cursor_plugin/`). `.claude/hooks/broad_kill_guard.py` is a symlink here, and
`tool_auto_approve` imports it, so there is one answer.

Standard library only, Python 3.9: hooks run under the system `python3`.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field

if __package__:
    from loregarden.agents.shared_stash_guard import command_of, respond, shell_commands
else:  # run as a hook script: its directory is on the path, the package is not
    from shared_stash_guard import (
        command_of,
        respond,
        shell_commands,
    )

#: What another session's push has running: process name, and full command line.
_STRANGERS = (
    ("git", "git push"),
    ("git", "git push -u origin feat/stranger"),
    ("git", "git push origin HEAD:refs/heads/feat/stranger"),
    ("lefthook", "/opt/stranger/bin/lefthook run pre-push origin git@github.com:stranger/repo.git"),
    (
        "bash",
        "bash /opt/stranger/.lefthook/scripts/capacity-run.sh pre-push server-tests "
        "--workspace stranger --push-command server-tests -- task hooks:stranger",
    ),
    (
        "bash",
        "bash /opt/stranger/scripts/loregarden-cli.sh capacity run "
        "--label pre-push server-tests · stranger@feat/stranger",
    ),
    (
        "python3.11",
        "/opt/stranger/bin/python -m loregarden.cli capacity run "
        "--label pre-push server-tests · stranger@feat/stranger",
    ),
    ("task", "task hooks:stranger"),
    ("bash", "bash .lefthook/scripts/server-tests.sh"),
    ("bash", "bash .lefthook/scripts/client-tests.sh"),
    ("bash", "bash .lefthook/scripts/py-tests.sh"),
    ("bash", "bash .lefthook/scripts/godot-tests.sh"),
    ("python3.11", "/opt/stranger/.venv/bin/python -m pytest -q -n 4 tests/test_stranger.py"),
    ("python3.11", "/opt/stranger/.venv/bin/python /opt/stranger/.venv/bin/pytest -q -n 4"),
    ("node", "node /opt/stranger/node_modules/.bin/jest --changedSince=origin/main"),
    ("Godot", "/Applications/Godot.app/Contents/MacOS/Godot --headless -s tests/run_tests.gd"),
)

#: Programs that take these words as text to look for or print, or run them on
#: another machine, where this one's pushes are not.
_NOT_RUN_HERE = frozenset(
    {"grep", "rg", "ag", "git", "echo", "printf", "cat", "sed", "awk", "which", "man", "type"}
    | {"ssh", "docker", "kubectl", "gcloud"}
)
_SIGNAL = re.compile(r"-(?:SIG)?[A-Z][A-Z0-9]{2,}\Z|-\d+\Z")
#: A value only the shell knows: `$S`, `${S}`, and what the reader leaves of `$(…)`.
_UNKNOWN = re.compile(r"\$(?:\w+|\{[^}]*\}|\(\))")
_SUBSTITUTION = "$()"

#: Short options of `pkill`/`pgrep` that take a value, and the long ones that do.
_VALUE_SHORTS = frozenset("PgsFGUutdr")
_VALUE_LONGS = {
    "--parent": "P",
    "--pgroup": "g",
    "--session": "s",
    "--pidfile": "F",
    "--group": "G",
    "--uid": "U",
    "--euid": "u",
    "--terminal": "t",
    "--delimiter": "d",
    "--runstates": "r",
    "--signal": "",
}
_FLAG_LONGS = {
    "--full": "f",
    "--exact": "x",
    "--inverse": "v",
    "--ignore-case": "i",
    "--list-name": "l",
    "--list-full": "a",
}
#: Those that limit the match to processes the caller can name.
_RELATIONS = frozenset("PgsF")
#: `killall` options that take the next word as their value.
_KILLALL_VALUES = frozenset({"-u", "-t", "-c", "--user"})

_REASON = (
    "Blocked: `{form}` reaches other sessions. Every repository and worktree on this machine runs "
    "the same push hooks, queue wrapper and test runners, so this pattern matches their processes "
    "too, and kills a push that is not yours (it cost blobert two on 2026-12-24). Stop only what "
    "you started: stop the background task, or `kill <pid>` with the pid you were given; "
    "`pkill -P <pid>` stops its children. If you have lost the pid, `pgrep -fl <pattern>` lists "
    "candidates and `lsof -a -p <pid> -d cwd` shows which worktree each one runs in. A pattern "
    "that also names your own branch, label or worktree path is allowed."
)


@dataclass
class _Match:
    """What one `pkill`, `pgrep` or `killall` selects."""

    patterns: list[str] = field(default_factory=list)
    flags: set[str] = field(default_factory=set)
    signal: str = ""

    def reaches_a_stranger(self) -> bool:
        if self.flags & _RELATIONS or self.signal == "0":
            return False
        if not self.patterns:
            return False
        return any(self._selects(name, line) for name, line in _STRANGERS)

    def _selects(self, name: str, line: str) -> bool:
        subject = line if "f" in self.flags else name
        matched = any(self._matches(pattern, subject) for pattern in self.patterns)
        return matched != ("v" in self.flags)

    def _matches(self, pattern: str, subject: str) -> bool:
        case = re.IGNORECASE if "i" in self.flags else 0
        try:
            readable = re.compile(_UNKNOWN.sub("\0", pattern), case)
        except re.error:  # silent-ok: pkill refuses a malformed pattern too, and kills nothing
            return False
        search = readable.fullmatch if "x" in self.flags else readable.search
        return search(subject) is not None


def _pkill_match(arguments: list[str]) -> _Match:
    """Read the arguments of `pkill` or `pgrep`."""
    match = _Match()
    words = iter(arguments)
    for word in words:
        if word == "--":
            match.patterns.extend(words)
        elif not word.startswith("-") or word == "-":
            match.patterns.append(word)
        elif _SIGNAL.match(word):
            match.signal = word[1:]
        elif word.startswith("--"):
            _read_long(match, word, words)
        else:
            _read_shorts(match, word[1:], words)
    return match


def _read_long(match: _Match, word: str, rest: Iterator[str]) -> None:
    name, attached, value = word.partition("=")
    if name in _VALUE_LONGS:
        value = value if attached else next(rest, "")
        if name == "--signal":
            match.signal = value
        else:
            match.flags.add(_VALUE_LONGS[name])
    elif name in _FLAG_LONGS:
        match.flags.add(_FLAG_LONGS[name])


def _read_shorts(match: _Match, cluster: str, rest: Iterator[str]) -> None:
    for offset, char in enumerate(cluster):
        match.flags.add(char)
        if char in _VALUE_SHORTS:
            if offset == len(cluster) - 1:
                next(rest, "")
            return


def _killall_match(arguments: list[str]) -> _Match:
    """Read the arguments of `killall`, which takes whole process names, or with `-m` patterns."""
    match = _Match(flags={"x"})
    words = iter(arguments)
    for word in words:
        if word in _KILLALL_VALUES:
            next(words, "")
        elif word in ("-m", "-r", "--regexp"):
            match.flags.discard("x")
        elif _SIGNAL.match(word):
            match.signal = word[1:]
        elif not word.startswith("-"):
            match.patterns.append(word)
    return match


_READERS_OF = {"pkill": _pkill_match, "pgrep": _pkill_match, "killall": _killall_match}


def _selection(words: list[str]) -> tuple[str, _Match] | None:
    """The process-selecting program among one command's words, and what it selects.

    Anywhere among them, so a wrapper (`sudo pkill …`, `timeout 5 pkill …`)
    hides nothing.
    """
    if os.path.basename(words[0]) in _NOT_RUN_HERE:
        return None
    for index, word in enumerate(words):
        program = os.path.basename(word)
        if program in _READERS_OF:
            return program, _READERS_OF[program](words[index + 1 :])
    return None


def _kills_what_is_printed(words: list[str]) -> bool:
    """Whether this command kills the pids another one prints: `kill $(…)`, `xargs kill`."""
    names = [os.path.basename(word) for word in words]
    if "kill" not in names:
        return False
    kill = names.index("kill")
    if "-0" in words[kill:]:
        return False
    return "xargs" in names[:kill] or any(_SUBSTITUTION in word for word in words[kill + 1 :])


def _broad_form(commands: list[list[str]]) -> str:
    """The first command that would kill a stranger's process, or ""."""
    kills_printed = any(map(_kills_what_is_printed, commands))
    for words in commands:
        selection = _selection(words)
        if selection is None:
            continue
        program, match = selection
        # With `-l` or `-a` it prints names beside the pids: a look, not a list to kill.
        if program == "pgrep" and (not kills_printed or match.flags & {"l", "a"}):
            continue
        if match.reaches_a_stranger():
            return " ".join(words)
    return ""


def denial(command: str) -> str:
    """Why ``command`` is refused, or "" when it is not."""
    if not any(program in command for program in _READERS_OF):
        return ""
    try:
        form = _broad_form(list(shell_commands(command)))
    except RecursionError:
        # Hundreds of nested `$(`: nothing an agent writes to get work done, and
        # nothing this can vouch for. Split up, the command is read normally.
        form = "<nested too deeply to read>"
    return _REASON.format(form=form) if form else ""


def main(argv: list[str]) -> int:
    return respond(argv, lambda payload: denial(command_of(payload)), name="broad_kill_guard")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
