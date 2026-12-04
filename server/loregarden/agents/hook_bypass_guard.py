#!/usr/bin/env python3
"""Refuse a git command that skips this repository's hooks.

The gates run as git hooks (lefthook), and a gate an agent trips is part of its
change (CLAUDE.md, "A gate you tripped is yours to fix"). On 2026-12-04 the
triage chat agent committed in a blobert worktree with `LEFTHOOK=0 git commit`.
Its prompt already forbade it, and the permission bridge's policy caught only
`--no-verify`/`-n`, and a chat turn runs with `bypassPermissions`, so the bridge
never saw it. This is enforced where the command is issued.

Refused, in any simple command the text would run (`sh -c`, `eval`, `$(…)`):

- `--no-verify` (or an abbreviation git accepts) on `git commit`, `push`,
  `merge`, `am`, `rebase`, `cherry-pick`, `revert`; `-n` on `git commit`, alone or in a cluster;
- `LEFTHOOK` set to anything but `1`/`true`, or `LEFTHOOK_EXCLUDE` set at all,
  by a prefix assignment, `env`, or `export`/`declare`/`typeset`/`readonly`/`local`;
- `git -c core.hooksPath=…`.

A word that only mentions them (`grep LEFTHOOK lefthook.yml`, a commit message
that says `LEFTHOOK=0`) is not an assignment and passes. Like the stash guard
it reads command text, so it stops an agent that reaches for the command, not
one set on hiding it in a script file.

Run by Claude Code (`--settings` from `cli_adapters`, `.claude/settings.json`,
the plugin's `hooks.json`) and, with ``--cursor``, by cursor-agent
(`cursor_plugin/`). `.claude/hooks/hook_bypass_guard.py` is a symlink here, and
`tool_auto_approve` imports it, so there is one answer.

Standard library only, Python 3.9: hooks run under the system `python3`.
"""

from __future__ import annotations

import os
import re
import shlex
import sys

if __package__:
    from loregarden.agents.shared_stash_guard import command_of, respond, shell_commands
else:  # run as a hook script: its directory is on the path, the package is not
    from shared_stash_guard import (
        command_of,
        respond,
        shell_commands,
    )

#: Options of `git` itself that take the next word as their value.
_GIT_VALUE_OPTIONS = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}
)
#: Subcommands whose `--no-verify` skips a hook.
_NO_VERIFY_SUBCOMMANDS = frozenset(
    {"commit", "push", "merge", "am", "rebase", "cherry-pick", "revert"}
)
#: Short options of `git commit` that take a value: the rest of the cluster, or the next word.
_COMMIT_VALUE_SHORTS = frozenset("mFcCtuS")
#: Of those, the ones whose value is optional and only ever attached.
_COMMIT_ATTACHED_ONLY = frozenset("uS")
_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)\Z", re.DOTALL)
_DECLARERS = frozenset({"export", "declare", "typeset", "readonly", "local"})
#: Programs that take these words as text to look for or print, not to set.
_READERS = frozenset({"grep", "rg", "ag", "echo", "printf", "cat", "sed", "awk", "less", "head"})
#: `env` options that take the next word as their value.
_ENV_VALUE_OPTIONS = frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"})

#: What an unclosed quote cannot hide: the shell's reading is unknown, so fail closed.
_UNREADABLE_NAMES = re.compile(r"--no-verify|LEFTHOOK(?:_EXCLUDE)?=\S*")

_REASON = (
    "Blocked: `{form}` skips this repository's git hooks. The gates are the hooks, and a gate "
    "your change trips is part of your change: fix what it reports and commit again. Never "
    "--no-verify, LEFTHOOK=0, LEFTHOOK_EXCLUDE or core.hooksPath. If a gate is wrong, say which "
    "and why in your report instead of going around it."
)


def _disables_lefthook(name: str, value: str) -> bool:
    if name == "LEFTHOOK":
        return value not in ("1", "true")
    return name == "LEFTHOOK_EXCLUDE"


def _assignment_form(word: str) -> str:
    match = _ASSIGNMENT.match(word)
    if match and _disables_lefthook(match.group(1), match.group(2)):
        return word
    return ""


def _env_assignments(words: list[str]) -> str:
    """The first disabling assignment among the words that follow an `env`."""
    index = 0
    while index < len(words):
        word = words[index]
        if word in _ENV_VALUE_OPTIONS:
            index += 2
            continue
        if word.startswith("-"):
            index += 1
            continue
        if not _ASSIGNMENT.match(word):
            return ""
        form = _assignment_form(word)
        if form:
            return form
        index += 1
    return ""


def _variable_form(words: list[str]) -> str:
    """A disabling LEFTHOOK assignment in one simple command, or ""."""
    index = 0
    while index < len(words) and _ASSIGNMENT.match(words[index]):
        form = _assignment_form(words[index])
        if form:
            return form
        index += 1
    rest = words[index:]
    if not rest or os.path.basename(rest[0]) in _READERS:
        return ""
    if rest[0] in _DECLARERS:
        return next(filter(None, map(_assignment_form, rest[1:])), "")
    for position, word in enumerate(rest):
        if os.path.basename(word) == "env":  # also behind a wrapper: `timeout 5 env …`
            form = _env_assignments(rest[position + 1 :])
            if form:
                return form
    return ""


def _is_no_verify(word: str) -> bool:
    name = word.split("=", 1)[0]
    return len(name) >= len("--no-veri") and "--no-verify".startswith(name)


def _commit_short_skips_hooks(words: list[str]) -> bool:
    """Whether `git commit`'s arguments carry `-n`, alone or in a cluster like `-anm msg`."""
    index = 0
    while index < len(words):
        word = words[index]
        index += 1
        if word == "--":
            return False
        if not word.startswith("-") or word.startswith("--") or word == "-":
            continue
        for offset, char in enumerate(word[1:], start=1):
            if char == "n":
                return True
            if char in _COMMIT_VALUE_SHORTS:
                if offset == len(word) - 1 and char not in _COMMIT_ATTACHED_ONLY:
                    index += 1  # its value is the next word: `-m "-n fix"`
                break
    return False


def _git_form(words: list[str]) -> str:
    """The hook-skipping part of each `git …` among one command's words, or ""."""
    for index, word in enumerate(words):
        if os.path.basename(word) != "git":
            continue
        position = index + 1
        while position < len(words) and words[position].startswith("-"):
            option = words[position]
            value = words[position + 1] if position + 1 < len(words) else ""
            if option == "-c" and value.lower().startswith("core.hookspath="):
                return f"git -c {value}"
            position += 2 if option in _GIT_VALUE_OPTIONS else 1
        if position >= len(words):
            continue
        subcommand, arguments = words[position], words[position + 1 :]
        if subcommand not in _NO_VERIFY_SUBCOMMANDS:
            continue
        no_verify = next(filter(_is_no_verify, arguments), "")
        if no_verify:
            return f"git {subcommand} {no_verify}"
        if subcommand == "commit" and _commit_short_skips_hooks(arguments):
            return "git commit -n"
    return ""


def _unreadable_form(command: str) -> str:
    """For text with an unclosed quote: a bypass it plainly names, or ""."""
    try:
        shlex.split(command)
    except ValueError:
        named = _UNREADABLE_NAMES.search(command)
        return named.group(0) if named else ""
    return ""


def denial(command: str) -> str:
    """Why ``command`` is refused, or "" when it is not."""
    if "git" not in command and "LEFTHOOK" not in command:
        return ""
    try:
        for words in shell_commands(command):
            form = _variable_form(words) or _git_form(words)
            if form:
                return _REASON.format(form=form)
    except RecursionError:
        # Hundreds of nested `$(`: nothing an agent writes to get work done, and
        # nothing this can vouch for. Split up, the command is read normally.
        return _REASON.format(form="<nested too deeply to read>")
    form = _unreadable_form(command)
    return _REASON.format(form=form) if form else ""


def main(argv: list[str]) -> int:
    return respond(argv, lambda payload: denial(command_of(payload)), name="hook_bypass_guard")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
