"""Pure resolver for the instruction-file chain a stage run will read."""

from __future__ import annotations

import hashlib
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from loregarden.services.instruction_chain.reach import HARNESS_REACH, HarnessReachRow
from loregarden.services.worktree_snapshot import TreeSnapshot, git_reading
from pydantic import BaseModel, Field

FileScope = Literal["checkout", "above_checkout", "home", "managed_policy"]
FileClassification = Literal["controlled", "stray", "uncontrolled"]
TrackStatus = Literal["tracked", "untracked", "ignored", "modified"]


class InstructionFileEntry(BaseModel):
    path: str
    harnesses: list[str]
    scope: FileScope
    classification: FileClassification
    reason: str


class AgentContextInfo(BaseModel):
    source: str
    read_by: str = "loregarden embed"
    differs_from_run_tree: bool = False


class InstructionChain(BaseModel):
    checkout_root: str | None = None
    git_marker: Literal["file", "dir"] | None = None
    files: list[InstructionFileEntry] = Field(default_factory=list)
    agent_context: AgentContextInfo | None = None
    examined_dirs: list[str] = Field(default_factory=list)
    verdict: Literal["PASS", "FAIL"] = "PASS"
    error: str = ""


def _find_checkout_root(start: Path) -> tuple[Path | None, Literal["file", "dir"] | None]:
    for directory in (start, *start.parents):
        marker = directory / ".git"
        if marker.is_file():
            return directory, "file"
        if marker.is_dir():
            return directory, "dir"
    return None, None


def _match_pattern(base: Path, pattern: str) -> list[Path]:
    if "*" in pattern:
        return sorted(p for p in base.glob(pattern) if p.is_file())
    candidate = base / pattern
    return [candidate] if candidate.is_file() else []


@dataclass
class _Hit:
    scope: FileScope
    harnesses: set[str]
    custom_reason: str | None = None
    local: bool = False
    #: The unresolved in-checkout path that produced this hit, when there was
    #: one. `hits` is keyed by the real path, so a checkout file that symlinks
    #: above the checkout would otherwise arrive at classification as a path
    #: git cannot name; the link itself is in the checkout and git can.
    link_path: Path | None = None


def _record_hit(
    hits: dict[Path, _Hit],
    path: Path,
    scope: FileScope,
    harness: str | None,
    custom_reason: str | None = None,
    *,
    local: bool = False,
) -> None:
    resolved = path.resolve()
    in_checkout = scope == "checkout"
    if resolved not in hits:
        hits[resolved] = _Hit(
            scope=scope, harnesses=set(), custom_reason=custom_reason, local=local
        )
    else:
        hits[resolved].local = hits[resolved].local and local
    # The first checkout-scope path to reach a real path is the one git can
    # name; a later home-scope hit on the same real file must not clear it.
    if in_checkout and hits[resolved].link_path is None:
        hits[resolved].link_path = path
    if harness is not None:
        hits[resolved].harnesses.add(harness)


def _collect_dir_hits(
    directory: Path,
    rows: list[HarnessReachRow],
    scope: FileScope,
    hits: dict[Path, _Hit],
) -> None:
    for row in rows:
        for found in _match_pattern(directory, row.pattern):
            _record_hit(hits, found, scope, row.harness, local=row.local)


def _collect_home_hits(
    home: Path,
    env: Mapping[str, str],
    hits: dict[Path, _Hit],
    examined: list[str],
) -> None:
    if home.is_dir():
        examined.append(str(home))
    for row in HARNESS_REACH:
        if row.scope != "home":
            continue
        if row.env_override and env.get(row.env_override):
            base = Path(env[row.env_override])
            sub = row.env_subpath or row.pattern
            if base.is_dir() and str(base) not in examined:
                examined.append(str(base))
            for found in _match_pattern(base, sub):
                _record_hit(hits, found, "home", row.harness)
        else:
            for found in _match_pattern(home, row.pattern):
                _record_hit(hits, found, "home", row.harness)

    # Ambient user-scope Claude MCP config: present, but orchestrated claude runs
    # pass --strict-mcp-config, so claude is NOT listed as a reader.
    claude_mcp = home / ".claude.json"
    if claude_mcp.is_file():
        _record_hit(
            hits,
            claude_mcp,
            "home",
            None,
            custom_reason="present, not read by claude (--strict-mcp-config)",
        )


def _collect_managed_policy_hits(
    plat: str,
    hits: dict[Path, _Hit],
) -> None:
    for row in HARNESS_REACH:
        if row.scope != "managed_policy":
            continue
        if row.platform and row.platform != plat:
            continue
        candidate = Path(row.pattern)
        if candidate.is_file():
            _record_hit(hits, candidate, "managed_policy", row.harness)


def _dir_content_digest(directory: Path) -> dict[str, str]:
    digest: dict[str, str] = {}
    for item in sorted(directory.rglob("*")):
        if item.is_file():
            rel = item.relative_to(directory).as_posix()
            digest[rel] = hashlib.sha256(item.read_bytes()).hexdigest()
    return digest


def _resolve_agent_context(
    source: Path | None, checkout_root: Path | None
) -> AgentContextInfo | None:
    if source is None:
        return None
    differs = False
    if checkout_root is not None:
        run_ctx = checkout_root / "agent_context"
        if run_ctx.is_dir() and source.is_dir() and run_ctx.resolve() != source.resolve():
            differs = _dir_content_digest(source) != _dir_content_digest(run_ctx)
    return AgentContextInfo(source=str(source), differs_from_run_tree=differs)


def make_git_tracker(repo_root: Path, before: TreeSnapshot) -> Callable[[Path], str]:
    """Build a `tracked(path)` callable backed by `before` plus one git ls-files check."""
    root_resolved = repo_root.resolve()

    def _track(path: Path) -> str:
        if not before.readable or before.dirty_paths is None:
            raise RuntimeError(before.unreadable_reason or "git status unreadable")
        # Resolve the directory, never the final component: git names a symlink
        # by the link, not by its target, and following the target here is what
        # turned an in-checkout link pointing above the checkout into a
        # relative_to ValueError and a parked stage.
        rel = (path.parent.resolve() / path.name).relative_to(root_resolved).as_posix()
        if rel in before.dirty_paths:
            # `before.dirty_paths` lumps untracked ('? ') and tracked-modified
            # records together, so a second check is needed to tell them apart
            # before this answers "modified" for a file git never tracked.
            proc = git_reading(
                ["ls-files", "--others", "--exclude-standard", "--", rel],
                repo_root=repo_root,
                describing="untracked instruction file check",
            )
            if proc is None:
                raise RuntimeError("git ls-files failed")
            if proc.stdout.strip():
                return "untracked"
            return "modified"
        proc = git_reading(
            ["ls-files", "--others", "--ignored", "--exclude-standard", "--", rel],
            repo_root=repo_root,
            describing="ignored instruction file check",
        )
        if proc is None:
            raise RuntimeError("git ls-files failed")
        if proc.stdout.strip():
            return "ignored"
        return "tracked"

    return _track


class _TrackingFailed(Exception):
    """The checkout's git status could not be read for one instruction file."""


def _distinct(values: list[str]) -> list[str]:
    """`values` with repeats dropped, first occurrence kept.

    A directory can be reached twice — `home` is often an ancestor of the
    checkout too — and the disclosure's "examined N directories" must count
    distinct directories, not visits.
    """
    return list(dict.fromkeys(values))


def _cwd_error(cwd: Path) -> str:
    if not cwd.exists():
        return f"cwd does not exist: {cwd}"
    if not cwd.is_dir():
        return f"cwd is not a directory: {cwd}"
    try:
        os.listdir(cwd)
    except OSError as exc:
        return f"cwd is unreadable: {exc}"
    return ""


def _collect_chain_hits(
    resolved_cwd: Path,
    checkout_root: Path | None,
    hits: dict[Path, _Hit],
    examined: list[str],
) -> None:
    checkout_rows = [
        r
        for r in HARNESS_REACH
        if r.scope in ("checkout_chain", "every_ancestor", "git_root_to_cwd")
    ]
    ancestor_rows = [r for r in HARNESS_REACH if r.scope == "every_ancestor"]
    above: tuple[Path, ...] = (resolved_cwd, *resolved_cwd.parents)
    if checkout_root is not None:
        cur = resolved_cwd
        while True:
            examined.append(str(cur))
            _collect_dir_hits(cur, checkout_rows, "checkout", hits)
            if cur == checkout_root:
                break
            cur = cur.parent
        above = tuple(checkout_root.parents)
    else:
        # No .git terminus. Criterion 6 carves this out as "not an error: its
        # files are uncontrolled", and that has to hold for every file a
        # harness reads here, not just the two `every_ancestor` patterns the
        # loop below would apply. `above_checkout` classifies as uncontrolled
        # without consulting a tracker, which is what this directory needs:
        # there is no git to ask.
        _collect_dir_hits(resolved_cwd, checkout_rows, "above_checkout", hits)
    for anc in above:
        examined.append(str(anc))
        _collect_dir_hits(anc, ancestor_rows, "above_checkout", hits)


def _classify_checkout_file(
    path: Path, tracked: Callable[[Path], str] | None, *, local: bool = False
) -> tuple[FileClassification, str]:
    if tracked is None:
        raise _TrackingFailed("no git tracker provided for checkout classification")
    try:
        status = tracked(path)
    except Exception as exc:  # noqa: BLE001
        raise _TrackingFailed(f"could not determine git status for {path}: {exc}") from exc
    if status == "tracked":
        return "controlled", "tracked and unmodified inside checkout"
    if local and status in ("untracked", "ignored"):
        return "uncontrolled", f"harness-local ({status}) inside checkout"
    return "stray", f"{status} inside checkout"


def _classify_checkout_hit(
    path: Path, hit: _Hit, checkout_root: Path, tracked: Callable[[Path], str] | None
) -> tuple[FileClassification, str]:
    """Classify a checkout-scope hit, asking git about the path it can name.

    An instruction file inside the checkout may symlink above it. `hits` is
    keyed by the real path, which git cannot name, but the link is in the
    checkout and git names it fine: an *untracked* link is a stray the gate
    must park on — nothing reviewed it and the harness follows it anyway —
    while a *tracked* link is reviewed and merely points at content this
    checkout does not control, so it stays uncontrolled and passes.
    """
    if path.is_relative_to(checkout_root):
        return _classify_checkout_file(path, tracked, local=hit.local)
    outside = f"symlink target outside checkout: {path}"
    if hit.link_path is None:
        return "uncontrolled", outside
    classification, reason = _classify_checkout_file(hit.link_path, tracked, local=hit.local)
    # A tracked link is controlled as a *path*, but what it points at is not.
    return ("uncontrolled", outside) if classification == "controlled" else (classification, reason)


def _uncontrolled_reason(
    scope: FileScope, custom_reason: str | None, checkout_root: Path | None
) -> str:
    if custom_reason:
        return custom_reason
    if checkout_root is None:
        return "no checkout found"
    return f"{scope} file outside checkout"


def resolve_instruction_chain(
    cwd: Path,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    tracked: Callable[[Path], str] | None = None,
    agent_context_source: Path | None = None,
    platform: str | None = None,
) -> InstructionChain:
    """Resolve every instruction/settings/MCP file reachable from `cwd`."""
    cwd_error = _cwd_error(cwd)
    if cwd_error:
        return InstructionChain(verdict="FAIL", error=cwd_error)

    resolved_cwd = cwd.resolve()
    checkout_root, git_marker = _find_checkout_root(resolved_cwd)
    hits: dict[Path, _Hit] = {}
    examined: list[str] = []
    _collect_chain_hits(resolved_cwd, checkout_root, hits, examined)
    _collect_home_hits(
        home if home is not None else Path.home(),
        env if env is not None else os.environ,
        hits,
        examined,
    )
    _collect_managed_policy_hits(platform if platform is not None else sys.platform, hits)

    entries: list[InstructionFileEntry] = []
    for path in sorted(hits):
        hit = hits[path]
        classification: FileClassification = "uncontrolled"
        if hit.scope == "checkout" and checkout_root is not None:
            try:
                classification, reason = _classify_checkout_hit(path, hit, checkout_root, tracked)
            except _TrackingFailed as exc:
                return InstructionChain(verdict="FAIL", error=str(exc), examined_dirs=[])
        else:
            reason = _uncontrolled_reason(hit.scope, hit.custom_reason, checkout_root)

        entries.append(
            InstructionFileEntry(
                path=str(path),
                harnesses=sorted(hit.harnesses),
                scope=hit.scope,
                classification=classification,
                reason=reason,
            )
        )

    try:
        agent_context = _resolve_agent_context(agent_context_source, checkout_root)
    except OSError as exc:
        # `_dir_content_digest` reads every file under both agent_context
        # directories. One it cannot read — mode 000, or removed between the
        # rglob listing and the read, which the primary checkout's
        # agent_context is open to while other runs write it — must fail the
        # verdict with a reason, not raise out of the caller's park check.
        return InstructionChain(
            verdict="FAIL",
            error=f"could not read agent_context for comparison: {exc}",
            examined_dirs=[],
        )
    return InstructionChain(
        checkout_root=str(checkout_root) if checkout_root is not None else None,
        git_marker=git_marker,
        files=entries,
        agent_context=agent_context,
        examined_dirs=_distinct(examined),
        verdict="FAIL" if any(e.classification == "stray" for e in entries) else "PASS",
        error="",
    )
