"""Run the organization guardrails against a workspace, on demand.

The same checks run automatically twice — pre-commit in each repo, and as a
transition gate on every stage. This is the third way in: an agent (or a human at
the CLI) asking "would the gate pass?" *before* spending a stage on the answer.

The checkers themselves live in ``.lefthook/scripts`` and are deliberately
stdlib-only, workspace-agnostic scripts rather than importable modules: they have
to run inside a git hook in a repo that has no loregarden venv. This service is
the thin adapter that resolves a workspace slug to a repo path and reports what
they said. Which gates exist, and how each one runs, come from
``workspace-gates.sh`` — the same dispatcher pre-commit and orchestration call —
so this cannot drift from what they enforce.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import assert_never

from loregarden.config import settings
from loregarden.models.domain import PrimaryCheckoutUse, Workspace, WorkspaceRootReason
from loregarden.services import workspace_integration as integration
from loregarden.services.primary_checkout import DirtyPrimaryCheckoutError, require_clean_checkout
from loregarden.services.workspace_integration import (
    Installer,
    InstallerError,
    InstallerStatus,
    InstallState,
)
from loregarden.services.workspace_paths import (
    resolve_workspace_root,
    resolve_workspace_root_with_reason,
)
from sqlmodel import Session, select

CHECK_TIMEOUT_SECONDS = 300
#: The one list of workspace-agnostic gates; pre-commit and orchestration run it too.
GATES_DISPATCHER = "workspace-gates.sh"
#: The gates' "could not run" exit (EX_UNAVAILABLE), distinct from "found violations".
EX_UNAVAILABLE = 69
FAILURE_DETAIL_CHARS = 2000


class OrganizationAction(StrEnum):
    """What the caller wants done."""

    #: Report violations in the workspace's current changes. Read-only.
    CHECK = "check"
    #: Report whether the workspace's pre-commit hooks carry the managed block.
    HOOKS_STATUS = "hooks_status"
    #: Write/refresh that block. The only action that mutates another repo.
    INSTALL_HOOKS = "install_hooks"

    @classmethod
    def try_parse(cls, name: str) -> OrganizationAction | None:
        try:
            return cls(name)
        except ValueError:
            return None


class OrganizationScope(StrEnum):
    """Which diff the checks are scoped to; mirrors the checkers' --scope."""

    STAGED = "staged"
    WORKTREE = "worktree"
    BRANCH = "branch"

    @classmethod
    def try_parse(cls, name: str) -> OrganizationScope | None:
        try:
            return cls(name)
        except ValueError:
            return None


READ_ONLY_ACTIONS: frozenset[OrganizationAction] = frozenset(
    {OrganizationAction.CHECK, OrganizationAction.HOOKS_STATUS}
)


@dataclass(frozen=True)
class CheckerResult:
    checker: str
    ok: bool
    findings: list[str] = field(default_factory=list)
    message: str = ""


def remedy_for_reason(reason: WorkspaceRootReason, workspace: Workspace, root: Path) -> str:
    """What an operator or agent does about the rung this workspace landed on.

    Total over the vocabulary, with no shared sentence and no generic arm: a
    recovery hint that reads the same for two different states tells the reader
    nothing the machine token had not already said, and one that says "retry"
    sends an agent back at a path that cannot work.

    Every member names the act that recovers — the setting to change, the tool
    to run, or the checkout to point at. The two fallbacks differ in what they
    may print: the empty-`repo_path` sentence must NOT carry `root`, because
    `root` there is loregarden's own checkout and printing it is how the
    message tells the operator their workspace is fine.
    """
    match reason:
        case WorkspaceRootReason.ORDINARY:
            return (
                f"No change needed: {workspace.slug}'s repo_path records a path and the "
                f"resolved checkout {root} is a directory."
            )
        case WorkspaceRootReason.EMPTY_REPO_PATH:
            return (
                f"Workspace {workspace.slug} records an empty repo_path, so this gate ran "
                "against loregarden's own checkout rather than that project. Set repo_path "
                "in workspace settings to the project's checkout, then run "
                "loregarden_bootstrap_workspace."
            )
        case WorkspaceRootReason.ROOT_NOT_A_DIRECTORY:
            return (
                f"Workspace {workspace.slug}'s repo_path resolves to {root}, which is not a "
                "directory, so the gate scripts had no tree to read. Point repo_path at the "
                "project's checkout, or run loregarden_bootstrap_workspace to create the "
                "repository there."
            )
        case _ as unreachable:
            assert_never(unreachable)


@dataclass(frozen=True)
class OrganizationReport:
    action: OrganizationAction
    workspace_slug: str
    workspace_root: str
    #: Which rung of the root resolution produced `workspace_root`, and what to
    #: do about it. Additive beside `workspace_root` and always present, so an
    #: agent can branch on `reason` without first handling a missing key.
    #: Neither moves `ok`, which keeps meaning "every checker passed" —
    #: whether a worktree-versus-primary-checkout mismatch should make this
    #: gate report not-ok is sibling lg-carry-product-823's question.
    reason: WorkspaceRootReason
    reason_remedy: str
    ok: bool
    results: list[CheckerResult] = field(default_factory=list)

    def as_payload(self) -> dict:
        return {
            "action": self.action.value,
            "workspace_slug": self.workspace_slug,
            "workspace_root": self.workspace_root,
            "reason": self.reason.value,
            "reason_remedy": self.reason_remedy,
            "ok": self.ok,
            "finding_count": sum(len(r.findings) for r in self.results),
            "results": [
                {
                    "checker": r.checker,
                    "ok": r.ok,
                    "findings": r.findings,
                    "message": r.message,
                }
                for r in self.results
            ],
        }


def _scripts_dir() -> Path:
    return settings.repo_root / ".lefthook" / "scripts"


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=CHECK_TIMEOUT_SECONDS,
        check=False,
    )


#: One violation, as the gates print it: most as ` - <finding>`, the
#: silent-except and ceiling-marker gates as `   <path>:<line>: <why>`, and the
#: TypeScript gates on stderr rather than stdout. Reading only the first shape
#: on stdout left four of the seven gates' findings unread: the gate still
#: failed, but with no findings it could not be narrowed to the lines a merge
#: turn wrote (`integration_merge_agent._resolution_failures`), so a branch's
#: own debt refused a resolution that added none (lor-shared-groundwork-52,
#: 2026-12-02: `py_silent_except_check.py: failed (exit 1)`, no findings).
_FINDING_LINE = re.compile(r"^(?: - (?P<listed>.+)| {3}(?P<located>\S+:\d+: .+))$")


def _parse_findings(stdout: str, stderr: str = "") -> list[str]:
    """Every violation the checker printed, on either stream, in order."""
    findings: list[str] = []
    for line in (stdout + "\n" + stderr).splitlines():
        match = _FINDING_LINE.match(line)
        if match:
            findings.append((match["listed"] or match["located"]).strip())
    return findings


def _failure_message(completed: subprocess.CompletedProcess[str]) -> str:
    # All of it, capped: a crash's first line is often just node's loader frame,
    # with the actual cause ("Cannot find module …") a few lines below.
    detail = completed.stderr.strip()[:FAILURE_DETAIL_CHARS]
    verdict = (
        f"could not run (exit {completed.returncode})"
        if completed.returncode == EX_UNAVAILABLE
        else f"failed (exit {completed.returncode})"
    )
    return f"{verdict}: {detail}" if detail else verdict


def _checker_result(checker: str, argv: list[str]) -> CheckerResult:
    try:
        completed = _run(argv)
    except subprocess.TimeoutExpired:
        return CheckerResult(checker, ok=False, message=f"timed out after {CHECK_TIMEOUT_SECONDS}s")
    except OSError as exc:
        # Missing interpreter (no node on this machine) is a real answer, not a
        # crash: report it instead of failing the whole call.
        return CheckerResult(checker, ok=False, message=str(exc))
    ok = completed.returncode == 0
    return CheckerResult(
        checker,
        ok=ok,
        findings=_parse_findings(completed.stdout, completed.stderr),
        message="" if ok else _failure_message(completed),
    )


def _gate_argv(scripts: Path, checker: str) -> list[str] | None:
    """How ``workspace-gates.sh`` runs a gate; ``None`` for a kind it does not know.

    Python goes through ``server_python.sh``: the checkers need >=3.11, and a bare
    ``python3`` is whatever the host PATH resolves (3.9 on macOS).
    """
    runners = {
        ".py": ["bash", str(scripts / "server_python.sh")],
        ".cjs": ["node"],
    }
    runner = runners.get(Path(checker).suffix)
    return None if runner is None else [*runner, str(scripts / checker)]


#: Not a workspace gate: it grades one merge commit, not a diff scope.
MERGE_DROPS_CHECK = "merge_drops_check.py"


def check_merge_drops(repo: Path, commit: str) -> CheckerResult:
    """Files only ``commit``'s first-parent branch added, which the merge deleted.

    One finding per dropped path; ``ok`` False with no findings when the check
    could not run.
    """
    argv = _gate_argv(_scripts_dir(), MERGE_DROPS_CHECK)
    if argv is None:
        return CheckerResult(MERGE_DROPS_CHECK, ok=False, message="no runner for a .py checker")
    return _checker_result(MERGE_DROPS_CHECK, [*argv, "--commit", commit, "--repo", str(repo)])


class GateListError(RuntimeError):
    """The dispatcher could not say which gates exist."""


def list_gates() -> list[str]:
    """The gates ``workspace-gates.sh --list`` names — the single list of them."""
    completed = _run(["bash", str(_scripts_dir() / GATES_DISPATCHER), "--list"])
    gates = completed.stdout.split()
    if completed.returncode != 0 or not gates:
        raise GateListError(
            f"{GATES_DISPATCHER} --list exited {completed.returncode} "
            f"with {len(gates)} gates: {completed.stderr.strip()}"
        )
    return gates


def check_workspace(workspace: Workspace, scope: OrganizationScope) -> list[CheckerResult]:
    return check_repo(resolve_workspace_root(workspace), scope)


def check_repo(root: Path, scope: OrganizationScope, *, base: str = "") -> list[CheckerResult]:
    """Every gate against the checkout at ``root``, diff-scoped by ``scope``.

    ``base`` is the gates' ``--base``: what ``worktree`` and ``branch`` diff
    from. Empty leaves each gate's own default (the repository's trunk).
    """
    scripts = _scripts_dir()
    common = ["--repo", str(root), "--scope", scope.value, *(["--base", base] if base else [])]
    try:
        gates = list_gates()
    except (GateListError, OSError, subprocess.TimeoutExpired) as exc:
        # An empty list here would read as "every gate passed".
        return [CheckerResult(GATES_DISPATCHER, ok=False, message=f"could not list gates: {exc}")]

    def run_gate(checker: str) -> CheckerResult:
        argv = _gate_argv(scripts, checker)
        if argv is None:
            return CheckerResult(
                checker, ok=False, message=f"no runner for {checker!r} (unknown file type)"
            )
        return _checker_result(checker, [*argv, *common])

    # The gates are independent read-only subprocesses: run together, a call
    # takes the slowest gate's time rather than the sum (13.7s -> one gate's
    # worth on this tree, 2026-12-19). `map` keeps the results in gate order.
    if not gates:
        return []
    with ThreadPoolExecutor(max_workers=len(gates), thread_name_prefix="org-gate") as pool:
        return list(pool.map(run_gate, gates))


#: The file `install-workspace-hooks.sh` writes the hook block into.
HOOK_CONFIG_FILE = "lefthook.yml"


def install_guarded(
    workspace: Workspace, installer: Installer, *, ignoring: Iterable[str] = ()
) -> InstallerStatus:
    """Install or refresh one block, refusing to overwrite uncommitted edits to
    the file it rewrites.

    The one install path for an agent (`install_hooks`) and the page alike.
    The hook installer rewrites `lefthook.yml`, so it refuses
    (`DirtyPrimaryCheckoutError`) only when that file holds uncommitted edits,
    and leaves unrelated work-in-progress alone (864).

    `ignoring` are paths the *caller* wrote in this operation and therefore owns.
    `workspace_bootstrap` seeds `lefthook.yml` into a repository that has none,
    and an untracked file it just created is indistinguishable, to `git status`,
    from a person's uncommitted edit to the same path. Only the path the caller
    actually seeded may be named: passing `lefthook.yml` unconditionally would
    make this overwrite exactly the edit it exists to protect.
    """
    if installer is Installer.HOOKS:
        require_clean_checkout(
            resolve_workspace_root(workspace),
            use=PrimaryCheckoutUse.HOOK_INSTALL,
            ignoring=ignoring,
            watching=(HOOK_CONFIG_FILE,),
        )
    return integration.install(workspace, installer)


def hooks_result(workspace: Workspace, *, install: bool) -> CheckerResult:
    try:
        status = (
            install_guarded(workspace, Installer.HOOKS)
            if install
            else integration.installer_status(workspace, Installer.HOOKS)
        )
    except (DirtyPrimaryCheckoutError, InstallerError) as exc:
        return CheckerResult("hooks", ok=False, message=str(exc))
    return CheckerResult("hooks", ok=status.state is InstallState.CURRENT, message=status.detail)


class UnknownWorkspaceError(ValueError):
    """Raised when a slug names no workspace — the caller's error, not a crash."""


def workspace_for_slug(session: Session, workspace_slug: str) -> Workspace:
    workspace = session.exec(select(Workspace).where(Workspace.slug == workspace_slug)).first()
    if workspace is None:
        raise UnknownWorkspaceError(f"no workspace with slug {workspace_slug!r}")
    return workspace


def run_organization_gate(
    workspace: Workspace,
    action: OrganizationAction,
    scope: OrganizationScope = OrganizationScope.WORKTREE,
) -> OrganizationReport:
    if action is OrganizationAction.CHECK:
        results = check_workspace(workspace, scope)
    else:
        results = [hooks_result(workspace, install=action is OrganizationAction.INSTALL_HOOKS)]
    root, reason = resolve_workspace_root_with_reason(workspace)
    return OrganizationReport(
        action=action,
        workspace_slug=workspace.slug,
        workspace_root=str(root),
        reason=reason,
        reason_remedy=remedy_for_reason(reason, workspace, root),
        ok=all(result.ok for result in results),
        results=results,
    )
