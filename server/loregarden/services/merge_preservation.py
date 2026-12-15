"""Did a merged result keep everything the target contributed? (lg-milestone-that-1513)

A green suite over a merged tree proves the tree it was given, not that the
merge kept the target's work: a conflict resolution that drops a line main
added, then passes, lands a revert nobody asked for. So a step that produced a
merged tree is followed by this check, computed from git's own commits and not
from what the step reports about itself.

**Stronger than the prior art, on purpose.** proactive-agent/workbench @
f556b336 (`src/main/ai/runners/github/pr-merger.ts:61-83`, MIT) checks only the
conflicted files, skips lines of pure punctuation, and tests whether a
*trimmed* line appears anywhere in the result — so a moved, re-indented or
coincidentally duplicated line passes, and a loss in a file that merged cleanly
is never looked at. Here:

- every file the target changed since the merge base is examined, not only the
  conflicted subset;
- lines are compared exactly and *counted* (a multiset per file), so a line
  the target added twice and the result kept once is a loss;
- a line the source itself deleted since the merge base is the source's
  change, not a loss, and is excluded by the same count.

**The escape hatch is itemised.** A step that drops a target line on purpose
declares it as a `DroppedLine` — file, exact line, and why. Only declared
lines are subtracted; an unexplained loss cannot be waived, and there is no
boolean that waives everything.

**Structural checks run first**, so this is never the only thing between a bad
merge and a landing: the result's first parent is the target, and no file the
result changed carries a conflict marker.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from loregarden.services.git.git_merge_noco import merge_base
from loregarden.services.git.git_subprocess import run_git

#: A conflict marker git writes: seven `<` or `>` then a space or line end.
_CONFLICT_MARKER = re.compile(r"^(<{7}|>{7})( |$)", re.MULTILINE)


@dataclass(frozen=True)
class DroppedLine:
    """A target line a step left out deliberately, and the stated reason."""

    file: str
    line: str
    reason: str


@dataclass(frozen=True)
class LostLine:
    file: str
    line: str
    #: How many more copies the target contributed than the result holds.
    missing: int = 1


@dataclass(frozen=True)
class PreservationReport:
    ok: bool
    lost: tuple[LostLine, ...] = field(default_factory=tuple)
    structural: tuple[str, ...] = field(default_factory=tuple)

    @property
    def detail(self) -> str:
        if self.ok:
            return "every line the target contributed is in the result"
        parts = list(self.structural)
        if self.lost:
            shown = "; ".join(f"{lost.file}: {lost.line.strip()[:80]!r}" for lost in self.lost[:10])
            more = f" (and {len(self.lost) - 10} more)" if len(self.lost) > 10 else ""
            parts.append(f"{len(self.lost)} target line(s) missing from the result: {shown}{more}")
        return "; ".join(parts)


def _git(repo_root: Path, *args: str) -> str:
    r"""Whatever git wrote for ``args``, decoded leniently.

    Read as bytes, never as text. git only calls a file binary when it finds a
    NUL in the first 8000 bytes, so a PDF or a lockfile without one is diffed
    as text and its raw bytes land in the diff: `git diff -U0` over a tinkercg
    render spike raised UnicodeDecodeError on the `%\x81\x81\x81\x81` in a
    PDF header and killed the merge-queue cycle that called this
    (lg-carry-product-3311, the same species as #1352's `_file_lines`). A byte
    no line can hold is a byte no target line is made of, so replacing it loses
    nothing this check measures.
    """
    result = run_git(list(args), cwd=str(repo_root), check=False, capture_output=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"git {args[0]} failed: {(_text(result.stderr) or _text(result.stdout)).strip()}"
        )
    return _text(result.stdout)


def target_preserved(
    repo_root: Path,
    *,
    target_sha: str,
    source_sha: str,
    result_sha: str,
    declared: Sequence[DroppedLine] = (),
    replay_from: str = "",
) -> PreservationReport:
    """Check ``result_sha`` against what ``target_sha`` contributed since the merge base.

    ``replay_from`` is the merge base the result was computed from, when it
    was not git's own (`git_merge_noco.landed_prefix`).

    Raises `RuntimeError` when git cannot answer; that is "could not be
    determined", which a caller must never read as preserved.
    """
    structural = _structural(repo_root, target_sha=target_sha, result_sha=result_sha)
    if structural:
        return PreservationReport(ok=False, structural=tuple(structural))
    base = replay_from or merge_base(repo_root, target_sha, source_sha)
    if not base:
        raise RuntimeError(
            f"{target_sha[:12]} and {source_sha[:12]} share no history; nothing to compare from"
        )
    added_by_target = _changed_lines(repo_root, base, target_sha, sign="+")
    removed_by_source = _changed_lines(repo_root, base, source_sha, sign="-")
    waived: dict[str, Counter[str]] = {}
    for drop in declared:
        waived.setdefault(drop.file, Counter())[drop.line] += 1
    lost: list[LostLine] = []
    for path, added in sorted(added_by_target.items()):
        held = Counter(_file_lines(repo_root, result_sha, path))
        expected = added - removed_by_source.get(path, Counter()) - waived.get(path, Counter())
        for line, count in expected.items():
            if held[line] < count:
                lost.append(LostLine(file=path, line=line, missing=count - held[line]))
    return PreservationReport(ok=not lost, lost=tuple(lost))


def _structural(repo_root: Path, *, target_sha: str, result_sha: str) -> list[str]:
    failures: list[str] = []
    parents = _git(repo_root, "rev-list", "--parents", "-n", "1", result_sha).split()[1:]
    if not parents or parents[0] != target_sha:
        failures.append(
            f"the result's first parent is {parents[0][:12] if parents else 'missing'}, "
            f"not the target {target_sha[:12]}: it was not merged onto the target"
        )
    changed = [
        p
        for p in _git(
            repo_root, "diff", "--name-only", "--no-renames", target_sha, result_sha
        ).splitlines()
        if p
    ]
    for path in changed:
        if _CONFLICT_MARKER.search("\n".join(_file_lines(repo_root, result_sha, path))):
            failures.append(f"{path} carries a conflict marker in the result")
    return failures


def _changed_lines(repo_root: Path, old: str, new: str, *, sign: str) -> dict[str, Counter[str]]:
    """Per file, the lines a diff from ``old`` to ``new`` adds (``+``) or removes (``-``)."""
    diff = _git(repo_root, "diff", "-U0", "--no-renames", "--no-color", old, new)
    #: The side of the diff whose name a line is filed under: the new file for
    #: what was added, the old one for what was removed.
    header = "+++ " if sign == "+" else "--- "
    lines: dict[str, Counter[str]] = {}
    current = ""
    in_header = False
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            current, in_header = "", True
        elif in_header and raw.startswith(header):
            name = raw[len(header) :]
            current = "" if name == "/dev/null" else name[2:]
        elif raw.startswith("@@"):
            in_header = False
        elif not in_header and current and raw.startswith(sign):
            lines.setdefault(current, Counter())[raw[1:]] += 1
    return lines


def _file_lines(repo_root: Path, commit: str, path: str) -> list[str]:
    """``path``'s lines at ``commit``; none when the file is absent there.

    Read as bytes and decoded leniently: a merged tree carries binary blobs
    (a PNG, a lockfile with a stray byte), and decoding one strictly raised
    UnicodeDecodeError out of the merge-queue cycle that called this.
    """
    result = run_git(
        ["show", f"{commit}:{path}"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
    )
    if result.returncode != 0:
        stderr = _text(result.stderr)
        if "does not exist" in stderr or "exists on disk, but not in" in stderr:
            return []  # silent-ok: an absent file holds no lines; every expected one is then lost
        raise RuntimeError(f"git show {commit[:12]}:{path} failed: {stderr.strip()}")
    return _text(result.stdout).splitlines()


def _text(stream: bytes | None) -> str:
    """Whatever git wrote, as text: undecodable bytes become replacement chars."""
    return stream.decode("utf-8", errors="replace") if stream else ""
