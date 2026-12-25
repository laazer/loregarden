"""Everything a product workspace's repository needs, as a ladder of steps that
each observe whether they are already satisfied.

Registering a workspace records a path. Making that path *runnable* was six
things somebody did by hand, in order, and the friction findings F-A to F-E on
lg-carry-product-817 are what that cost. This runs them, and — the part a
one-shot `initialize_repository` cannot do — says per step whether it did the
work now, found it already done, skipped it, or failed.

Two properties the shape is chosen for:

- **Every step observes the world, not a flag this tool wrote.** A repository
  somebody made by hand reads as `already`, and so does one this tool made. That
  is what makes a re-run honest rather than merely quiet.
- **A failure undoes nothing.** `initialize_repository` stays atomic *inside
  itself* (a half-made repository at a path that did not exist before is worse
  than none), and it is one rung. The rungs after it are independently
  resumable, so a failure at rung N leaves 1..N-1 on disk and names N.

An empty `repo_path` is refused before any rung runs.
`workspace_paths.resolve_repo_path` maps the empty string onto loregarden's own
checkout, which is a git repository — so without this, bootstrapping one of the
two live workspaces recorded that way would install a hook block into loregarden
itself and report it already done.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import assert_never

from loregarden.models.domain import Workspace, WorkspaceRootReason
from loregarden.services import workspace_github as github
from loregarden.services import workspace_integration as integration
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.organization_gate_service import HOOK_CONFIG_FILE, install_guarded
from loregarden.services.primary_checkout import DirtyPrimaryCheckoutError
from loregarden.services.shared_file_lock import (
    SharedFileBusy,
    SharedFileUnavailable,
    hold_shared_file,
)
from loregarden.services.workspace_github import GithubTarget
from loregarden.services.workspace_integration import Installer, InstallerError, InstallState
from loregarden.services.workspace_paths import resolve_workspace_root_with_reason
from loregarden.services.workspace_remote import web_url_for
from loregarden.services.workspace_repository import (
    SEED_LEFTHOOK,
    RepositoryInitError,
    RepositoryState,
    activate_hooks,
    initialize_repository,
    inspect_workspace,
)
from pydantic import BaseModel

logger = logging.getLogger(__name__)

#: What lefthook writes into every hook file it installs. Looked for in the
#: repository's own hooks directory, which is how "are the gates live?" is
#: answered by observation rather than by whether this run ran the installer.
LEFTHOOK_HOOK_MARKER = b"lefthook"

#: Hook files git ships as examples; never lefthook's.
_HOOK_SAMPLE_SUFFIX = ".sample"

#: Installer states that need no install: the block is current, or the
#: repository is loregarden's own, which carries both natively.
_SATISFIED = frozenset({InstallState.CURRENT, InstallState.BUILT_IN})


class BootstrapStep(StrEnum):
    """The rungs, in the order they run."""

    #: `git init -b main`, both blocks, and the initial commit holding them.
    REPO = "repo"
    #: loregarden's managed hook and AGENTS.md blocks, on a repository that
    #: already existed.
    BLOCKS = "blocks"
    #: `lefthook install`, so the gates run on commit.
    HOOKS_ACTIVE = "hooks_active"
    #: The private GitHub repository, as the named account.
    GITHUB_REPO = "github_repo"
    ORIGIN = "origin"
    PUSH = "push"


#: The rungs that reach GitHub, in order. Skipped as a block without the opt-in.
GITHUB_STEPS = (BootstrapStep.GITHUB_REPO, BootstrapStep.ORIGIN, BootstrapStep.PUSH)

LADDER = (BootstrapStep.REPO, BootstrapStep.BLOCKS, BootstrapStep.HOOKS_ACTIVE, *GITHUB_STEPS)


class StepState(StrEnum):
    #: Done by this run.
    DONE = "done"
    #: Was already true; this run changed nothing.
    ALREADY = "already"
    #: Nothing was run, and `detail` says why.
    SKIPPED = "skipped"
    #: `detail` names the reason. Nothing already done is undone.
    FAILED = "failed"


class StepResult(BaseModel):
    step: BootstrapStep
    state: StepState
    detail: str


class BootstrapReport(BaseModel):
    """What a bootstrap did, rung by rung — the MCP/CLI caller's whole answer."""

    slug: str
    repo_root: str
    #: Empty when the git hooks are active; otherwise what the operator must run.
    follow_up: str
    steps: list[StepResult]
    ok: bool
    failed_step: BootstrapStep | None = None


@dataclass(frozen=True)
class _Outcome:
    """One rung's result, plus what the next rungs need from it."""

    state: StepState
    detail: str
    follow_up: str = ""
    url: str = ""


def _report(workspace: Workspace, root: Path, results: list[StepResult], follow_up: str):
    failed = next((r.step for r in results if r.state is StepState.FAILED), None)
    return BootstrapReport(
        slug=workspace.slug,
        repo_root=str(root),
        follow_up=follow_up,
        steps=results,
        ok=failed is None,
        failed_step=failed,
    )


def _no_repo_path_refusal(workspace: Workspace) -> str:
    """Why a workspace recording no path at all is refused before any rung runs.

    Names the slug and the token so the operator knows which row to fix, and
    deliberately does NOT print what the empty string resolved to: that is
    loregarden's own checkout, and every rung below would write into it and
    report the workspace bootstrapped.
    """
    return (
        f"Workspace {workspace.slug} records an empty repo_path, so it has no repository: "
        "the empty string is not a path, and resolving it would reach loregarden's own "
        "checkout. Set repo_path to this project's checkout."
    )


def _refused(workspace: Workspace, reason: str) -> BootstrapReport:
    """Refuse before any rung runs: the first rung carries the reason, the rest never ran."""
    results = [
        StepResult(
            step=step,
            state=StepState.FAILED if step is BootstrapStep.REPO else StepState.SKIPPED,
            detail=reason
            if step is BootstrapStep.REPO
            else f"not reached: the {BootstrapStep.REPO} step failed",
        )
        for step in LADDER
    ]
    return BootstrapReport(
        slug=workspace.slug,
        repo_root="",
        follow_up="",
        steps=results,
        ok=False,
        failed_step=BootstrapStep.REPO,
    )


# ---- the rungs -------------------------------------------------------------------


def _repo(workspace: Workspace) -> _Outcome:
    found = inspect_workspace(workspace)
    if found.state is RepositoryState.REPOSITORY:
        return _Outcome(StepState.ALREADY, found.detail)
    try:
        created = initialize_repository(workspace)
    except RepositoryInitError as exc:
        return _Outcome(StepState.FAILED, str(exc))
    return _Outcome(
        StepState.DONE,
        f"initialized {created.root} on main with its first commit",
        # `initialize_repository` already ran `lefthook install`; the hooks rung
        # reads its answer rather than running it a second time.
        follow_up=created.follow_up,
    )


def _blocks(workspace: Workspace, root: Path) -> _Outcome:
    """Install loregarden's managed blocks, through the guarded installer.

    `install_guarded`, never `workspace_integration.install`: the hook
    installer rewrites `lefthook.yml`, and on a re-run that file may hold
    somebody's uncommitted edits.

    The seed is written **before** the installers are asked whether they can
    run, because "this repository has no `lefthook.yml`" is the one thing the
    seed exists to fix: `install-workspace-hooks.sh` reports `skip: … has no
    lefthook.yml` for the by-hand or cloned product repository, and answering
    that with `failed` reports this tool's own ordering as the workspace's
    problem — and skips every rung behind it, GitHub included.
    """
    try:
        seeded = _seed_hook_config(root)
    except InstallerError as exc:
        return _Outcome(StepState.FAILED, f"seeding {HOOK_CONFIG_FILE} failed: {exc}")
    statuses = [integration.installer_status(workspace, installer) for installer in Installer]
    outstanding = [status for status in statuses if status.state not in _SATISFIED]
    if not outstanding:
        return _Outcome(
            StepState.ALREADY, "; ".join(f"{s.installer}: {s.detail}" for s in statuses)
        )
    unavailable = [s for s in outstanding if s.state is InstallState.UNAVAILABLE]
    if unavailable:
        # Nothing was installed, so the seed this run wrote is now litter at a
        # path the repository's owner never asked for. Take it back.
        _unseed_hook_config(root, seeded)
        return _Outcome(
            StepState.FAILED,
            "; ".join(f"{s.installer} cannot be installed: {s.detail}" for s in unavailable),
        )
    installed = []
    for status in outstanding:
        try:
            now = install_guarded(workspace, status.installer, ignoring=seeded)
        except (InstallerError, DirtyPrimaryCheckoutError) as exc:
            return _Outcome(StepState.FAILED, f"installing {status.installer} failed: {exc}")
        installed.append(f"{status.installer}: {now.detail}")
    return _Outcome(StepState.DONE, "; ".join(installed))


def _seed_hook_config(root: Path) -> tuple[str, ...]:
    """Write `SEED_LEFTHOOK` if the repository has no lefthook config, and return
    the repo-relative paths this run created.

    F-A on lg-carry-product-817: the hooks installer needs a pre-commit commands
    map to insert into, and neither an empty repository nor somebody's clone has
    one. Written only when absent, so it cannot overwrite a person's config.

    The return value is what `install_guarded` may excuse from its clean-checkout
    guard. It is deliberately the paths *written here* rather than the constant
    `lefthook.yml`: to `git status` a file this function just created and a
    person's uncommitted edit to the same path look the same, and only the first
    is ours to overwrite.
    """
    config = root / HOOK_CONFIG_FILE
    try:
        with hold_shared_file(config, holder="workspace_bootstrap._seed_hook_config"):
            if config.exists():
                return ()
            config.write_text(SEED_LEFTHOOK, encoding="utf-8")
            return (HOOK_CONFIG_FILE,)
    except (SharedFileBusy, SharedFileUnavailable) as exc:
        raise InstallerError(str(exc)) from exc


def _unseed_hook_config(root: Path, seeded: tuple[str, ...]) -> None:
    """Remove a seed this run wrote, when it went unused.

    Only a file still holding exactly `SEED_LEFTHOOK` is removed: between the
    write and here an installer could have edited it, and a half-installed block
    is the owner's to read rather than ours to delete.
    """
    for name in seeded:
        path = root / name
        try:
            with hold_shared_file(path, holder="workspace_bootstrap._unseed_hook_config"):
                if path.read_text(encoding="utf-8") == SEED_LEFTHOOK:
                    path.unlink()
        except (OSError, SharedFileBusy, SharedFileUnavailable) as exc:
            logger.warning("could not remove the unused %s seed in %s: %s", name, root, exc)


def _hooks_are_active(root: Path) -> bool:
    """Whether lefthook's hooks are installed in this repository's hooks directory.

    `git rev-parse --git-path hooks` so a repository with `core.hooksPath` set is
    answered about the directory git would actually run.
    """
    found = run_git(
        ["rev-parse", "--git-path", "hooks"], cwd=root, capture_output=True, text=True, check=False
    )
    if found.returncode != 0:
        return False
    hooks = Path(found.stdout.strip())
    if not hooks.is_absolute():
        hooks = root / hooks
    if not hooks.is_dir():
        return False
    return any(_names_lefthook(path) for path in sorted(hooks.iterdir()))


def _names_lefthook(path: Path) -> bool:
    if not path.is_file() or path.suffix == _HOOK_SAMPLE_SUFFIX:
        return False
    try:
        return LEFTHOOK_HOOK_MARKER in path.read_bytes().lower()
    except OSError as exc:
        logger.warning("could not read the hook file %s: %s", path, exc)
        return False


def _hooks_active(root: Path, *, already_run: str | None) -> _Outcome:
    """Activate the git hooks, or say what the operator must still run.

    Never fails the ladder. An absent or failing `lefthook` is exactly the case
    `follow_up` exists to report, and the rungs after this one — the GitHub
    repository and its first push — do not depend on it.
    """
    if _hooks_are_active(root):
        return _Outcome(StepState.ALREADY, f"lefthook's git hooks are installed in {root}")
    follow_up = activate_hooks(root) if already_run is None else already_run
    if follow_up:
        return _Outcome(StepState.SKIPPED, follow_up, follow_up=follow_up)
    return _Outcome(StepState.DONE, f"`lefthook install` activated the git hooks in {root}")


def _github_repo(root: Path, target: GithubTarget) -> _Outcome:
    verified = github.verify_account(target, cwd=root)
    if not verified.ok:
        return _Outcome(StepState.FAILED, verified.detail)
    found = github.find_repo(target, cwd=root)
    if found.presence is github.RepoPresence.UNKNOWN:
        return _Outcome(StepState.FAILED, found.detail)
    if found.presence is github.RepoPresence.PRESENT:
        return _Outcome(StepState.ALREADY, found.detail, url=found.url)
    created = github.create_repo(target, cwd=root)
    if not created.ok:
        return _Outcome(StepState.FAILED, created.detail)
    return _Outcome(StepState.DONE, created.detail, url=created.url)


def _origin(root: Path, url: str) -> _Outcome:
    current = run_git(
        ["remote", "get-url", "origin"], cwd=root, capture_output=True, text=True, check=False
    )
    if current.returncode == 0:
        existing = current.stdout.strip()
        if _same_repository(existing, url):
            return _Outcome(StepState.ALREADY, f"origin is {existing}", url=url)
        return _Outcome(
            StepState.FAILED,
            f"origin already points at {existing}, not {url}; "
            "remove or repoint it yourself rather than having this overwrite it",
            url=url,
        )
    added = run_git(
        ["remote", "add", "origin", url], cwd=root, capture_output=True, text=True, check=False
    )
    if added.returncode != 0:
        return _Outcome(
            StepState.FAILED,
            f"`git remote add origin` failed: {added.stderr.strip() or f'exit {added.returncode}'}",
            url=url,
        )
    return _Outcome(StepState.DONE, f"origin set to {url}", url=url)


def _same_repository(existing: str, url: str) -> bool:
    """Whether two remote URLs name one repository, in either spelling.

    gh answers with the https URL, but an operator may switch a workspace to
    SSH (`git@github.com:owner/repo.git`) as every other workspace uses: over
    https the server's background `git ls-remote` asked the macOS keychain
    for credentials, and the keychain kept showing a password dialog (tinkercg,
    2026-12-06). Owner and name compare case-blind, as GitHub resolves them.
    """
    if existing == url:
        return True
    ours = web_url_for(existing)
    return bool(ours) and ours.casefold() == web_url_for(url).casefold()


def _push(root: Path, target: GithubTarget) -> _Outcome:
    token, missing = github.account_token(target)
    if not token:
        return _Outcome(StepState.FAILED, missing)
    local = run_git(
        ["rev-parse", github.MAIN], cwd=root, capture_output=True, text=True, check=False
    )
    if local.returncode != 0:
        return _Outcome(
            StepState.FAILED, f"no local `{github.MAIN}` to push: {local.stderr.strip()}"
        )
    remote, unreadable = github.remote_head(root, token=token)
    if unreadable:
        return _Outcome(StepState.FAILED, unreadable)
    if remote and remote == local.stdout.strip():
        return _Outcome(StepState.ALREADY, f"origin's {github.MAIN} is already {remote}")
    pushed = github.push_main(root, token=token)
    state = StepState.DONE if pushed.ok else StepState.FAILED
    return _Outcome(state, pushed.detail)


# ---- the ladder ------------------------------------------------------------------


def bootstrap_workspace(
    workspace: Workspace, *, github_target: GithubTarget | None = None
) -> BootstrapReport:
    """Run every rung this workspace's repository still needs, and report each one.

    `github_target` is the caller's explicit opt-in: without it the three GitHub
    rungs are skipped and nothing is created anywhere. Stops at the first
    failure, marks the rungs after it skipped, and writes nothing more.
    """
    root, reason = resolve_workspace_root_with_reason(workspace)
    match reason:
        case WorkspaceRootReason.EMPTY_REPO_PATH:
            return _refused(workspace, _no_repo_path_refusal(workspace))
        case WorkspaceRootReason.ORDINARY | WorkspaceRootReason.ROOT_NOT_A_DIRECTORY:
            # A root that is not there yet is the normal case for a new
            # workspace, not a refusal: `_repo` is the rung whose whole job is
            # calling `initialize_repository` to create the repository at that
            # path, so refusing here would make bootstrapping any new workspace
            # impossible.
            pass
        case _ as unreachable:
            assert_never(unreachable)

    results: list[StepResult] = []
    follow_up = ""
    repo_follow_up: str | None = None
    url = ""
    failed: BootstrapStep | None = None
    for step in LADDER:
        if failed is not None:
            results.append(
                StepResult(
                    step=step,
                    state=StepState.SKIPPED,
                    detail=f"not reached: the {failed} step failed",
                )
            )
            continue
        if step in GITHUB_STEPS and github_target is None:
            results.append(
                StepResult(
                    step=step,
                    state=StepState.SKIPPED,
                    detail="create_github was not set, so nothing was created on GitHub",
                )
            )
            continue
        outcome = _run_step(step, workspace, root, github_target, repo_follow_up, url)
        if step is BootstrapStep.REPO:
            repo_follow_up = outcome.follow_up if outcome.state is StepState.DONE else None
        if step is BootstrapStep.HOOKS_ACTIVE:
            follow_up = outcome.follow_up
        if outcome.url:
            url = outcome.url
        results.append(StepResult(step=step, state=outcome.state, detail=outcome.detail))
        if outcome.state is StepState.FAILED:
            failed = step
    return _report(workspace, root, results, follow_up)


def _run_step(
    step: BootstrapStep,
    workspace: Workspace,
    root: Path,
    target: GithubTarget | None,
    repo_follow_up: str | None,
    url: str,
) -> _Outcome:
    if step is BootstrapStep.REPO:
        return _repo(workspace)
    if step is BootstrapStep.BLOCKS:
        return _blocks(workspace, root)
    if step is BootstrapStep.HOOKS_ACTIVE:
        return _hooks_active(root, already_run=repo_follow_up)
    assert target is not None  # noqa: S101 — the loop skips these rungs without it
    if step is BootstrapStep.GITHUB_REPO:
        return _github_repo(root, target)
    if step is BootstrapStep.ORIGIN:
        return _origin(root, url)
    return _push(root, target)
