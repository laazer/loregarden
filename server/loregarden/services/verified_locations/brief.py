"""Assemble the verified-locations brief from the symbol map and one live grep.

Two sources and a switch between them. `map_status().freshness` decides:

- `MATCHES` — definition sites come from `definitions_for`, cross-checked
  against the working copy, and usage sites from the live grep. The brief names
  both.
- `SHA_MISMATCH` | `NO_PARTITION` | `BUILDING` — grep only, because the map
  describes another commit. There is no outline in this mode and the brief says
  so. This is a live production branch, not a rare one: the render/handoff
  caller of `_build_prompt` does not refresh the map first.

Nothing here renders prose (`render.py`) and nothing here reads `Settings` — the
budgets arrive as arguments, so the adapter owns the one read of the shared
settings object and this package stays a computation.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

from loregarden.models.domain.symbol_map_enums import Freshness
from loregarden.services import symbol_map
from loregarden.services.verified_locations import candidates as candidate_rules
from loregarden.services.verified_locations import git_seam
from loregarden.services.verified_locations.containment import inside
from loregarden.services.verified_locations.excerpts import Allocation, allocate

logger = logging.getLogger(__name__)

#: R4's cap. Test files are listed by name, never excerpted, so this is about
#: how much of a list an implementer will read rather than about the budget.
MAX_TEST_FILES = 5

#: R5's cap. A cut states how many symbols it dropped.
MAX_OUTLINE_SYMBOLS = 40

#: How many usage paths are listed per symbol. Not a criterion: a symbol used in
#: four hundred files produces a list nobody reads, and the count is reported.
MAX_USAGE_PATHS = 8

#: R4's path shapes for a file that already exercises a symbol.
_TEST_DIR_PREFIXES = ("server/tests/",)
_TEST_DIR_SEGMENT = "__tests__"
_TEST_BASENAME_GLOBS = (
    "test_*.py",
    "*_test.py",
    "*.test.ts",
    "*.test.tsx",
    "*.spec.ts",
    "*.spec.tsx",
)

#: R2's wording for a map definition the working copy does not back up. A
#: literal, because the implementer has to be able to tell this apart from a pin.
UNCONFIRMED = "map says {path}:{line}, not confirmed in the checkout"


@dataclass(frozen=True)
class Pin:
    """A definition site the brief is willing to stand behind."""

    path: str
    line: int


@dataclass(frozen=True)
class SymbolReport:
    """One candidate, everything found for it, and nothing invented for it."""

    name: str
    is_path: bool
    pins: tuple[Pin, ...]
    unconfirmed: tuple[str, ...]
    suggestions: tuple[str, ...]
    test_files: tuple[str, ...]
    test_files_found: int
    usage_paths: tuple[tuple[str, int], ...]
    usage_paths_found: int


@dataclass(frozen=True)
class Outline:
    """One pinned file's symbols, as R5's rows."""

    path: str
    rows: tuple[tuple[int, str, str], ...]
    dropped: int


@dataclass(frozen=True)
class Brief:
    """Everything the brief states, before it is prose."""

    freshness: Freshness
    files_behind: int
    symbols: tuple[SymbolReport, ...]
    dropped_candidates: tuple[str, ...]
    rejected_tokens: int
    outlines: tuple[Outline, ...]
    allocation: Allocation
    total_chars: int
    per_file_chars: int
    usage_searched: bool

    @property
    def grep_only(self) -> bool:
        return self.freshness is not Freshness.MATCHES


def is_test_path(path: str) -> bool:
    """Whether *path* is a file that already exercises code (R4's shapes)."""
    pure = PurePosixPath(path)
    if any(path.startswith(prefix) for prefix in _TEST_DIR_PREFIXES):
        return True
    if _TEST_DIR_SEGMENT in pure.parts:
        return True
    return any(fnmatch(pure.name, glob) for glob in _TEST_BASENAME_GLOBS)


def _unconfirmed_because(repo_root: Path, path: str, line: int, name: str) -> str:
    """ "" when the working copy still has *name* on *line* of *path*, else why not.

    A map row is a claim about a commit. Pinning it without this check is how an
    implementer is sent, confidently, to a line that moved.

    A reason rather than a bool, because "that line reads something else now" and
    "this process could not open the file" are different facts and only one of
    them says anything about the map.
    """
    within = inside(repo_root, path)
    if within is None:
        return "that path resolves outside this checkout"
    try:
        lines = within.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        logger.warning(
            "Verified locations could not re-read %s to confirm a map definition: %s", path, exc
        )
        return f"this process could not read the file: {exc}"
    if not 1 <= line <= len(lines):
        return f"the file now has {len(lines)} line(s)"
    if name not in lines[line - 1]:
        return "that line reads something else now"
    return ""


def _map_sites(
    session, workspace_id: str, repo_root: Path, name: str
) -> tuple[tuple[Pin, ...], tuple[str, ...]]:
    """Confirmed pins and unconfirmed reports for *name*, from the map."""
    rows = symbol_map.definitions_for(session, workspace_id, repo_root, name).rows
    pins: list[Pin] = []
    unconfirmed: list[str] = []
    for row in rows:
        if git_seam.is_excluded(row.path):
            # R3's exclusions reach the map's rows too, or the noise this brief
            # keeps out of its usage pins walks in as a definition instead.
            continue
        because = _unconfirmed_because(repo_root, row.path, row.line, name)
        if because:
            unconfirmed.append(f"{UNCONFIRMED.format(path=row.path, line=row.line)} ({because})")
        else:
            pins.append(Pin(path=row.path, line=row.line))
    return tuple(pins), tuple(unconfirmed)


def _resolve(
    session,
    workspace_id: str,
    repo_root: Path,
    extraction: candidate_rules.Extraction,
    *,
    grep_only: bool,
) -> list[tuple[candidate_rules.Candidate, tuple[Pin, ...], tuple[str, ...]]]:
    """Each candidate with its pins and its unconfirmed map rows, unranked."""
    names = [c.name for c in extraction.candidates if not c.is_path]
    by_name: dict[str, tuple[Pin, ...]] = {}
    unconfirmed: dict[str, tuple[str, ...]] = {}
    if grep_only:
        for site in git_seam.anchored_definitions(repo_root, names):
            by_name[site.name] = (*by_name.get(site.name, ()), Pin(path=site.path, line=site.line))
    else:
        for name in names:
            by_name[name], unconfirmed[name] = _map_sites(session, workspace_id, repo_root, name)

    resolved: list[tuple[candidate_rules.Candidate, tuple[Pin, ...], tuple[str, ...]]] = []
    for candidate in extraction.candidates:
        if candidate.is_path:
            # A path pins the file itself. Line 1 because the ticket named the
            # file and not a place in it. `inside` first: the name came from
            # ticket text, so it may resolve anywhere on this machine, and
            # R3's exclusions apply to a named path as much as to a grep hit
            # (a pinned `docs/foo.md` would otherwise spend excerpt budget on
            # documentation).
            within = inside(repo_root, candidate.name)
            exists = (
                within is not None and within.is_file() and not git_seam.is_excluded(candidate.name)
            )
            pins = (Pin(path=candidate.name, line=1),) if exists else ()
            resolved.append((candidate, pins, ()))
            continue
        resolved.append(
            (candidate, by_name.get(candidate.name, ()), unconfirmed.get(candidate.name, ()))
        )
    return resolved


def _rank_key(entry) -> tuple[int, int, int, str]:
    """R1's rank order: resolved first, fewer sites first, earliest, then name."""
    candidate, pins, _ = entry
    return (0 if pins else 1, len(pins), candidate.first_at, candidate.name)


def _tests_and_usages(
    hits: list[git_seam.Hit], name: str
) -> tuple[tuple[str, ...], int, tuple[tuple[str, int], ...], int]:
    r"""*name*'s test files and usage paths, split by R4's path shapes.

    Attribution is on a word boundary, not `name in hit.text`. The grep that
    produced *hits* ran `-w -F` over an alternation of EVERY candidate, so the
    hits are a mixed bag and a substring test re-attributes them wrongly: with
    candidates `git` and `run_git`, every `run_git` line also counts as a `git`
    usage, and criterion 7 then lists test files under a symbol they never
    mention. `\w` is not used for the boundary because it would treat a `$`
    or a hyphen as part of the name in the non-Python trees this greps.
    """
    word = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")
    counts: dict[str, int] = {}
    for hit in hits:
        if word.search(hit.text):
            counts[hit.path] = counts.get(hit.path, 0) + 1
    tests = sorted(path for path in counts if is_test_path(path))
    usages = sorted((path, counts[path]) for path in counts if not is_test_path(path))
    return (
        tuple(tests[:MAX_TEST_FILES]),
        len(tests),
        tuple(usages[:MAX_USAGE_PATHS]),
        len(usages),
    )


def _outlines(session, workspace_id: str, repo_root: Path, paths: list[str]) -> tuple[Outline, ...]:
    built: list[Outline] = []
    for path in paths:
        rows = symbol_map.outline_for(session, workspace_id, repo_root, path).rows
        shown = rows[:MAX_OUTLINE_SYMBOLS]
        built.append(
            Outline(
                path=path,
                rows=tuple((row.line, row.kind.value, row.qualified_name) for row in shown),
                dropped=len(rows) - len(shown),
            )
        )
    return tuple(built)


def build_brief(
    session,
    workspace_id: str,
    repo_root: Path,
    *,
    title: str,
    description: str,
    criteria: list[str],
    total_chars: int,
    per_file_chars: int,
) -> Brief:
    """The brief for this ticket against this checkout.

    Raises rather than degrading quietly: the adapter is the one place that
    turns a failure into a block that says so, and a second swallow here would
    make "nothing to pin" and "could not look" the same answer again.
    """
    extraction = candidate_rules.extract(candidate_rules.source_text(title, description, criteria))
    status = symbol_map.map_status(session, workspace_id, repo_root)
    grep_only = status.freshness is not Freshness.MATCHES

    ranked = sorted(
        _resolve(session, workspace_id, repo_root, extraction, grep_only=grep_only),
        key=_rank_key,
    )
    kept = ranked[: candidate_rules.MAX_CANDIDATES]
    dropped = tuple(candidate.name for candidate, _, _ in ranked[candidate_rules.MAX_CANDIDATES :])

    names = [candidate.name for candidate, _, _ in kept if not candidate.is_path]
    hits = git_seam.usage_hits(repo_root, names)

    symbols: list[SymbolReport] = []
    for candidate, pins, unconfirmed in kept:
        tests, tests_found, usages, usages_found = (
            ((), 0, (), 0) if candidate.is_path else _tests_and_usages(hits, candidate.name)
        )
        suggestions: tuple[str, ...] = ()
        if not pins and not candidate.is_path:
            suggestions = tuple(
                symbol_map.suggest_names(session, workspace_id, repo_root, candidate.name).rows
            )
        symbols.append(
            SymbolReport(
                name=candidate.name,
                is_path=candidate.is_path,
                pins=pins,
                unconfirmed=unconfirmed,
                suggestions=suggestions,
                test_files=tests,
                test_files_found=tests_found,
                usage_paths=usages,
                usage_paths_found=usages_found,
            )
        )

    pinned: list[tuple[str, int]] = []
    seen: set[str] = set()
    for report in symbols:
        for pin in report.pins:
            if pin.path not in seen:
                seen.add(pin.path)
                pinned.append((pin.path, pin.line))

    return Brief(
        freshness=status.freshness,
        files_behind=status.files_behind,
        symbols=tuple(symbols),
        dropped_candidates=dropped,
        rejected_tokens=extraction.rejected,
        outlines=()
        if grep_only
        else _outlines(session, workspace_id, repo_root, [p for p, _ in pinned]),
        allocation=allocate(
            repo_root, pinned, total_chars=total_chars, per_file_chars=per_file_chars
        ),
        total_chars=total_chars,
        per_file_chars=per_file_chars,
        usage_searched=bool(names),
    )
