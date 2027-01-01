"""Whether a workspace copy can photograph a rendered surface.

The visual lane drives an instance and then captures it. Launch is
`.loregarden/instances.yaml`; capture is the committed `visual-qa` npm script
loregarden and lmkr-muse-build-172 already ship. `.loregarden/review.yaml` is
the Review page launcher and is not this declaration.

A file read, never a run: readiness asks this the same way it asks whether
`instances.yaml` is there. Script and entry must come from the same copy.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import Ticket, WorkItemType, Workspace
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.git.remote_base import REMOTE
from loregarden.services.target_branch import integration_branch_for
from loregarden.services.tree_root import TargetBranchError, subtree_root
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.worktree_service import WorktreeService
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: Token a hold names when the script is absent or names no entry file.
CAPTURE_RUNNER_TOKEN = "client/package.json scripts.visual-qa"

_CLIENT_PACKAGE = Path("client") / "package.json"
_ROOT_PACKAGE = Path("package.json")
_ENTRY_SUFFIXES = (".mjs", ".js", ".cjs", ".ts", ".mts")
_NO_SUCH_REF = 1
_REGULAR_FILE_MODES = frozenset({"100644", "100755"})


class _Scripts(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    visual_qa: str | None = Field(default=None, alias="visual-qa")


class _PackageJson(BaseModel):
    model_config = ConfigDict(extra="ignore")

    scripts: _Scripts | None = None


@dataclass(frozen=True)
class CaptureReading:
    """What one workspace copy says about capture, and what a hold should name."""

    declared: str
    missing: str
    package_rel: Path | None = None
    entry_rel: Path | None = None
    copy_root: Path | None = None
    copy_ref: str = ""
    repo_root: Path | None = None

    @property
    def is_declared(self) -> bool:
        return bool(self.declared)


@dataclass(frozen=True)
class _Copy:
    """One tree the reader may consult: a checkout on disk, or a git ref."""

    location: str
    root: Path | None = None
    ref: str = ""
    repo_root: Path | None = None


def capture_declaration(
    session: Session, workspace: Workspace, ticket: Ticket | None
) -> CaptureReading:
    """Whether ``workspace`` declares capture for ``ticket``, and what is missing.

    With no ticket (the doctor) the primary checkout is the only copy. With a
    ticket, copies are walked in `ticket_template_file` order and the first
    copy that declares capture wins.
    """
    root = resolve_workspace_root(workspace)
    copies = _copies(session, workspace, ticket, root)
    attempted: CaptureReading | None = None
    for copy in copies:
        reading = _read_copy(copy)
        if reading.is_declared:
            return reading
        if reading.missing != CAPTURE_RUNNER_TOKEN and attempted is None:
            attempted = reading
    if attempted is not None:
        return attempted
    return CaptureReading(declared="", missing=CAPTURE_RUNNER_TOKEN)


def capture_is_declared(session: Session, workspace: Workspace, ticket: Ticket | None) -> bool:
    return capture_declaration(session, workspace, ticket).is_declared


def capture_entry_named_by_package(package: Path, package_text: str) -> Path | None:
    """The on-copy entry ``scripts.visual-qa`` names, or None when that half is absent.

    Repair dates a git commit with the same parse the reader uses: a
    ``visual-qa`` script that names no entry file is not a declaration.
    """
    script = _script_of(package_text, _Copy(location="commit"), package)
    if script is None:
        return None
    entry = _entry_token(script)
    if entry is None:
        return None
    return _copy_relative_entry(package, entry)


def _copies(
    session: Session, workspace: Workspace, ticket: Ticket | None, root: Path
) -> list[_Copy]:
    primary = _Copy(location=str(root), root=root, repo_root=root)
    if ticket is None or ticket.workspace_id != workspace.id:
        return [primary]
    found: list[_Copy] = []
    worktree = WorktreeService(session, str(root)).active_worktree_for_ticket(ticket.id)
    if worktree is not None and worktree.worktree_path:
        on_disk = Path(worktree.worktree_path)
        if on_disk.is_dir():
            found.append(_Copy(location=str(on_disk), root=on_disk, repo_root=root))
    branches: list[str] = []
    if worktree is not None and worktree.branch:
        branches.append(worktree.branch)
    integration = _integration_branch(session, ticket)
    if integration and integration not in branches:
        branches.append(integration)
    if _is_git_work_tree(root):
        for branch in branches:
            found.append(_Copy(location=branch, ref=branch, repo_root=root))
    found.append(primary)
    if _is_git_work_tree(root):
        landed = _landed_ref(workspace, root)
        if landed:
            found.append(_Copy(location=landed, ref=landed, repo_root=root))
    return found


def _is_git_work_tree(path: Path) -> bool:
    return (path / ".git").exists()


def _integration_branch(session: Session, ticket: Ticket) -> str:
    try:
        return integration_branch_for(subtree_root(session, ticket))
    except TargetBranchError as exc:
        if ticket.work_item_type is not WorkItemType.INITIATIVE:
            logger.warning(
                "%s has no tree to read the capture runner from; using the primary checkout: %s",
                ticket.external_id,
                exc,
            )
        # silent-ok: an initiative roots no tree, so it has no branch to read; the primary checkout answers
        return ""


def _landed_ref(workspace: Workspace, root: Path) -> str:
    base = base_branch(workspace)
    for ref in (f"{REMOTE}/{base}", base):
        if _ref_exists(root, ref if "/" in ref else f"refs/heads/{ref}"):
            return ref if ref.startswith(REMOTE) else f"refs/heads/{ref}"
    return ""


def _read_copy(copy: _Copy) -> CaptureReading:
    client_text = _package_text(copy, _CLIENT_PACKAGE)
    root_text = _package_text(copy, _ROOT_PACKAGE)
    client = _script_of(client_text, copy, _CLIENT_PACKAGE)
    if client is not None:
        return _reading_for_script(copy, _CLIENT_PACKAGE, client)
    root = _script_of(root_text, copy, _ROOT_PACKAGE)
    if root is not None:
        return _reading_for_script(copy, _ROOT_PACKAGE, root)
    return CaptureReading(declared="", missing=CAPTURE_RUNNER_TOKEN)


def _script_of(text: str | None, copy: _Copy, package: Path) -> str | None:
    if text is None:
        return None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        logger.warning("%s on %s is unreadable JSON; capture is undeclared", package, copy.location)
        return None
    try:
        parsed = _PackageJson.model_validate(payload)
    except ValidationError:
        logger.warning(
            "%s on %s does not declare a string visual-qa script; capture is undeclared",
            package,
            copy.location,
        )
        return None
    if parsed.scripts is None or parsed.scripts.visual_qa is None:
        return None
    script = parsed.scripts.visual_qa.strip()
    return script or None


def _reading_for_script(copy: _Copy, package: Path, script: str) -> CaptureReading:
    entry = _entry_token(script)
    if entry is None:
        return CaptureReading(declared="", missing=CAPTURE_RUNNER_TOKEN)
    relative = _copy_relative_entry(package, entry)
    if relative is None:
        return CaptureReading(declared="", missing=entry)
    named = relative.as_posix()
    if not _entry_exists(copy, relative):
        return CaptureReading(declared="", missing=named)
    label = f"{package.as_posix()} scripts.visual-qa"
    return CaptureReading(
        declared=label,
        missing="",
        package_rel=package,
        entry_rel=relative,
        copy_root=copy.root,
        copy_ref=copy.ref,
        repo_root=copy.repo_root,
    )


def _copy_relative_entry(package: Path, entry: str) -> Path | None:
    """The entry path under the copy root, or None when the script names a file outside it.

    An absolute path replaces the copy root on join, and ``..`` walks off it.
    Either one can name a file that exists on the machine and still not be the
    entry this copy committed.
    """
    named = Path(entry)
    if named.is_absolute():
        return None
    parts: list[str] = []
    for part in Path(package.parent, named).parts:
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
            continue
        parts.append(part)
    if not parts:
        return None
    return Path(*parts)


def _entry_token(script: str) -> str | None:
    tokens = [token for token in script.split() if token and not token.startswith("-")]
    path_like = [token for token in tokens if "/" in token or token.endswith(_ENTRY_SUFFIXES)]
    return path_like[-1] if path_like else None


def _package_text(copy: _Copy, package: Path) -> str | None:
    if copy.root is not None:
        path = _resolved_file_on_copy(copy.root, package)
        if path is None:
            return None
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning("could not read %s: %s", path, exc)
            return None
    if copy.repo_root is None or not copy.ref:
        return None
    return _blob(copy.repo_root, copy.ref, package)


def _entry_exists(copy: _Copy, relative: Path) -> bool:
    if copy.root is not None:
        return _resolved_file_on_copy(copy.root, relative) is not None
    if copy.repo_root is None or not copy.ref:
        return False
    return _blob_exists(copy.repo_root, copy.ref, relative)


def _resolved_file_on_copy(root: Path, relative: Path) -> Path | None:
    """The file ``relative`` names when its resolved path stays inside ``root``."""
    target = root / relative
    try:
        resolved = target.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        logger.warning("capture path %s is not on copy %s", relative, root)
        return None
    if not resolved.is_file():
        return None
    return resolved


def _blob(repo_root: Path, ref: str, path: Path) -> str | None:
    if not _blob_exists(repo_root, ref, path):
        return None
    shown = _git(repo_root, "show", f"{ref}:{path.as_posix()}")
    if shown.returncode != 0:
        return None
    return shown.stdout


def _blob_exists(repo_root: Path, ref: str, path: Path) -> bool:
    """Whether ``path`` is a regular file on ``ref``, not a symlink off the copy."""
    if not _ref_exists(repo_root, ref):
        return False
    listed = _git(repo_root, "ls-tree", ref, "--", path.as_posix())
    if listed.returncode != 0 or not listed.stdout.strip():
        return False
    mode = listed.stdout.split(None, 1)[0]
    return mode in _REGULAR_FILE_MODES


def _ref_exists(repo_root: Path, ref: str) -> bool:
    probe = ref if ref.startswith("refs/") or "/" in ref else f"refs/heads/{ref}"
    exists = _git(repo_root, "rev-parse", "--verify", "--quiet", f"{probe}^{{commit}}")
    if exists.returncode == _NO_SUCH_REF:
        return False
    if exists.returncode != 0:
        logger.warning(
            "could not look for %s in %s while reading the capture runner: %s",
            ref,
            repo_root,
            exists.stderr.strip(),
        )
        return False
    return True


def _git(repo_root: Path, *args: str):
    return run_git(list(args), cwd=repo_root, capture_output=True, text=True, check=False)
