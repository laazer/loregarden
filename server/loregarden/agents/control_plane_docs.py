"""This control plane's agent docs, put in the run's tree so the paths its prompts name resolve.

The role prompts are loregarden's, and they tell an agent to "Read
`agent_context/agents/common_assets/loregarden_mcp_v1.md`" and the like. That
path is relative, so it resolves in the run's tree: the workspace's repository.
A workspace with no `agent_context` has nothing there, and one with its own copy
has a fork. Blobert's is a symlink to a folder outside git whose MCP module
dates from July: it names neither Codex's tool names nor the CLI's read-only
sandbox, so its ac_gate agent read it, called the CLI, and blocked on a
read-only database two nights running (2026-12-08 and 12-09).

So each stage run's environment gets this control plane's own copy, mirrored
into ``.loregarden/agent_context/`` in the run's tree with a ``.gitignore`` of
``*`` (as the handoff export does), and the role prompt's references to a doc
that copy holds are pointed at it. A workspace's own `agent_context` is never
written, and a reference to a doc loregarden does not have (a workspace's own
GDScript rules, say) is left as it was.

Loregarden's own repository is left alone: a branch there may be editing the
docs, and its tree already holds the version that branch means.
"""

from __future__ import annotations

import filecmp
import logging
import re
import shutil
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from loregarden.config import settings
from loregarden.services.git.git_subprocess import run_git

logger = logging.getLogger(__name__)

#: Where the docs go, relative to the run's tree.
STAGED_ROOT = Path(".loregarden/agent_context")
#: The parts of this control plane's `agent_context` its prompts send agents to.
MIRRORED = (Path("agents/common_assets"), Path("skills"))
#: `agent_context/<path>` not already under another directory: never the
#: staged copy's own `.loregarden/agent_context/...`.
_REFERENCE = re.compile(r"(?<![\w./-])agent_context/(?P<path>[\w./-]*[\w-])")


@dataclass(frozen=True)
class StagedDocs:
    """What a run's tree was given. ``root`` is None when nothing was staged, and why."""

    root: Path | None
    #: Why nothing was staged: loregarden's own repository, or a failure.
    skipped: str = ""


def stage_control_plane_docs(repo_root: Path) -> StagedDocs:
    """Mirror this control plane's docs into ``repo_root``; never raises.

    A failure is logged and staged nothing, so the prompt keeps its original
    references: the MCP module itself is still embedded in every prompt
    (`mcp_context.load_loregarden_mcp_doc`), so the agent is never left without it.
    """
    if _is_control_plane_repo(repo_root):
        return StagedDocs(None, "the control plane's own repository holds its docs")
    root = repo_root / STAGED_ROOT
    try:
        for part in MIRRORED:
            _mirror(settings.agent_context_dir / part, root / part)
        ignore = root / ".gitignore"
        if not ignore.is_file():
            ignore.write_text("*\n", encoding="utf-8")
    except OSError as exc:
        logger.warning(
            "Could not put loregarden's agent docs in %s; its prompt names the "
            "workspace's own paths instead: %s",
            repo_root,
            exc,
        )
        return StagedDocs(None, f"{type(exc).__name__}: {exc}")
    return StagedDocs(root)


def point_at_staged_docs(text: str, staged: StagedDocs) -> str:
    """``text`` with each `agent_context/<file>` the staged copy holds pointed at that copy."""
    root = staged.root
    if root is None:
        return text

    def _swap(match: re.Match[str]) -> str:
        if (root / match.group("path")).is_file():
            return f"{STAGED_ROOT.as_posix()}/{match.group('path')}"
        return match.group(0)

    return _REFERENCE.sub(_swap, text)


def _mirror(source: Path, target: Path) -> None:
    """Make ``target`` hold exactly ``source``'s files, writing only what changed."""
    if not source.is_dir():
        raise FileNotFoundError(f"loregarden's agent docs are missing at {source}")
    wanted = {path.relative_to(source) for path in source.rglob("*") if path.is_file()}
    for rel in sorted(wanted):
        src, dst = source / rel, target / rel
        if dst.is_file() and filecmp.cmp(src, dst, shallow=False):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    if target.is_dir():
        for path in sorted(target.rglob("*"), reverse=True):
            if path.is_file() and path.relative_to(target) not in wanted:
                path.unlink()
            elif path.is_dir() and not any(path.iterdir()):
                path.rmdir()


def _is_control_plane_repo(repo_root: Path) -> bool:
    """Whether ``repo_root`` is a checkout of loregarden's own repository."""
    theirs = _common_dir(str(repo_root))
    return theirs is not None and theirs == _common_dir(str(settings.repo_root))


@cache
def _common_dir(path: str) -> str | None:
    done = run_git(
        ["rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=path,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        logger.warning(
            "git rev-parse failed in %s; treating it as a workspace's tree: %s",
            path,
            (done.stderr or "").strip()[:300],
        )
        return None
    return str(Path(done.stdout.strip()).resolve())
