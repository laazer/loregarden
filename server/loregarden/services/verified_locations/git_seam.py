"""The one live git seam the brief has, and the two questions it asks it.

Everything here goes through `services.git.git_subprocess.run_git`, which is the
only place in this server allowed to build a raw git argv (the
`py-git-subprocess` gate enforces it, and GIT_DIR overrides `cwd`, so a bare
`subprocess.run(["git", ...])` would search whichever repository this process's
parent was bound to).

Three things about `git grep` are load-bearing and all three are invisible at
the call site:

1. **`\\b` is silently inert under `-E`.** git's POSIX ERE engine has no
   word-boundary escape, so `-E "^def run_git\\b"` matches nothing and exits 1 —
   indistinguishable from "that symbol is not in this tree". Verified live on
   this tree: the same pattern under `-P` finds
   `server/loregarden/services/git/git_subprocess.py`. The anchored predicate
   therefore runs under `-P`, never `-E`.
2. **Exit 1 is "no match", not a failure.** Anything above 1 is a failure and is
   raised as one. Collapsing the two would make a tree where every symbol is
   missing and a git that could not run produce the same brief.
3. **The exclusions are a pathspec on the invocation, not a filter on the
   results.** A post-filter still pays to read every documentation hit, and
   still lets one through a truncated result.

Both questions are asked in ONE invocation across every candidate name. A grep
per name is the cost this whole feature exists to avoid.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

from loregarden.services.git.git_subprocess import run_git

#: Extensions R3 keeps out of usage pins and test-file discovery.
EXCLUDED_GLOBS = (
    "*.md",
    "*.json",
    "*.yaml",
    "*.yml",
    "*.toml",
    "*.lock",
    "*.cfg",
    "*.ini",
    "*.txt",
)
#: Trees R3 keeps out, for the same reason.
EXCLUDED_TREES = (
    "docs/",
    "agent_context/",
    "project_board/",
    "node_modules/",
    ".lefthook/",
)

#: `git grep` exits 1 when the pattern matched nothing. That is an answer.
NO_MATCH_EXIT = 1

#: The anchored-definition predicates, one per language R1's candidates can
#: name. `{names}` is filled with an escaped alternation of every candidate, so
#: the whole set costs one invocation.
PY_DEFINITION = r"^\s*(?:async def|def|class)\s+(?:{names})\b"
TS_DEFINITION = (
    r"^\s*(?:export\s+)?(?:default\s+)?"
    r"(?:const|let|function|class|type|interface|enum)\s+(?:{names})\b"
)

#: The same two predicates with the name captured, applied to the hit's own
#: text to learn which candidate a line defines. git tells us the line matched;
#: it does not tell us which of the alternation matched it.
_PY_CAPTURE = re.compile(r"^\s*(?:async def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
_TS_CAPTURE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?"
    r"(?:const|let|function|class|type|interface|enum)\s+([A-Za-z_][A-Za-z0-9_]*)"
)

_PY_SUFFIXES = (".py",)
_TS_SUFFIXES = (".ts", ".tsx")


class GitGrepFailed(RuntimeError):
    """`git grep` exited above 1: it could not answer, rather than finding nothing."""


@dataclass(frozen=True)
class Hit:
    """One `path:line:text` row of a grep's output."""

    path: str
    line: int
    text: str


@dataclass(frozen=True)
class AnchoredDefinition:
    """A grep hit whose own line defines the name, so it may become a pin."""

    name: str
    path: str
    line: int


def pathspec() -> list[str]:
    """R3's exclusions as a pathspec, for the grep itself.

    Exclude-only is a complete pathspec to git (verified live): everything else
    in the tree is searched.
    """
    return [
        "--",
        *(f":(exclude){glob}" for glob in EXCLUDED_GLOBS),
        *(f":(exclude){tree}" for tree in EXCLUDED_TREES),
    ]


def is_excluded(path: str) -> bool:
    """Whether R3 keeps *path* out — for a source that is not a grep.

    The grep is given this as a pathspec on the invocation, which is the only
    form that does not pay to read every documentation hit. The symbol map does
    not go through git at all, so its rows are held to the same rule here: a map
    definition inside `node_modules/` is the same noise pin arriving by the other
    door, and it would carry an outline and an excerpt with it.

    Matched the way a git pathspec matches — rooted at the repository — so the two
    doors agree on which paths they refuse.
    """
    if any(path.startswith(tree) for tree in EXCLUDED_TREES):
        return True
    return any(fnmatch(PurePosixPath(path).name, glob) for glob in EXCLUDED_GLOBS)


def _grep(repo_root: Path, args: Sequence[str]) -> list[str]:
    """The grep's output lines, or [] when it matched nothing.

    `check=False` and the result is read: exit 1 is an answer and anything
    above it is a failure that must not wear the shape of one.
    """
    result = run_git(["grep", *args], cwd=repo_root, check=False, capture_output=True, text=True)
    if result.returncode == NO_MATCH_EXIT:
        return []
    if result.returncode != 0:
        detail = (result.stderr or "").strip().splitlines()
        raise GitGrepFailed(
            f"`git grep` failed with exit code {result.returncode}"
            + (f": {detail[0][:200]}" if detail else "")
        )
    return result.stdout.splitlines()


def _hits(lines: Iterable[str]) -> list[Hit]:
    parsed: list[Hit] = []
    for line in lines:
        path, _, rest = line.partition(":")
        number, _, text = rest.partition(":")
        if not path or not number.isdigit():
            continue
        parsed.append(Hit(path=path, line=int(number), text=text))
    return parsed


def usage_hits(repo_root: Path, names: Sequence[str]) -> list[Hit]:
    """Every whole-word mention of any of *names*, in one invocation.

    `-w -F` because a candidate is a literal identifier and a substring match
    would pin `alpha_handler_v2` for `alpha_handler`. Verified live:
    `git grep -n -I -w -F --untracked -e a -e b -- <pathspec>` exits 0 with
    multi-symbol output.
    """
    if not names:
        return []
    args = ["-n", "-I", "-w", "-F", "--untracked"]
    for name in sorted(names):
        args += ["-e", name]
    return _hits(_grep(repo_root, [*args, *pathspec()]))


def _captured(path: str, text: str) -> str:
    """The name *text* defines, under the predicate for *path*'s language."""
    suffix = Path(path).suffix
    if suffix in _PY_SUFFIXES:
        match = _PY_CAPTURE.match(text)
    elif suffix in _TS_SUFFIXES:
        match = _TS_CAPTURE.match(text)
    else:
        return ""
    return match.group(1) if match else ""


def anchored_definitions(repo_root: Path, names: Sequence[str]) -> list[AnchoredDefinition]:
    """Definition sites for *names* read from the live tree, in one invocation.

    This is the whole of grep-only mode's definition source, which is why
    criterion 10 asserts POSITIVELY against a symbol known to be present: every
    other assertion in the suite is satisfied by a predicate that finds nothing.
    """
    if not names:
        return []
    alternation = "|".join(re.escape(name) for name in sorted(names))
    args = [
        "-n",
        "-I",
        "-P",
        "--untracked",
        "-e",
        PY_DEFINITION.format(names=alternation),
        "-e",
        TS_DEFINITION.format(names=alternation),
    ]
    wanted = set(names)
    found = [
        AnchoredDefinition(name=name, path=hit.path, line=hit.line)
        for hit in _hits(_grep(repo_root, [*args, *pathspec()]))
        if (name := _captured(hit.path, hit.text)) in wanted
    ]
    return sorted(found, key=lambda site: (site.name, site.path, site.line))
