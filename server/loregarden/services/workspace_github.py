"""The `gh` calls creating a product repository needs, as a named account.

`gh` acts as whichever account is *active* on the machine, and on a machine
signed in to several that is a setting anything can flip with `gh auth switch`.
Creating a product's repository under the wrong account, or pushing its first
commit there, is not something a later run can tell happened. So every call here
carries the named account's own token (`git_subprocess.gh_token_for_user`, read
from `gh`'s keyring) and never falls back to the active one, and the account is
checked against what GitHub answers *before* anything is created.

The push gets the same treatment. An https `origin` resolves its credential
through a helper, so a bare `git push` authenticates as whatever
`gh auth git-credential` answers for the active account. `PUSH_CREDENTIAL_CONFIG`
clears the helper list for that one command and supplies the token from the
child's environment instead, so the token never reaches an argv (and therefore
never `ps` or a log, which is the standing rule in `run_output_files.py`).

Nothing here decides *whether* to reach GitHub; `workspace_bootstrap` does.
Every function returns a result carrying its failure rather than raising, which
is how the ladder names the step that failed instead of dying mid-way.
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from loregarden.services.git.git_subprocess import (
    GhAccountUnavailable,
    gh_token_for_user,
    run_gh,
    run_git,
)
from pydantic import BaseModel, ConfigDict, ValidationError

logger = logging.getLogger(__name__)

GH_TIMEOUT_SECONDS = 60
GIT_REMOTE_TIMEOUT_SECONDS = 180

#: The branch a bootstrapped repository is created on and pushed.
MAIN = "main"

#: What `gh` says when the repository is simply not there, as against a `gh`
#: that could not answer at all. Its own wording, from the GraphQL error.
_ABSENT_MARKER = "could not resolve"

#: Clears git's credential-helper list for one command, then answers from the
#: token in the child's environment. Without the empty value first, the ambient
#: helper is consulted before ours and its account wins — which is the
#: wrong-identity push this exists to prevent.
PUSH_CREDENTIAL_CONFIG = (
    "-c",
    "credential.helper=",
    "-c",
    'credential.helper=!f() { printf "username=x-access-token\\npassword=%s\\n" "$GH_TOKEN"; }; f',
)


@dataclass(frozen=True)
class GithubTarget:
    """The repository to create, and the account to create it as."""

    account: str
    name: str
    private: bool = True

    @property
    def full_name(self) -> str:
        return f"{self.account}/{self.name}"


class RepoPresence(StrEnum):
    PRESENT = "present"
    ABSENT = "absent"
    #: `gh` could not answer. Not the same as absent, and never treated as it:
    #: creating on an unknown answer is how a second repository appears.
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class GhResult:
    """One `gh` call's outcome, carrying its failure rather than raising it."""

    ok: bool
    detail: str
    url: str = ""


@dataclass(frozen=True)
class RepoLookup:
    presence: RepoPresence
    detail: str
    url: str = ""


class _RepoView(BaseModel):
    """The fields `gh repo view --json` is asked for."""

    model_config = ConfigDict(extra="ignore")

    url: str
    isPrivate: bool = True  # noqa: N815 — gh's own JSON key


def _token(target: GithubTarget) -> tuple[str, str]:
    """`(token, "")` for the named account, or `("", why not)`."""
    try:
        return gh_token_for_user(target.account), ""
    except GhAccountUnavailable as exc:
        return "", str(exc)


def _gh(args: list[str], *, cwd: Path, token: str) -> GhResult:
    """One `gh` call as `token`'s account, with a missing or hung `gh` as a failure."""
    try:
        done = run_gh(args, cwd=cwd, gh_token=token, timeout=GH_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("gh %s could not run in %s: %s", " ".join(args[:2]), cwd, exc)
        return GhResult(ok=False, detail=f"`gh {' '.join(args[:2])}` could not run: {exc}")
    if done.returncode != 0:
        reason = (done.stderr or done.stdout).strip() or f"gh exited {done.returncode}"
        return GhResult(ok=False, detail=reason)
    return GhResult(ok=True, detail=done.stdout.strip(), url=done.stdout.strip())


def verify_account(target: GithubTarget, *, cwd: Path) -> GhResult:
    """Check GitHub answers for `target.account` under that account's own token.

    A token that resolves but answers for another login is a stale keyring entry
    or a token pasted for the wrong account, and the create that followed it
    would land in somebody else's namespace.
    """
    token, missing = _token(target)
    if not token:
        return GhResult(ok=False, detail=missing)
    answered = _gh(["api", "user", "--jq", ".login"], cwd=cwd, token=token)
    if not answered.ok:
        return GhResult(
            ok=False, detail=f"gh could not act as {target.account!r}: {answered.detail}"
        )
    login = answered.detail.strip()
    if login != target.account:
        return GhResult(
            ok=False,
            detail=f"gh's token for {target.account!r} answers for {login!r}; "
            "nothing was created. Re-authenticate that account with `gh auth login`.",
        )
    return GhResult(ok=True, detail=f"gh acts as {login}")


def find_repo(target: GithubTarget, *, cwd: Path) -> RepoLookup:
    """Whether `target` already exists on GitHub, and its remote URL when it does."""
    token, missing = _token(target)
    if not token:
        return RepoLookup(RepoPresence.UNKNOWN, missing)
    found = _gh(["repo", "view", target.full_name, "--json", "url,isPrivate"], cwd=cwd, token=token)
    if not found.ok:
        if _ABSENT_MARKER in found.detail.lower():
            return RepoLookup(RepoPresence.ABSENT, f"{target.full_name} does not exist yet")
        return RepoLookup(
            RepoPresence.UNKNOWN,
            f"gh could not say whether {target.full_name} exists: {found.detail}",
        )
    try:
        view = _RepoView.model_validate_json(found.detail)
    except ValidationError as exc:
        return RepoLookup(RepoPresence.UNKNOWN, f"gh repo view printed an unexpected shape: {exc}")
    return RepoLookup(
        RepoPresence.PRESENT, f"{target.full_name} already exists on GitHub", url=view.url
    )


def create_repo(target: GithubTarget, *, cwd: Path) -> GhResult:
    """Create `target` on GitHub as its named account, and return its remote URL.

    The URL is `gh`'s own answer, never an `https://github.com/<owner>/<name>`
    built here: only `gh` knows the host and the owner it actually created under.
    """
    token, missing = _token(target)
    if not token:
        return GhResult(ok=False, detail=missing)
    visibility = "--private" if target.private else "--public"
    created = _gh(["repo", "create", target.full_name, visibility], cwd=cwd, token=token)
    if not created.ok:
        return GhResult(
            ok=False, detail=f"`gh repo create {target.full_name}` failed: {created.detail}"
        )
    url = created.url.splitlines()[-1].strip() if created.url else ""
    if not url:
        return GhResult(
            ok=False,
            detail=f"`gh repo create {target.full_name}` printed no URL, so `origin` has nothing to point at",
        )
    return GhResult(ok=True, detail=f"created {target.full_name} ({visibility[2:]})", url=url)


def account_token(target: GithubTarget) -> tuple[str, str]:
    """The named account's token for the git steps, or `("", why not)`."""
    return _token(target)


def remote_head(root: Path, *, token: str) -> tuple[str, str]:
    """`(sha of main on origin, "")`, or `("", why not)`. Empty sha means no `main`."""
    try:
        done = run_git(
            [*PUSH_CREDENTIAL_CONFIG, "ls-remote", "origin", f"refs/heads/{MAIN}"],
            cwd=root,
            gh_token=token,
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_REMOTE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "", f"could not read `origin`: {exc}"
    if done.returncode != 0:
        return (
            "",
            f"`git ls-remote origin` failed: {done.stderr.strip() or f'exit {done.returncode}'}",
        )
    first = done.stdout.split()
    return (first[0] if first else ""), ""


def push_main(root: Path, *, token: str) -> GhResult:
    """Push `main` to `origin` as the token's account, and verify it landed.

    `git push` exiting 0 is not evidence that `main` landed where it was meant
    to: a push that authenticated as another account lands in that account's
    repository and still exits 0. So the remote's `main` is read back and
    compared with the local one.

    `--no-verify` because git runs the *target* repository's `pre-push` hook as
    a child of this command, which does two things neither this function nor its
    caller wants. It hands `GH_TOKEN` — the named account's credential, scoped
    this carefully on purpose — to a hook loregarden does not own and did not
    write. And it runs that repository's pre-push gates, whose verdict is about
    the code somebody will later push there, not about this first commit
    landing; a red one would strand the workspace with `origin` set and nothing
    on it. Suppressed for this one command only: nothing is written into the
    target's hook wiring, so its own pushes stay gated. `ls-remote` needs none
    of this, because it spawns no hook.
    """
    local = run_git(["rev-parse", MAIN], cwd=root, capture_output=True, text=True, check=False)
    if local.returncode != 0:
        return GhResult(ok=False, detail=f"no local `{MAIN}` to push: {local.stderr.strip()}")
    try:
        pushed = run_git(
            [*PUSH_CREDENTIAL_CONFIG, "push", "--no-verify", "-u", "origin", MAIN],
            cwd=root,
            gh_token=token,
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_REMOTE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return GhResult(ok=False, detail=f"`git push` could not run: {exc}")
    if pushed.returncode != 0:
        return GhResult(
            ok=False,
            detail=f"`git push origin {MAIN}` failed: "
            f"{pushed.stderr.strip() or f'exit {pushed.returncode}'}",
        )
    remote, unreadable = remote_head(root, token=token)
    if unreadable:
        return GhResult(ok=False, detail=f"pushed, but {unreadable}")
    if remote != local.stdout.strip():
        return GhResult(
            ok=False,
            detail=f"`git push` exited 0 but `origin`'s {MAIN} is {remote or 'absent'}, "
            f"not {local.stdout.strip()}: the push did not land in this repository",
        )
    return GhResult(ok=True, detail=f"{MAIN} is on origin at {remote}")
