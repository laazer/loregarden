"""Directory browsing for workspace repo_path selection."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from loregarden.config import settings
from loregarden.services.path_resolve import expand_path

logger = logging.getLogger(__name__)

IMPORTABLE_SUFFIXES = {".md", ".json", ".yaml", ".yml"}


def browse_ceiling() -> Path:
    """Highest directory the path browser / importer may reach.

    Defaults to the user's home directory but can be tightened via the
    ``LOREGARDEN_BROWSE_ROOT`` setting to shrink the filesystem surface the
    (unauthenticated) browse and import endpoints can read.
    """
    configured = (settings.browse_root or "").strip()
    if configured:
        return expand_path(configured, repo_root=settings.repo_root).resolve()
    return Path.home().resolve()


def in_browse_scope(path: Path) -> bool:
    """Whether the path browser, importer and editor may reach ``path``.

    Without ``LOREGARDEN_BROWSE_ROOT`` the server's own checkout counts as well
    as home: ``settings.repo_root`` is the operator's, never a request's, and a
    checkout outside home otherwise cannot open its own files. A configured root
    stays the only one, so it can still shrink the surface below the checkout.
    """
    if is_under(path, browse_ceiling()):
        return True
    return not (settings.browse_root or "").strip() and is_under(path, settings.repo_root)


def is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        # silent-ok: relative_to raises ValueError to mean "not under root", which
        # is this predicate's answer, not a failure
        return path.resolve() == root.resolve()


def resolve_browse_target(raw: str | None, *, repo_root: Path | None = None) -> Path:
    root = (repo_root or settings.repo_root).resolve()
    text = (raw or "").strip()
    if not text or text == ".":
        return root
    return expand_path(text, repo_root=root).resolve()


def normalize_browse_target(raw: str | None, *, repo_root: Path | None = None) -> Path:
    """Resolve a browse path, falling back when the seed is a file, URL, or missing path."""
    root = (repo_root or settings.repo_root).resolve()
    text = (raw or "").strip()
    if not text or text == ".":
        return root
    if text.lower().startswith("sqlite:///"):
        return root

    try:
        target = assert_browse_allowed(resolve_browse_target(text, repo_root=root))
    except ValueError as exc:
        if "outside the allowed browse scope" in str(exc):
            raise
        # silent-ok: a browse path the user typed that does not resolve is ordinary
        # input, not a fault — and the fallback is surfaced, because the response
        # carries `current_path`, so the client shows the directory it landed on.
        # debug keeps a mistyped path out of the operator's warnings.
        logger.debug("browse target %r did not resolve; falling back to root: %s", raw, exc)
        return root

    if target.is_file():
        target = target.parent
    if target.is_dir():
        return target

    cursor = target
    for _ in range(32):
        parent = cursor.parent
        if parent == cursor:
            break
        try:
            parent = assert_browse_allowed(parent)
        except ValueError:
            # silent-ok: climbing hit the browse ceiling; the fallback to root below
            # is the intended answer
            break
        if parent.is_dir():
            return parent
        cursor = parent

    if root.is_dir():
        return root
    raise ValueError(f"Not a directory: {target}")


def assert_browse_allowed(path: Path) -> Path:
    resolved = path.resolve()
    if not in_browse_scope(resolved):
        raise ValueError("Path is outside the allowed browse scope")
    return resolved


def to_workspace_repo_path(target: Path, *, repo_root: Path) -> str:
    target = target.resolve()
    root = repo_root.resolve()
    if target == root:
        return "."
    try:
        return target.relative_to(root).as_posix()
    except ValueError:
        return str(target)


def parent_browse_path(path: Path) -> str | None:
    resolved = path.resolve()
    parent = resolved.parent
    if parent == resolved or not in_browse_scope(parent):
        return None
    return str(parent)


def list_browse(path: Path, *, repo_root: Path | None = None) -> dict:
    root = (repo_root or settings.repo_root).resolve()
    current = assert_browse_allowed(path)
    if not current.is_dir():
        raise ValueError("Not a directory")

    entries: list[dict[str, str]] = []
    try:
        with os.scandir(current) as scan:
            for entry in scan:
                if entry.name.startswith("."):
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError as exc:
                    logger.warning(
                        "browse listing of %s is incomplete; %s could not be stat'd: %s",
                        current,
                        entry.path,
                        exc,
                        exc_info=True,
                    )
                    continue
                child = Path(entry.path).resolve()
                if not in_browse_scope(child):
                    continue
                entries.append(
                    {
                        "name": entry.name,
                        "path": str(child),
                        "repo_path": to_workspace_repo_path(child, repo_root=root),
                    }
                )
    except PermissionError as exc:
        raise ValueError(f"Permission denied: {current}") from exc

    entries.sort(key=lambda item: item["name"].lower())
    return {
        "current_path": str(current),
        "repo_path": to_workspace_repo_path(current, repo_root=root),
        "parent_path": parent_browse_path(current),
        "repo_root": str(root),
        "entries": entries,
    }


def _is_importable_file(name: str) -> bool:
    return Path(name).suffix.lower() in IMPORTABLE_SUFFIXES


def list_import_browse(path: Path, *, repo_root: Path | None = None) -> dict:
    root = (repo_root or settings.repo_root).resolve()
    current = assert_browse_allowed(path)
    if not current.is_dir():
        raise ValueError("Not a directory")

    entries: list[dict[str, str]] = []
    try:
        with os.scandir(current) as scan:
            for entry in scan:
                if entry.name.startswith("."):
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    is_file = entry.is_file(follow_symlinks=False)
                except OSError as exc:
                    logger.warning(
                        "browse listing of %s is incomplete; %s could not be stat'd: %s",
                        current,
                        entry.path,
                        exc,
                        exc_info=True,
                    )
                    continue
                if not is_dir and not (is_file and _is_importable_file(entry.name)):
                    continue
                child = Path(entry.path).resolve()
                if not in_browse_scope(child):
                    continue
                entries.append(
                    {
                        "name": entry.name,
                        "path": str(child),
                        "repo_path": to_workspace_repo_path(child, repo_root=root),
                        "kind": "directory" if is_dir else "file",
                    }
                )
    except PermissionError as exc:
        raise ValueError(f"Permission denied: {current}") from exc

    entries.sort(key=lambda item: (item["kind"] != "directory", item["name"].lower()))
    return {
        "current_path": str(current),
        "repo_path": to_workspace_repo_path(current, repo_root=root),
        "parent_path": parent_browse_path(current),
        "repo_root": str(root),
        "entries": entries,
    }


def import_display_path(path: str, *, browse_root: str) -> str:
    """How an imported file is shown: relative to the root it was browsed from.

    Two rules and no more — relative where the file is under `browse_root`,
    the absolute path everywhere else. A basename fallback is the drift R4
    forbids: 56 files in one directory all share one, and a bare filename
    reads as a real relative path to anyone looking at it (X6).
    """
    root = (browse_root or "").strip()
    if not root:
        return path
    try:
        return str(Path(path).resolve().relative_to(Path(root).resolve()))
    except ValueError:
        # silent-ok: relative_to raises ValueError to mean "not under root",
        # which is this function's other answer, not a failure
        return path


def read_import_files(paths: list[str]) -> list[tuple[str, str, str]]:
    """Each importable path as `(display name, content, resolved absolute path)`.

    The path travels BESIDE the name rather than inside it: `name` already
    feeds `source_label` and the parser's format detection, and one free-text
    field read two ways is the drift the inherited learnings name. The path is
    the resolved one, so two spellings of a file (a symlink and its target) are
    one provenance value and one display path.
    """
    files: list[tuple[str, str, str]] = []
    for raw in paths:
        text = raw.strip()
        if not text:
            continue
        target = assert_browse_allowed(Path(text))
        if not target.is_file():
            raise ValueError(f"Not a file: {text}")
        if not _is_importable_file(target.name):
            raise ValueError(f"Unsupported import file type: {target.name}")
        files.append((target.name, target.read_text(encoding="utf-8-sig"), str(target)))
    return files
