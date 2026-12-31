#!/usr/bin/env python3
"""Refuse the commands an operator's own rule checks name (Agent Studio, Rules tab).

A check lists commands the way a person writes them, one a line: `git push`,
`npm publish`, `git push --force`. A command matches on its program, the words
that follow it, and the flags the line names, wherever the flags stand. Text that
only mentions the command, in a message or a heredoc, does not match.

**What the command acts on decides it.** Of 12 runs that ran `git push` or
`git merge` between 2026-11-29 and 2026-12-29, five did so in a repository they had
just made under the temp folder to try something, where nothing can be lost. So a
`git` command is let through when the repository it acts on is a throwaway one:
under a temp folder, not the run's own, and with no remote outside a temp folder.
A worktree of a real repository is not one, wherever it stands. Only `git` is
judged this way, because only `git` acts on the repository it is in: `npm publish`
publishes from anywhere.

`Walk` follows one command text: `cd`, `$(mktemp -d)`, `git init`, `git -C`,
subshells. What it cannot follow counts as the real repository.

The checks arrive in `RULE_CHECKS_ENV`, written when the run is launched, so an
edit applies from the next run. `services/agent_rules/matcher` counts past runs
with this same module. Like the other guards it reads command text: it stops an
agent that reaches for a command, not one set on hiding it.

Standard library only, Python 3.9: hooks run under the system `python3`.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING or __package__:
    from loregarden.agents.shared_stash_guard import (
        code_in,
        command_of,
        respond,
        scoped_commands,
    )
else:  # run as a hook script: its directory is on the path, the package is not
    from shared_stash_guard import (
        code_in,
        command_of,
        respond,
        scoped_commands,
    )

RULE_CHECKS_ENV = "LOREGARDEN_RULE_CHECKS"
#: The one answer to a break that lets the command run.
RECORD_ONLY = "record"

#: Builtins that only put a variable's assignment another way.
_DECLARES = frozenset({"export", "local", "readonly", "declare"})
_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)\Z", re.DOTALL)
_VARIABLE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
_KEYWORDS = frozenset({"then", "do", "else", "elif", "if", "while", "until", "!", "{", "time"})
#: Programs that run the command named in their own arguments.
_WRAPPERS = frozenset(
    "sudo env timeout gtimeout nohup nice command exec xargs stdbuf caffeinate "
    "npx uvx bunx uv poetry pnpm yarn".split()
)
_GIT_VALUE_OPTIONS = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}
)
_GIT_BINDINGS = frozenset({"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"})
_REMOTE_HOST = re.compile(r"[\w.-]+@[\w.-]+:")
#: Options of `git init` and `git clone` that take the next word as their value.
_REPO_VALUE_OPTIONS = frozenset(
    {"-b", "--initial-branch", "--branch", "-o", "--origin", "--depth", "--template", "--reference"}
)
_SHELL_OPERATORS = frozenset(";&|<>\n`")


# --- a line of a check -------------------------------------------------------------


def pattern_problem(line: str) -> str:
    """Why ``line`` cannot be a command to refuse, or ""."""
    try:
        words = shlex.split(line)
    except ValueError:
        return f"“{line}” has a quote that is not closed."
    if not words:
        return "Name a command."
    if _SHELL_OPERATORS & set(line) or "$(" in line:
        return f"“{line}” is more than one command. Put each on its own line."
    if words[0].startswith("-") or _ASSIGNMENT.match(words[0]):
        return f"“{line}” does not start with a command."
    return ""


def _has_flag(flag: str, words: list[str]) -> bool:
    if flag.startswith("--"):
        return any(fnmatchcase(word.split("=", 1)[0], flag) or word == flag for word in words)
    clusters = "".join(word[1:] for word in words if re.match(r"-[^-]", word))
    return flag in words or all(letter in clusters for letter in flag[1:])


def _words_match(pattern: list[str], words: list[str]) -> bool:
    """Whether ``words``, the command after its program, carry the rest of a line."""
    first_flag = next((i for i, word in enumerate(pattern) if word.startswith("-")), len(pattern))
    leading, rest = pattern[:first_flag], pattern[first_flag:]
    return any(
        all(
            _has_flag(want, words)
            if want.startswith("-")
            else any(fnmatchcase(word, want) for word in words[end:] if not word.startswith("-"))
            for want in rest
        )
        for end in _ends_of(leading, words)
    )


def _ends_of(leading: list[str], words: list[str]) -> set[int]:
    """Where ``words`` can have said ``leading``, options and their values left out.

    `gh -R owner/repo pr merge` says `pr merge`: which options take a value is
    each program's own, so the word after any of them may be one.
    """
    ends = {0}
    for want in leading:
        found: set[int] = set()
        for index in ends:
            while index < len(words):
                if not words[index].startswith("-"):
                    if fnmatchcase(words[index], want):
                        found.add(index + 1)
                    if index == 0 or not words[index - 1].startswith("-"):
                        break
                index += 1
        ends = found
    return ends


# --- where a command acts ----------------------------------------------------------


def _temp_roots() -> tuple[str, ...]:
    named = ("/tmp", "/var/tmp", "/var/folders", tempfile.gettempdir(), os.environ.get("TMPDIR"))
    return tuple({os.path.realpath(root) for root in named if root})


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _git(directory: str, *arguments: str) -> str | None:
    # GIT_DIR beats the directory; a hook inherits whatever the session exported.
    env = {key: value for key, value in os.environ.items() if key not in _GIT_BINDINGS}
    done = subprocess.run(
        ["git", "-C", directory, *arguments],
        env=env,
        capture_output=True,
        text=True,
        timeout=4,
        check=False,
    )
    return done.stdout if done.returncode == 0 else None


def repository_on_disk(directory: str) -> bool | None:
    """Whether the repository at ``directory`` is a throwaway one; None when there is none."""
    if not os.path.isdir(directory):
        return None
    common = _git(directory, "rev-parse", "--git-common-dir")
    if common is None:
        return None
    roots = _temp_roots()
    home = os.path.realpath(os.path.join(directory, common.strip()))
    if not any(_inside(home, root) for root in roots):
        return False
    remotes = _git(directory, "remote", "-v")
    if remotes is None:
        return False
    urls = [line.split("\t", 1)[1].rsplit(" ", 1)[0] for line in remotes.splitlines()]
    return not any(_leaves_temp(url, directory, roots) for url in urls)


def nothing_on_disk(directory: str) -> bool | None:
    """For a past run: what it made under a temp folder is gone, so its commands decide."""
    del directory
    return None


def _leaves_temp(url: str, directory: str, roots: tuple[str, ...]) -> bool:
    if url.startswith("file://"):
        url = url[len("file://") :]
    elif "://" in url or _REMOTE_HOST.match(url) or "$" in url:
        return True
    path = os.path.realpath(os.path.join(directory, os.path.expanduser(url)))
    return not any(_inside(path, root) for root in roots)


class _Git(NamedTuple):
    directory: str | None
    #: The subcommand and what follows it, `git`'s own options left out.
    words: list[str]


class Walk:
    """The commands of one run, each with whether it acts on a throwaway repository.

    One `Walk` for a run: a repository an earlier command made is still one it made.
    ``on_disk`` answers for a repository that stands now.
    """

    def __init__(
        self,
        repo: str,
        on_disk: Callable[[str], bool | None] = repository_on_disk,
    ) -> None:
        self._repo = os.path.realpath(repo) if repo else ""
        self._on_disk = on_disk
        self._roots = _temp_roots()
        #: Repositories the commands made: whether each is a throwaway one.
        self._made: dict[str, bool] = {}
        self._fresh = 0
        self._variables: dict[str, str | None] = {}
        #: What the last command printed, where that is a folder this can name.
        self._printed: tuple[tuple[int, ...], str | None] = ((), None)
        #: The folder the last text left the shell in.
        self.left_in: str | None = None

    def commands(self, text: str, cwd: str) -> Iterator[tuple[list[str], bool]]:
        """Each command ``text`` runs from its program on, and whether it is harmless."""
        self._variables = {}
        self.left_in = cwd or None
        yield from self._read(text, cwd or None)

    def _read(self, text: str, cwd: str | None) -> Iterator[tuple[list[str], bool]]:
        where: dict[tuple[int, ...], str | None] = {(): cwd}
        self._printed = ((), None)
        read, nested = scoped_commands(text)
        for scope, words in read:
            for depth in range(1, len(scope) + 1):
                where.setdefault(scope[:depth], where[scope[: depth - 1]])
            here = where[scope]
            bound, words = self._assigned(words, scope, here)
            if not words:
                continue
            printed: str | None = None
            program = os.path.basename(words[0])
            if program == "cd":
                where[scope] = self._entered(words, scope, here)
            elif program == "pwd":
                printed = here
            elif program == "mktemp":
                printed = self._new_folder(words)
            for tail in _programs(words):
                yield tail, self._acts_on_throwaway(tail, bound, scope, here)
            for code in code_in(words):
                yield from self._read(code, here)
            self._printed = (scope, printed)
        for code in nested:
            yield from self._read(code, where[()])
        self.left_in = where[()]  # the outermost text ends last, so its answer stays

    def _assigned(
        self, words: list[str], scope: tuple[int, ...], here: str | None
    ) -> tuple[bool, list[str]]:
        """Drop shell keywords and leading assignments; whether one of them binds `git`."""
        index = 0
        while index < len(words) and words[index] in _KEYWORDS:
            index += 1
        words = words[index:]
        if words and words[0] in _DECLARES:
            words = words[1:]
        bound = False
        found: dict[str, str | None] = {}
        index = 0
        while index < len(words):
            match = _ASSIGNMENT.match(words[index])
            if match is None:
                break
            bound = bound or match.group(1) in _GIT_BINDINGS
            found[match.group(1)] = self._path(match.group(2), scope, here)
            index += 1
        if index == len(words):  # set for what follows, not for one command
            self._variables.update(found)
        return bound or any(name in self._variables for name in _GIT_BINDINGS), words[index:]

    def _path(self, word: str, scope: tuple[int, ...], here: str | None) -> str | None:
        """The folder ``word`` names, or None when this cannot tell."""
        if "$()" in word:
            printed_in, printed = self._printed
            inside = len(printed_in) > len(scope) and printed_in[: len(scope)] == scope
            if word.count("$()") > 1 or not inside or printed is None:
                return None
            word = word.replace("$()", printed)

        def value(match: re.Match[str]) -> str:
            return self._variables.get(match.group(1) or match.group(2)) or "$"

        word = _VARIABLE.sub(value, word)
        if "$" in word:
            return None
        word = os.path.expanduser(word)
        if not os.path.isabs(word):
            if here is None:
                return None
            word = os.path.join(here, word)
        return os.path.realpath(word)

    def _entered(self, words: list[str], scope: tuple[int, ...], here: str | None) -> str | None:
        targets = [word for word in words[1:] if word not in ("-P", "-L", "--")]
        if not targets:
            return os.path.expanduser("~")
        return None if targets[0] == "-" else self._path(targets[0], scope, here)

    def _new_folder(self, words: list[str]) -> str | None:
        for word in words[1:]:
            if os.path.isabs(word) and not self._in_temp(os.path.realpath(word)):
                return None
        self._fresh += 1
        return os.path.join(os.path.realpath("/tmp"), f"mktemp.{os.getpid()}.{self._fresh}")

    def _in_temp(self, path: str) -> bool:
        return any(_inside(path, root) for root in self._roots)

    def _acts_on_throwaway(
        self, words: list[str], bound: bool, scope: tuple[int, ...], here: str | None
    ) -> bool:
        if os.path.basename(words[0]) != "git":
            return False
        git = self._git(words, bound, scope, here)
        if git.directory is None:
            return False
        self._note(git, scope)
        return self._is_throwaway(git.directory)

    def _git(self, words: list[str], bound: bool, scope: tuple[int, ...], here: str | None) -> _Git:
        directory = None if bound else here
        index = 1
        while index < len(words) and words[index].startswith("-"):
            option = words[index]
            value = words[index + 1] if index + 1 < len(words) else ""
            if option == "-C":
                directory = self._path(value, scope, directory)
            elif option.startswith(("--git-dir", "--work-tree")):
                return _Git(None, git_words(words))
            index += 2 if option in _GIT_VALUE_OPTIONS else 1
        return _Git(directory, words[index:])

    def _note(self, git: _Git, scope: tuple[int, ...]) -> None:
        """Remember a repository this command makes, or a remote it gives one."""
        if not git.words or git.directory is None:
            return
        subcommand, arguments = git.words[0], _operands(git.words[1:])
        here = git.directory
        if subcommand == "init":
            self._make(arguments[0] if arguments else ".", scope, here, throwaway=True)
        elif subcommand == "clone" and arguments:
            source = arguments[0]
            name = os.path.basename(source.rstrip("/"))
            name = name[: -len(".git")] if name.endswith(".git") else name
            harmless = not self._leaves(source, scope, here)
            self._make(arguments[1] if len(arguments) > 1 else name, scope, here, harmless)
        elif subcommand == "worktree" and arguments[:1] == ["add"] and len(arguments) > 1:
            self._make(arguments[1], scope, here, self._is_throwaway(here))
        elif self._names_real_remote(subcommand, arguments, scope, here):
            self._made[self._repository(here) or here] = False

    def _names_real_remote(
        self, subcommand: str, arguments: list[str], scope: tuple[int, ...], here: str
    ) -> bool:
        if subcommand == "remote" and arguments[:1] in (["add"], ["set-url"]):
            return any(self._leaves(url, scope, here) for url in arguments[2:])
        if subcommand in ("push", "pull", "fetch") and arguments:
            target = arguments[0]
            is_url = "/" in target or ":" in target or "$" in target or target.startswith(".")
            return is_url and self._leaves(target, scope, here)
        return False

    def _leaves(self, url: str, scope: tuple[int, ...], here: str) -> bool:
        if "$" in url:
            resolved = self._path(url, scope, here)
            return resolved is None or not self._in_temp(resolved)
        return _leaves_temp(url, here, self._roots)

    def _make(self, name: str, scope: tuple[int, ...], here: str, throwaway: bool) -> None:
        path = self._path(name, scope, here)
        if path is not None:
            self._made[path] = throwaway

    def _repository(self, directory: str) -> str | None:
        inside = [path for path in self._made if _inside(directory, path)]
        return max(inside, key=len) if inside else None

    def _is_throwaway(self, directory: str) -> bool:
        if not self._in_temp(directory) or (self._repo and _inside(directory, self._repo)):
            return False
        made = self._repository(directory)
        if made is not None and not self._made[made]:
            return False
        standing = self._on_disk(directory)
        return standing if standing is not None else made is not None


def _operands(words: list[str]) -> list[str]:
    found: list[str] = []
    skip = False
    for word in words:
        if skip:
            skip = False
        elif word in _REPO_VALUE_OPTIONS:
            skip = True
        elif not word.startswith("-"):
            found.append(word)
    return found


def git_words(words: list[str]) -> list[str]:
    """A `git` command from its subcommand on."""
    index = 1
    while index < len(words) and words[index].startswith("-"):
        index += 2 if words[index] in _GIT_VALUE_OPTIONS else 1
    return words[index:]


def _programs(words: list[str]) -> Iterator[list[str]]:
    """``words``, and each command a wrapper among them may run: `timeout 5 git push`."""
    yield words
    if os.path.basename(words[0]) in _WRAPPERS or (words[0].endswith(".sh") and "--" in words):
        for index in range(1, len(words)):
            if not words[index].startswith("-"):
                yield words[index:]


# --- judging a command -------------------------------------------------------------


class Break(NamedTuple):
    #: The line of the check it breaks.
    pattern: str
    #: The one command that breaks it, out of a text that may run many.
    command: str


def broken_pattern(walk: Walk, patterns: list[str], command: str, cwd: str) -> str:
    """The first of ``patterns`` that ``command`` breaks, or ""."""
    broken = first_break(walk, patterns, command, cwd)
    return broken.pattern if broken else ""


def first_break(walk: Walk, patterns: list[str], command: str, cwd: str) -> Break | None:
    """What ``command`` runs that one of ``patterns`` refuses."""
    wanted = [(line, _named(shlex.split(line))) for line in patterns]
    programs = {words[0] for _, words in wanted}
    walk.left_in = cwd or None
    # The walk also learns where the run went and which repositories it made.
    reads = [*(_plain(name) for name in programs), "git", "cd "]
    if not any(name in command for name in reads):
        return None
    broken: Break | None = None
    for words, harmless in walk.commands(command, cwd):
        if broken or harmless:
            continue
        program = os.path.basename(words[0])
        rest = git_words(words) if program == "git" else words[1:]
        for line, pattern in wanted:
            if fnmatchcase(program, pattern[0]) and _words_match(pattern[1:], rest):
                broken = Break(line, " ".join(words))
                break
    return broken


def _named(words: list[str]) -> list[str]:
    """A line with its program as a command's is read: `./scripts/deploy.sh` is `deploy.sh`."""
    return [os.path.basename(words[0]) or words[0], *words[1:]]


def _plain(name: str) -> str:
    """The longest part of a program name that holds no wildcard."""
    return max(re.split(r"[*?\[\]]", name), key=len)


_REASON = (
    "Blocked by a rule set in Agent Studio: `{pattern}` is refused in this run.\nRule: {rule}\n"
    "Do the rest of the work without it. If the work cannot be finished without it, say so in "
    "your report instead of finding another way to run it."
)
_UNREADABLE = (
    "Blocked: this run's rule checks could not be read ({why}), so no command can be checked "
    "against them. Say so in your report; a person has to fix it."
)


def denial(command: str, cwd: str, configured: str) -> str:
    """Why ``command`` is refused by the checks in ``configured``, or ""."""
    if not configured:
        return ""
    try:
        loaded = json.loads(configured)
        for check in loaded["checks"]:
            if check["on_break"] == RECORD_ONLY:
                continue
            pattern = broken_pattern(Walk(loaded["repo"]), check["patterns"], command, cwd)
            if pattern:
                return _REASON.format(pattern=pattern, rule=check["rule"])
    except (KeyError, TypeError, ValueError, OSError, RecursionError) as exc:
        # A check that crashes must not pass the command it was asked about.
        return _UNREADABLE.format(why=f"{type(exc).__name__}: {exc}")
    except subprocess.SubprocessError as exc:
        return _UNREADABLE.format(why=f"git did not answer: {exc}")
    return ""


def main(argv: list[str]) -> int:
    return respond(
        argv,
        lambda payload: denial(
            command_of(payload),
            payload.get("cwd") or os.getcwd(),
            os.environ.get(RULE_CHECKS_ENV, ""),
        ),
        name="rule_command_guard",
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
