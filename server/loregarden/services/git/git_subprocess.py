"""Single chokepoint for shelling out to git, and to `gh`, which runs git itself.

Git exports GIT_DIR — and, depending on the command, GIT_WORK_TREE and
GIT_INDEX_FILE — into the environment of hooks and of anything they spawn. Those
variables bind the child process to *that* repository and **override `cwd`**, so
a service that runs `git -C /some/workspace status` from inside a hook silently
operates on the repo the hook fired for. That is the exact failure the pre-push
suite hit: tests building throwaway repos in `tmp_path` inherited a worktree's
GIT_DIR and died on `git add .` with exit 128.

`.lefthook/scripts/hook-noninteractive.sh` unsets those vars at the hook layer,
which fixes pushes. It does nothing for the server running under any other
parent that has them set, so every git invocation in the server goes through
here and the child never inherits the binding.
"""

from __future__ import annotations

import fcntl
import logging
import os
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from loregarden.core.process_tree import kill_tree
from loregarden.services.git.native_git import git_binary
from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

# Variables that rebind git to a different repository, index, object store, or
# pathspec root, or inject configuration into it. GIT_DIR/GIT_WORK_TREE are the
# ones that caused the worktree breakage; the rest travel with them out of a hook
# and would point an otherwise scrubbed child back at the wrong repo state.
#
# The hazard is config arriving through the environment, and it has TWO spellings:
# `GIT_CONFIG_COUNT` with its `GIT_CONFIG_KEY_*`/`GIT_CONFIG_VALUE_*` pairs, and
# `GIT_CONFIG_PARAMETERS` — the one git itself sets to propagate `-c` to its own
# subprocesses, which is why it reaches us from any ancestor that used `-c`.
# Enumerating one spelling leaves the chokepoint open: `safe.bareRepository
# =explicit` arriving this way already made every test that builds a bare origin
# fail at setup, and `core.hooksPath` arriving the same way would be a hook-bypass
# route past `agents/hook_bypass_guard.py`.
GIT_LOCATION_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_PARAMETERS",
)

#: Ad-hoc config git reads from `GIT_CONFIG_KEY_<n>`/`GIT_CONFIG_VALUE_<n>` pairs,
#: counted by `GIT_CONFIG_COUNT`. One pair setting `core.attributesFile` can mark
#: sources `-diff`, which empties a diff while `--name-only` still lists the file
#: — the environment reaching the hole a committed `.gitattributes` opens.
GIT_CONFIG_ENV_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")

#: Set on every git (and gh) command the server runs, so the repo's own hooks can
#: tell its worktrees from one a person or agent made in a shell. A server-made
#: worktree has its toolchain linked (`link_ignored_toolchains`) or deliberately
#: absent (land verification), and must not get a background install from
#: `post-checkout` (`.lefthook/scripts/sync-deps.sh`).
SERVER_GIT_ENV = "LOREGARDEN_SERVER_GIT"


def scrubbed_git_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """`env` (default: the ambient environment) minus git's repo bindings and config.

    Exposed separately because tools that shell out to git themselves — `gh`, for
    one — inherit the same bindings and need the same treatment.
    """
    base = without_git_bindings(os.environ if env is None else env)
    base[SERVER_GIT_ENV] = "1"
    return base


def is_git_binding(name: str) -> bool:
    """Whether `name` rebinds git's repository or injects config into it."""
    return name in GIT_LOCATION_ENV_VARS or name.startswith(GIT_CONFIG_ENV_PREFIXES)


def without_git_bindings(env: Mapping[str, str]) -> dict[str, str]:
    """A copy of `env` minus every git repo binding and env-borne config.

    The one list for anything that hands an environment to a process that runs
    git itself: the server's own calls (`scrubbed_git_env`) and the agents it
    spawns (`agents.cli_invocation.invocation_env`).
    """
    return {k: v for k, v in env.items() if not is_git_binding(k)}


#: `git worktree` subcommands that write the repository's `worktrees/` admin area.
#: Git takes no lock there: `worktree add` creates `worktrees/<name>/` and fills it
#: in afterwards, while another add enumerating the area reads that half-made entry
#: and dies with `fatal: failed to read .git/worktrees/<name>/commondir`. Measured
#: 2026-11-30 at 1 in 240 adds, eight at a time; CI hit it as two tickets started
#: together, and the losing ticket fell back to the shared checkout.
WORKTREE_ADMIN_SUBCOMMANDS = frozenset({"add", "move", "prune", "remove", "repair"})

#: Held, in the repository's common git dir, around every command above.
WORKTREE_ADMIN_LOCK_NAME = "loregarden-worktree-admin.lock"

#: Global options that take a value and may come before the subcommand.
_GIT_OPTIONS_WITH_VALUE = frozenset({"-C", "-c"})


def _split_global_options(args: Sequence[str]) -> tuple[list[str], list[str]]:
    """`args` as (the leading `-C dir` / `-c key=value` pairs, the command)."""
    rest = list(args)
    leading: list[str] = []
    while len(rest) >= 2 and rest[0] in _GIT_OPTIONS_WITH_VALUE:
        leading += rest[:2]
        rest = rest[2:]
    return leading, rest


def writes_worktree_admin(args: Sequence[str]) -> bool:
    """True when `git *args` adds, moves, prunes, removes or repairs a worktree."""
    _leading, command = _split_global_options(args)
    return (
        len(command) >= 2 and command[0] == "worktree" and command[1] in WORKTREE_ADMIN_SUBCOMMANDS
    )


def _spawn_git(
    args: Sequence[str], cwd: str | Path | None, child_env: Mapping[str, str], **kwargs
) -> subprocess.CompletedProcess:
    binary = git_binary()
    return subprocess.run(
        ["git", *args],
        executable=binary if binary != "git" else None,
        cwd=str(cwd) if cwd is not None else None,
        env=child_env,
        **kwargs,
    )


def git_common_dir(cwd: str | Path | None, global_options: Sequence[str] = ()) -> Path | None:
    """The absolute common git dir `git *global_options` resolves at `cwd`, or None.

    None means git found no repository there; the command it was asked about
    will fail on its own and say so.
    """
    found = _spawn_git(
        [*global_options, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd,
        scrubbed_git_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    return Path(found.stdout.strip()) if found.returncode == 0 else None


class GitDirsUnresolved(RuntimeError):
    """git could not say where a checkout's git dirs are (not merely "no repository")."""


def linked_worktree_git_dirs(root: Path) -> tuple[Path, ...]:
    """The private git dir and the shared common dir of the linked worktree at `root`.

    Empty when `root` is not a linked worktree: a main checkout keeps both under
    its own `.git`, and a directory outside any repository has none. A linked
    worktree's are `<repo>/.git/worktrees/<name>` (index, HEAD) and `<repo>/.git`
    (objects, refs), both outside the worktree, which is what a sandbox scoped to
    the worktree must be told about before `git add` or `git commit` can work.

    Raises `GitDirsUnresolved` when git fails for any other reason, so a caller
    can tell "nothing to grant" from "could not find out".
    """
    try:
        found = run_git(
            ["rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitDirsUnresolved(f"git rev-parse at {root}: {exc}") from exc
    if found.returncode != 0:
        if "not a git repository" in found.stderr:
            return ()
        raise GitDirsUnresolved(
            f"git rev-parse at {root} exited {found.returncode}: {found.stderr.strip()}"
        )
    lines = found.stdout.splitlines()
    if len(lines) != 2:
        raise GitDirsUnresolved(f"git rev-parse at {root} printed {found.stdout!r}")
    git_dir, common_dir = (Path(line) for line in lines)
    return () if git_dir == common_dir else (git_dir, common_dir)


@contextmanager
def worktree_admin_lock(common_dir: Path) -> Iterator[None]:
    """Hold the repository's worktree-admin lock: one add/remove/prune at a time.

    `flock` serializes threads in this process (each open is its own file
    description) and every other loregarden process alike, and the kernel drops it
    when its holder dies, so a crashed command never strands it.
    """
    # One git can still race an add outside this lock: a person's shell, or a git
    # that only enumerates worktrees (`checkout` refusing a branch checked out
    # elsewhere) — either can read an entry half made. One was seen, so the
    # upgrade is taken rather than pending: `git_checkouts._COMMONDIR_RACE`
    # retries a `failed to read .*commondir` listing once, at the leaf every
    # `refs/heads/*` move now enumerates through.
    with (common_dir / WORKTREE_ADMIN_LOCK_NAME).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def run_git(
    args: Sequence[str],
    *,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    index_file: Path | None = None,
    gh_token: str | None = None,
    **kwargs,
) -> subprocess.CompletedProcess:
    """Run `git *args` with the repo-binding env vars removed.

    A thin passthrough otherwise: `check`, `capture_output`, `text`, and
    `timeout` mean what they mean to `subprocess.run`, so call sites keep their
    own semantics (some want bytes, some want a non-raising non-zero exit).

    *index_file* is the one binding a caller may set, and only by naming it
    here: an inherited GIT_INDEX_FILE is scrubbed because nobody chose it, while
    a scratch index is how a tree is snapshotted without touching the real one.

    A command that writes the worktree admin area runs under
    `worktree_admin_lock`, since git itself does not serialize those.

    *gh_token* acts as that GitHub account for this command. A command that
    talks to an https remote resolves its credential through a helper, so
    without this a `push` or `ls-remote` authenticates as whatever the ambient
    `gh auth git-credential` answers — whichever account is active on the
    machine, which is not a choice anybody made for this repository. The token
    goes in the child's environment and never into an argv, so it reaches
    neither `ps` nor a log; the helper that reads it is
    `workspace_github.PUSH_CREDENTIAL_CONFIG`.

    The binary is `native_git.git_binary()`: PATH's git, unless that runs under
    Rosetta on Apple silicon and a native one is installed. It goes in as
    `executable`, so argv[0] stays `git` for everything that reads the argv.
    """
    child_env = scrubbed_git_env(env)
    if index_file is not None:
        child_env["GIT_INDEX_FILE"] = str(index_file)
    if gh_token is not None:
        child_env[GH_TOKEN_ENV] = gh_token
    common_dir = None
    if writes_worktree_admin(args):
        common_dir = git_common_dir(cwd, _split_global_options(args)[0])
    with worktree_admin_lock(common_dir) if common_dir is not None else nullcontext():
        return _spawn_git(args, cwd, child_env, **kwargs)


@dataclass(frozen=True)
class DeadlineRun:
    """How a `run_git_to_deadline` ended."""

    #: None when the deadline passed and the whole process tree was killed.
    returncode: int | None
    #: stdout and stderr as one stream, in the order written; what a hook printed
    #: is in here, and it is the only record of why it refused.
    output: str


def git_in(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """`git *args` in ``cwd``, captured as text; a non-zero exit is returned, never raised.

    The shape the tree-handling services read every answer in: they branch on
    ``returncode`` and quote git's own words (`git_words`) when it refused.
    """
    return run_git(list(args), cwd=str(cwd), check=False, capture_output=True, text=True)


def git_words(result: subprocess.CompletedProcess[str], fallback: str) -> str:
    """What git said about a failure: stderr, else stdout, else ``fallback``."""
    return (result.stderr or result.stdout or fallback).strip()


#: How long a killed tree gets to close its end of the pipe.
_DRAIN_SECONDS = 10


def run_git_to_deadline(args: Sequence[str], *, cwd: str | Path, timeout: float) -> DeadlineRun:
    """Run `git *args` until ``timeout``, then kill it and everything it started.

    For a command that runs hooks, above all `push`. `run_git(timeout=...)` kills
    only git itself; its pre-push hook, and the capacity reservation the hook
    waits in line for, kept running with nobody to report to (`process_tree`).
    The scrubbed environment and binary are `run_git`'s.
    """
    binary = git_binary()
    with subprocess.Popen(  # noqa: S603 - argv is git's, built by the caller
        ["git", *args],
        executable=binary if binary != "git" else None,
        cwd=str(cwd),
        env=scrubbed_git_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    ) as process:
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(process.pid)
            try:
                output, _ = process.communicate(timeout=_DRAIN_SECONDS)
            except subprocess.TimeoutExpired as held:
                logger.warning(
                    "a process outside the killed tree still holds the output pipe of git %s",
                    " ".join(args[:1]),
                )
                output = held.output or b""
            return DeadlineRun(None, (output or b"").decode("utf-8", errors="replace"))
    return DeadlineRun(process.returncode, (output or b"").decode("utf-8", errors="replace"))


#: Which `gh` `run_gh` spawns, overriding PATH lookup — the same convention as
#: the agent CLIs' `LOREGARDEN_*_BIN`. The test suite points it at a stub.
GH_BINARY_ENV = "LOREGARDEN_GH_BIN"


def gh_binary() -> str:
    """The `gh` to spawn: `LOREGARDEN_GH_BIN` when set, otherwise `gh` from PATH."""
    return (os.environ.get(GH_BINARY_ENV) or "").strip() or "gh"


#: The `gh` account loregarden acts as, instead of whichever account is active on this
#: machine. `gh` acts as its *active* account, and on a machine signed in to
#: several that is a setting anything else can flip with `gh auth switch` — one
#: here was active as an account with read-only access to every workspace repo,
#: so PR creation, merges and issue writes failed or 404'd while `git push`,
#: which goes over SSH, kept working. Machine-local, so it belongs in `.env`
#: (gitignored, sourced by `scripts/dev-server.sh`), never a committed profile.
GH_USER_ENV = "LOREGARDEN_GH_USER"

#: `gh` reads this as "act as this token's account". A *lookup* must never carry
#: an ambient one: `gh auth token --user X` and `gh auth status` would both answer
#: for the ambient token's account and hide the keyring's, which is the silent
#: wrong-account answer `GH_USER_ENV` exists to prevent. Passing it through to a
#: real `gh` call is still how an unconfigured machine acts as its active account.
GH_TOKEN_ENV = "GH_TOKEN"

#: `gh auth token` reads the local keyring; it does not touch the network.
GH_TOKEN_LOOKUP_TIMEOUT_SECONDS = 15

#: `gh`'s documented exit code for "authentication required".
GH_AUTH_REQUIRED_EXIT = 4

#: Tokens by account. `gh` OAuth tokens do not rotate on their own, and a lookup
#: forks `gh` — once per process is enough. Failures are not cached, so fixing
#: the login takes effect on the next call.
_gh_tokens: dict[str, str] = {}


class GhAccountUnavailable(RuntimeError):
    """The configured `gh` account has no token this machine can produce."""


class GhLogin(BaseModel):
    """One account in `gh auth status --json hosts`."""

    login: str
    active: bool
    #: `gh`'s own vocabulary: "success", "error", "timeout".
    state: str

    @property
    def signed_in(self) -> bool:
        """Whether `gh` could use this account's stored token."""
        return self.state == "success"  # py-org: allow-string — gh's vocabulary, not ours


class _GhAuthStatus(BaseModel):
    hosts: dict[str, list[GhLogin]]


def _spawn_gh(
    args: Sequence[str],
    *,
    cwd: Path | None,
    env: dict[str, str],
    timeout: float | None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [gh_binary(), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _lookup_env() -> dict[str, str]:
    """The environment to ask `gh` about accounts in; see `GH_TOKEN_ENV`."""
    env = scrubbed_git_env()
    env.pop(GH_TOKEN_ENV, None)
    return env


def configured_gh_user() -> str | None:
    """The account `LOREGARDEN_GH_USER` names, or None to act as the active one."""
    return os.environ.get(GH_USER_ENV, "").strip() or None


def gh_token_for_user(user: str) -> str:
    """The token `gh` holds for `user`, from its own keyring.

    Raises `GhAccountUnavailable` naming the account and `gh`'s reason — never
    falls back to the active account, which is the account this exists to avoid.
    """
    cached = _gh_tokens.get(user)
    if cached:
        return cached
    try:
        result = _spawn_gh(
            ["auth", "token", "--user", user],
            cwd=None,
            env=_lookup_env(),
            timeout=GH_TOKEN_LOOKUP_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GhAccountUnavailable(f"could not ask gh for {user!r}'s token: {exc}") from exc
    token = result.stdout.strip()
    if result.returncode != 0 or not token:
        reason = (result.stderr or result.stdout).strip() or f"gh exited {result.returncode}"
        raise GhAccountUnavailable(f"gh has no token for {user!r}: {reason}")
    _gh_tokens[user] = token
    return token


def configured_gh_token() -> str | None:
    """The token for `LOREGARDEN_GH_USER`, or None when it is unset.

    Raises `GhAccountUnavailable` when it is set and cannot be resolved.
    """
    user = configured_gh_user()
    return gh_token_for_user(user) if user else None


def gh_logins(*, timeout: float | None = GH_TOKEN_LOOKUP_TIMEOUT_SECONDS) -> list[GhLogin]:
    """The github.com accounts `gh` is signed in to, without reading any token.

    Asked with the ambient environment, not the configured account's token: a
    `GH_TOKEN` would make `gh` report that one account and hide the rest.
    Raises `GhAccountUnavailable` when `gh` cannot answer.
    """
    try:
        result = _spawn_gh(
            ["auth", "status", "--hostname", "github.com", "--json", "hosts"],
            cwd=None,
            env=_lookup_env(),
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GhAccountUnavailable(f"could not run gh auth status: {exc}") from exc
    if not result.stdout.strip():
        reason = result.stderr.strip() or f"gh exited {result.returncode}"
        raise GhAccountUnavailable(f"gh auth status failed: {reason}")
    try:
        status = _GhAuthStatus.model_validate_json(result.stdout)
    except ValidationError as exc:
        raise GhAccountUnavailable(f"gh auth status printed an unexpected shape: {exc}") from exc
    return status.hosts.get("github.com", [])


def run_gh(
    args: Sequence[str],
    *,
    cwd: Path,
    gh_token: str | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run `gh *args` from `cwd`, with git's repo bindings scrubbed.

    The only place a `gh` argv is built. `gh` picks its target repository by
    shelling out to git, so an inherited GIT_DIR would aim it at whatever repo
    the parent was bound to — and `cwd` decides which worktree's branch it reads.

    Text output, captured; a non-zero exit is returned, not raised, so each
    caller decides what a failure means. `timeout` raises
    `subprocess.TimeoutExpired` as `subprocess.run` does, and a missing binary
    raises `FileNotFoundError`.

    `gh_token` acts as that account for this call only (`GH_TOKEN`). Without
    one, the call acts as `LOREGARDEN_GH_USER` when that is set. When it is set
    and cannot be resolved, the call is not made: it returns exit
    `GH_AUTH_REQUIRED_EXIT` with the reason on stderr, which every caller
    already surfaces as a `gh` failure. Running it as the active account instead
    would be the silent wrong-account call this setting exists to prevent.
    """
    env = scrubbed_git_env()
    if gh_token is None:
        try:
            gh_token = configured_gh_token()
        except GhAccountUnavailable as exc:
            logger.warning("gh %s not run: %s", " ".join(args[:2]), exc)
            return subprocess.CompletedProcess(
                args=[gh_binary(), *args],
                returncode=GH_AUTH_REQUIRED_EXIT,
                stdout="",
                stderr=f"{exc} (set by {GH_USER_ENV})",
            )
    if gh_token:
        env[GH_TOKEN_ENV] = gh_token
    return _spawn_gh(args, cwd=cwd, env=env, timeout=timeout)
