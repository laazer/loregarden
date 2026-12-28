"""Searches that read most of the repository, recovered from the CLI transcript.

A stage has a declared document budget (`services/retrieval_budget.py`) and an
index that resolves a name without opening a file. A recursive grep over the
whole tree voids both, so each one is recorded on the run
(`AgentRun.tree_scans_json`) with the files it covered: a count across runs
rather than an opinion about one transcript.

`shell_reads` answers which files a command named and drops the directories it
searched; this answers how much of the tree a search covered and drops the
rest. The two lean opposite ways. `shell_reads` may over-read, because its
caller refuses a pass on no evidence at all. This one under-reads: a recorded
scan is a claim about a run, so a scope it cannot resolve (`$DIR` from a
subshell, a loop variable) is left out rather than guessed at.

What it does not see: `find … | xargs grep`, a script that walks the tree, and
a search of some other checkout.
"""

from __future__ import annotations

import json
import logging
import os
import posixpath
import re
import shlex
import subprocess
from bisect import bisect_left
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from loregarden.agents.executors.read_paths import (
    TranscriptEvent,
    commands_from_event,
    search_scopes_from_event,
)
from loregarden.models.domain import AgentRun, utcnow
from loregarden.services.git.git_subprocess import run_git
from pydantic import ValidationError
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: A search covering at least this share of the tracked files is a tree scan.
#: In this repository that is the root, `server/` (56%), and the source and test
#: packages named together; `client/src/` (35%) and below is a scoped search.
TREE_SCAN_SHARE = 1 / 2

#: Most scans kept for one run. A list at the cap may be incomplete.
MAX_TREE_SCANS = 200

#: Longest command text stored with a scan.
_MAX_COMMAND_CHARS = 300

_GIT_TIMEOUT_SECONDS = 30

#: Words that may stand in front of the command they run.
_PREFIX_WORDS = frozenset(
    {"do", "then", "else", "if", "while", "until", "!", "{", "time", "command", "nohup"}
)
_ASSIGNMENT = re.compile(r"^([A-Za-z_]\w*)=(.*)$", re.S)
_VARIABLE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n.*?(?:^\s*\2\s*$|\Z)", re.S | re.M)
_COMMENT_LINE = re.compile(r"^\s*#.*$", re.M)
_GLOB = re.compile(r"[*?\[]")

#: Short options that take a value, per command.
_GREP_VALUES = frozenset("efmABCdD")
_RG_VALUES = frozenset("efgtTmABCMjrE")
#: Long options that take the next argument as their value when no `=` is given.
_LONG_VALUES = frozenset(
    {
        "--regexp",
        "--file",
        "--glob",
        "--iglob",
        "--type",
        "--type-not",
        "--max-count",
        "--context",
        "--after-context",
        "--before-context",
        "--max-depth",
        "--max-columns",
        "--threads",
        "--replace",
        "--encoding",
        "--sort",
    }
)


@dataclass(frozen=True)
class TreeScan:
    """One search and how much of the repository it covered."""

    command: str
    #: The directories searched, repo-relative; "." is the root.
    scope: str
    #: Tracked files under the scope. `--include` and friends open fewer.
    files: int
    tree_files: int


@dataclass(frozen=True)
class TrackedTree:
    """The repository's tracked files, able to say how many a directory holds."""

    root: str
    paths: tuple[str, ...]

    @classmethod
    def of(cls, root: str | Path, paths: Iterable[str]) -> TrackedTree:
        return cls(root=os.path.normpath(root), paths=tuple(sorted(paths)))

    def span(self, scope: str) -> range:
        """Indexes of the tracked files at or under *scope* (`.` is all of them)."""
        if scope == ".":
            return range(len(self.paths))
        # "0" is the character after "/", so this bounds `scope/…` exactly.
        start = bisect_left(self.paths, f"{scope}/")
        return range(start, bisect_left(self.paths, f"{scope}0"))

    def relative(self, absolute: str) -> str | None:
        """*absolute* relative to the root; "." when it holds the root; else None."""
        if absolute == self.root or self.root.startswith(absolute.rstrip("/") + "/"):
            return "."
        prefix = self.root + "/"
        return absolute[len(prefix) :] if absolute.startswith(prefix) else None

    def locate(self, raw: str, cwd: str) -> str | None:
        """The absolute path *raw* names from *cwd*, or from the root when that is empty.

        The working directory is carried between commands by inference, so a
        relative path that finds nothing under it is tried from the root before
        it is given up on.
        """
        raw = os.path.expanduser(raw)
        for base in (cwd, self.root):
            absolute = posixpath.normpath(posixpath.join(base, raw))
            relative = self.relative(absolute)
            if relative is not None and len(self.span(relative)):
                return absolute
        return None


@dataclass
class _Shell:
    """What carries from one shell segment to the next."""

    tree: TrackedTree
    cwd: str
    variables: dict[str, str] = field(default_factory=dict)

    def expand(self, token: str) -> str | None:
        """*token* with its known variables filled in; None when one is unknown."""
        expanded = _VARIABLE.sub(
            lambda found: self.variables.get(found[1] or found[2], found[0]), token
        )
        return None if "$" in expanded or "`" in expanded else expanded

    def assign(self, name: str, value: str) -> None:
        expanded = self.expand(value)
        if expanded is None:
            self.variables.pop(name, None)
        else:
            self.variables[name] = expanded

    def change_directory(self, args: list[str]) -> None:
        target = self.expand(args[0]) if args else None
        if target is None:
            return
        self.cwd = self.tree.locate(target, self.cwd) or posixpath.normpath(
            posixpath.join(self.cwd, os.path.expanduser(target))
        )


def _tokens(command: str) -> Iterator[str]:
    """Shell words and operators, quotes honoured, so a `|` inside a pattern is text.

    An unbalanced quote ends the reading where it starts: what came before it is
    still known, and what follows is not.
    """
    text = _HEREDOC.sub(lambda found: f"{found[3]}\n", command.replace("\\\n", " "))
    lexer = shlex.shlex(_COMMENT_LINE.sub("", text), posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        yield from lexer
    except ValueError:  # silent-ok: an unbalanced quote; the words before it were already read
        return


def _segments(command: str) -> Iterator[tuple[list[str], bool]]:
    """Each simple command's words, and whether a pipe feeds it."""
    words: list[str] = []
    piped = False
    skip_target = False
    for token in _tokens(command):
        if not set(token) <= set("();<>|&\n"):
            if not skip_target:
                words.append(token)
            skip_target = False
            continue
        if "<" in token or ">" in token:
            if words and words[-1].isdigit():
                words.pop()
            skip_target = True
            continue
        if words:
            yield words, piped
        words, piped, skip_target = [], token.strip("\n") in {"|", "|&"}, False
    if words:
        yield words, piped


@dataclass
class _Arguments:
    positionals: list[str] = field(default_factory=list)
    flags: set[str] = field(default_factory=set)

    @property
    def paths(self) -> list[str]:
        """The positionals after the pattern, which `-e` and `-f` supply instead."""
        named = self.flags & {"e", "f", "--regexp", "--file"}
        return self.positionals if named else self.positionals[1:]


def _arguments(args: list[str], value_letters: frozenset[str]) -> _Arguments:
    parsed = _Arguments()
    rest = iter(args)
    for arg in rest:
        if arg == "--":
            parsed.positionals.extend(rest)
        elif arg.startswith("--"):
            name, equals, _ = arg.partition("=")
            parsed.flags.add(name)
            if name in _LONG_VALUES and not equals:
                next(rest, None)
        elif arg.startswith("-") and len(arg) > 1:
            for index, letter in enumerate(arg[1:], start=2):
                parsed.flags.add(letter)
                if letter in value_letters:
                    if index == len(arg):
                        next(rest, None)
                    break
        else:
            parsed.positionals.append(arg)
    return parsed


def _directory_of(path: str, *, crosses_directories: bool) -> str | None:
    """The directory a glob selects from, or None when it does not select trees.

    Git matches a pathspec's `*` across `/`, so `server/*.py` is all of
    `server/`. The shell does not: only a bare trailing `*` names whole trees.
    """
    found = _GLOB.search(path)
    if found is None:
        return path
    head, _, tail = path.rpartition("/")
    if not crosses_directories and (tail not in {"*", "**"} or _GLOB.search(head)):
        return None
    prefix = path[: found.start()]
    return prefix.rpartition("/")[0] or ("/" if prefix.startswith("/") else ".")


@dataclass(frozen=True)
class _Search:
    """One recursive content search: what it was pointed at, and from where."""

    paths: list[str]
    cwd: str
    is_git: bool = False


def _git_search(words: list[str], shell: _Shell) -> _Search | None:
    """`git grep`, with the directory `-C` gives it; None for any other git command."""
    cwd = shell.cwd
    rest = words[1:]
    while rest and rest[0].startswith("-"):
        if rest[0] == "-C" and len(rest) > 1:
            target = shell.expand(rest[1])
            if target is None:
                return None
            cwd = shell.tree.locate(target, cwd) or target
        rest = rest[2:] if rest[0] in {"-C", "-c"} else rest[1:]
    if not rest or rest[0] != "grep":
        return None
    return _Search(_arguments(rest[1:], _GREP_VALUES).paths, cwd, is_git=True)


def _search(words: list[str], piped: bool, shell: _Shell) -> _Search | None:
    """The recursive search *words* run, or None when they run anything else."""
    verb = posixpath.basename(words[0])
    if verb == "git":
        return _git_search(words, shell)
    if verb in {"grep", "egrep", "fgrep"}:
        parsed = _arguments(words[1:], _GREP_VALUES)
        recursive = parsed.flags & {"r", "R", "--recursive", "--dereference-recursive"}
        return _Search(parsed.paths, shell.cwd) if recursive else None
    if verb == "rg":
        parsed = _arguments(words[1:], _RG_VALUES)
        # `--files` lists names, and a pipe with no path is what rg reads instead.
        reads_tree = "--files" not in parsed.flags and (parsed.paths or not piped)
        return _Search(parsed.paths, shell.cwd) if reads_tree else None
    return None


def _scopes(search: _Search, shell: _Shell) -> list[str]:
    """The absolute directories a search covers, leaving out any it cannot resolve."""
    found: list[str] = []
    unresolved = False
    for path in search.paths:
        expanded = shell.expand(path)
        directory = expanded and _directory_of(
            expanded.removeprefix("./") or ".", crosses_directories=search.is_git
        )
        located = directory and shell.tree.locate(directory, search.cwd)
        if located:
            found.append(located)
        elif expanded is None or not search.is_git:
            unresolved = True
        # Otherwise it is git's revision argument, which names no scope.
    if found or unresolved:
        return found
    here = shell.tree.locate(".", search.cwd)
    return [here] if here else []


def _command_words(segment: list[str], shell: _Shell) -> list[str]:
    """*segment* from the command it runs on, its leading assignments kept in *shell*."""
    words = list(segment)
    while words and (words[0] in _PREFIX_WORDS or _ASSIGNMENT.match(words[0])):
        assignment = _ASSIGNMENT.match(words.pop(0))
        if assignment:
            shell.assign(assignment[1], assignment[2])
    return words[2:] if words and words[0] == "timeout" else words


def _judge(command: str, scopes: Iterable[str], tree: TrackedTree) -> TreeScan | None:
    """The scan *scopes* amount to, or None when they cover too little of the tree."""
    relative = sorted({scope for raw in scopes if (scope := tree.relative(raw))})
    covered: set[int] = set()
    for scope in relative:
        covered.update(tree.span(scope))
    if not covered or len(covered) < TREE_SCAN_SHARE * len(tree.paths):
        return None
    return TreeScan(
        command=command[:_MAX_COMMAND_CHARS],
        scope=" ".join(relative),
        files=len(covered),
        tree_files=len(tree.paths),
    )


def scans_in_command(command: str, tree: TrackedTree, cwd: str = "") -> tuple[list[TreeScan], str]:
    """The tree scans in one shell command, and the directory it leaves the shell in."""
    shell = _Shell(tree=tree, cwd=cwd or tree.root)
    scans: list[TreeScan] = []
    for segment, piped in _segments(command):
        words = _command_words(segment, shell)
        if words and words[0] == "cd":
            shell.change_directory(words[1:])
            continue
        search = _search(words, piped, shell) if words else None
        scan = _judge(" ".join(words), _scopes(search, shell), tree) if search else None
        if scan:
            scans.append(scan)
    return scans, shell.cwd


def _events(stdout: str) -> Iterator[TranscriptEvent]:
    for line in stdout.splitlines():
        if not line.lstrip().startswith("{"):
            continue
        try:
            yield TranscriptEvent.model_validate_json(line)
        except ValidationError:  # silent-ok: not a tool call; the same skip as extract_read_paths
            continue


def _may_search(stdout: str) -> bool:
    """Whether the run searched at all, so one that did not costs no git process.

    Loose on purpose: a command that only mentions a search tool gets the full look.
    """
    return any(
        search_scopes_from_event(event)
        or any(tool in command for command in commands_from_event(event) for tool in ("grep", "rg"))
        for event in _events(stdout)
    )


def extract_tree_scans(stdout: str, tree: TrackedTree) -> list[TreeScan]:
    """Every tree scan a transcript shows, in the order they ran.

    Claude's shell keeps its directory from one call to the next, so its `cd`
    carries; Cursor and Codex start each command at the root.
    """
    scans: list[TreeScan] = []
    cwd = tree.root
    for event in _events(stdout):
        carries = event.message is not None
        for command in commands_from_event(event):
            found, left_in = scans_in_command(command, tree, cwd if carries else "")
            scans.extend(found)
            cwd = left_in if carries else cwd
        for scope in search_scopes_from_event(event):
            located = tree.locate(scope or ".", cwd)
            scan = _judge(f"Grep {scope or '.'}", [located] if located else [], tree)
            if scan:
                scans.append(scan)
    return scans


def tracked_tree(repo_root: Path) -> TrackedTree | None:
    """The checkout's tracked files, or None (logged) when git cannot list them."""
    try:
        listed = run_git(
            ["ls-files", "-z"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        logger.warning("could not list the tracked files of %s", repo_root, exc_info=True)
        return None
    return TrackedTree.of(repo_root, filter(None, listed.stdout.split("\0")))


def record_tree_scans(session: Session, run: AgentRun, stdout: str, repo_root: Path) -> None:
    """Store the run's tree scans, and stamp that the recorder ran.

    An unreadable checkout leaves the stamp unset, so "nobody could look" stays
    apart from "this run scanned nothing".
    """
    scans: list[TreeScan] = []
    if _may_search(stdout):
        tree = tracked_tree(repo_root)
        if tree is None:
            return
        scans = extract_tree_scans(stdout, tree)
    if len(scans) > MAX_TREE_SCANS:
        logger.warning(
            "run %s made %d tree scans, above the %d cap; the stored list is truncated",
            run.run_code,
            len(scans),
            MAX_TREE_SCANS,
        )
    run.tree_scans_json = json.dumps([vars(scan) for scan in scans[:MAX_TREE_SCANS]])
    run.tree_scans_recorded_at = utcnow()
    session.add(run)
    session.commit()
