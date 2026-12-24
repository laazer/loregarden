"""Read lefthook's hook config the way lefthook does, for tests that inspect it.

A hook is either a `commands` map or a `jobs` list whose entries may be a
`group` of further jobs. Tests asked `config["pre-commit"]["commands"][name]`,
which stops working the day a hook moves to `jobs` (pre-commit did, so its
checks could run after the formatter rather than racing it).

Three readers, one parse. `hook_jobs` answers "what does this hook run";
`run_blocks` answers "what shell does this config contain", for the check that
none of it reaches for a bashism `/bin/sh` does not have; and `matches_glob`
answers "would lefthook hand this file to that job", for the one gate whose
glob *is* its whole predicate. A second parse, or a second glob matcher in a
test file, is a second answer that can drift from the one lefthook uses.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml


def _load(config_path: Path) -> dict[str, Any]:
    return yaml.safe_load(config_path.read_text(encoding="utf-8"))


def _hook_names(config: dict[str, Any]) -> list[str]:
    """Every top-level section that is a hook: one holding `commands` or `jobs`.

    By shape, not by a list of names — `output:` and `glob_matcher:` are
    neither, and a hook added tomorrow is seen without editing this. `in` is
    the whole test: a hook's value is a mapping with one of those keys, while
    lefthook's own settings are a scalar (`glob_matcher: doublestar`) or a list
    (`output:`), neither of which contains either word.
    """
    return [name for name, section in config.items() if "commands" in section or "jobs" in section]


def hook_jobs(config_path: Path, hook: str) -> dict[str, dict[str, Any]]:
    """Every runnable entry of ``hook`` by name, groups flattened, in run order."""
    section = _load(config_path)[hook]
    if "commands" in section:
        return dict(section["commands"])
    found: dict[str, dict[str, Any]] = {}
    _collect(section["jobs"], found)
    return found


def _collect(jobs: list[dict[str, Any]], found: dict[str, dict[str, Any]]) -> None:
    for job in jobs:
        if "group" in job:
            _collect(job["group"]["jobs"], found)
        else:
            found[job["name"]] = job


def run_blocks(config_path: Path) -> list[str]:
    """Every `run:` string in the config, read through the same parse as `hook_jobs`.

    lefthook runs each of these under `/bin/sh` — dash on most Linux CI runners,
    where a bash-only construct exits non-zero with `sh: 1: [[: not found`,
    which reads exactly like the gate having found something. A job's `skip:`
    conditions are run by the same shell, so they are here too.
    """
    config = _load(config_path)
    blocks: list[str] = []
    for hook in _hook_names(config):
        for job in hook_jobs(config_path, hook).values():
            blocks.extend(_job_runs(job))
    return blocks


def _job_runs(job: dict[str, Any]) -> list[str]:
    runs = [job["run"]] if "run" in job else []
    # A `skip:` entry is either a mapping (`- run: …`, `- ref: …`) or one of
    # lefthook's bare state names (`merge`, `rebase`), which holds no shell.
    for condition in job.get("skip") or []:
        if "run" in condition:
            runs.append(condition["run"])
    return runs


def matches_glob(glob: str, path: str) -> bool:
    """Whether lefthook would hand ``path`` to a job declared with ``glob``.

    `glob_matcher: doublestar` (set in lefthook.yml, held by
    `test_lefthook_globs.py`), so: `**/` is *zero* directories or more, a lone
    `*` does not cross `/`, `{a,b}` alternates, and `[0-9]` is a character
    class. `fnmatch` and `Path.match` both read `**/` as one directory or
    more, which is the exact defect `doublestar` was set to fix, so neither can
    stand in for this.

    **Case-insensitive, because lefthook's matcher is.** This read
    case-sensitively at first, and the disagreement was not academic: `**/TICKET_*`
    matched 59 ordinary tracked files whose basename starts with a lowercase
    `ticket_` (`server/loregarden/api/ticket_claims.py` among them), so the
    glob-only job failed every commit touching one — while the test that was
    supposed to pin exactly that was green, because it asked this function
    instead of lefthook. A seam that answers a different question than the tool
    it stands in for is worse than no seam.

    It is lefthook's matcher and not the filesystem, so this holds on a
    case-sensitive Linux runner too: a glob of `**/UPPER_*` matched the path
    `sub/upper_lowercase_name.txt` that git reported, and the same glob matched
    nothing once that path was deleted from disk — so the comparison is over the
    path strings git hands it, never a filesystem lookup.
    """
    return re.fullmatch(_glob_regex(glob), path, flags=re.IGNORECASE) is not None


def _glob_regex(glob: str) -> str:
    """``glob`` as a regular expression over a repo-relative path."""
    out: list[str] = []
    index = 0
    while index < len(glob):
        character = glob[index]
        if character == "*":
            fragment, index = _star(glob, index)
        elif character == "{":
            fragment, index = _alternation(glob, index)
        elif character == "[":
            fragment, index = _character_class(glob, index)
        elif character == "?":
            fragment, index = "[^/]", index + 1
        else:
            fragment, index = re.escape(character), index + 1
        out.append(fragment)
    return "".join(out)


def _star(glob: str, index: int) -> tuple[str, int]:
    """`**/` is zero directories or more, `**` any path, `*` one segment's worth."""
    if glob.startswith("**/", index):
        return "(?:[^/]+/)*", index + 3
    if glob.startswith("**", index):
        return ".*", index + 2
    return "[^/]*", index + 1


def _alternation(glob: str, index: int) -> tuple[str, int]:
    """`{a,b}`, nested braces included, as a non-capturing group."""
    depth = 0
    for position in range(index, len(glob)):
        if glob[position] == "{":
            depth += 1
        elif glob[position] == "}":
            depth -= 1
            if depth == 0:
                inner = glob[index + 1 : position]
                alternatives = "|".join(_glob_regex(part) for part in _split_commas(inner))
                return f"(?:{alternatives})", position + 1
    raise ValueError(f"unbalanced {{ in glob {glob!r}")


def _split_commas(inner: str) -> list[str]:
    """``inner`` on its top-level commas: a nested `{a,b}` is one alternative."""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for character in inner:
        if character == "," and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        depth += {"{": 1, "}": -1}.get(character, 0)
        current.append(character)
    parts.append("".join(current))
    return parts


def _character_class(glob: str, index: int) -> tuple[str, int]:
    """`[0-9]`, `[!abc]`. An unclosed `[` is a literal bracket, as sh reads it."""
    position = index + 1
    if position < len(glob) and glob[position] in "!^":
        position += 1
    if position < len(glob) and glob[position] == "]":
        position += 1
    while position < len(glob) and glob[position] != "]":
        position += 1
    if position >= len(glob):
        return re.escape("["), index + 1
    body = glob[index + 1 : position]
    if body.startswith("!"):
        body = f"^{body[1:]}"
    return f"[{body}]", position + 1
