"""Check the environment traps instead of remembering them.

Every check here corresponds to a failure this control plane has actually had,
and to a paragraph in CLAUDE.md or an agent memory file written afterwards so the
next person would remember. That is the part worth replacing: the knowledge is
mechanical, the diagnosis is a shell command, and the remediation is one line.
Prose telling an agent to remember something is the weakest possible enforcement.

Two rules hold for every check. None of them changes the repository, fetches
from a remote, or reads the value of a credential — a diagnostic that changes
what it is diagnosing is not one. And none of them raises: an exception inside a
check becomes a FAIL for that check alone, because a doctor that dies on its
first surprise is worse than no doctor.

One check writes, and the rule above says "changes" rather than "writes" because
of it. `check_git_writable` cannot answer its question by reading: `os.access`
reports the mode bits, and the failure it exists to catch is a sandbox that
denies the write while the mode bits still allow it. So it writes a uniquely
named probe inside the git directory and removes it in the same call, leaving
the repository as it found it. `tests/test_doctor.py` asserts that absence
directly rather than excluding the git directory from scrutiny.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from loregarden.agents.mcp_context import (
    STAGE_REPORT_SECTION_TITLE,
    WORKFLOW_ENFORCEMENT_DOC_REL,
    resolve_stage_report_contract,
)
from loregarden.config import resolved_database_path, settings
from loregarden.db.migration_ledger import ledger_orphans
from loregarden.db.migrations import MIGRATIONS, VERSION_CHAIN
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ContractAudience,
    DoctorCheck,
    DoctorFinding,
    DoctorStatus,
    PortabilityState,
    Ticket,
    Workspace,
)
from loregarden.services.canary_findings import check_nightly_canary
from loregarden.services.doctor_dev_server import (
    check_dev_server_reload,
    check_native_git,
    check_native_python,
    check_server_follows_main,
)
from loregarden.services.doctor_docker import check_docker_capacity, check_docker_unaccounted
from loregarden.services.doctor_gate_commands import (
    GateCommandSource,
    configured_gate_commands,
    unresolved_gate_commands,
)
from loregarden.services.doctor_landings import check_landed_files_reach_base
from loregarden.services.doctor_live_prompts import check_live_prompts_current
from loregarden.services.doctor_memory_graphs import check_memory_graphs_readable
from loregarden.services.doctor_primary_checkout_migrations import (
    check_primary_checkout_migrations,
)
from loregarden.services.doctor_unrun_gates import check_unrun_gates
from loregarden.services.git.git_subprocess import (
    GH_USER_ENV,
    GIT_LOCATION_ENV_VARS,
    GhAccountUnavailable,
    configured_gh_user,
    gh_logins,
    run_git,
)
from loregarden.services.kept_code import check_kept_code_tickets
from loregarden.services.orchestration_profile import resolve_orchestration_profile
from loregarden.services.preflight_ledger import PreflightLedger
from loregarden.services.stages.stage_parking import park_stage
from loregarden.services.studio_drift import detect_all_drift
from loregarden.services.thresholds.audit import audit_finding, run_audit
from loregarden.services.thresholds.documents import SOURCE_DOCS, db_bodies
from loregarden.services.thresholds.registry import THRESHOLDS
from loregarden.services.thresholds.render import default_repo_root
from loregarden.services.workspace_paths import resolve_agent_context_dir
from loregarden.services.workspace_readiness import check_workspace_readiness
from loregarden.services.worktree_environment import stamped_report
from sqlmodel import Session, select

#: Checks cheap and decisive enough to run before every agent dispatch. The rest
#: are informational, and a doctor that adds a second to every stage gets turned
#: off. See `services.handoff_boundary` for the sibling pre-dispatch check.
#:
#: Both of these describe *this machine* rather than the work, and both make the
#: run fail somewhere far from the cause — which is the whole argument for
#: stopping ahead of the dispatch instead of letting it report its own error.
#:
#: REPO_HAS_COMMIT is deliberately not here, though it is a real check. A
#: workspace whose repo has no commit is caught by `ensure_ticket_branch` a few
#: lines later, which fails the run with a precise git message; parking on it
#: instead replaces that message with an approval a human has to clear, and turns
#: every not-yet-a-repo workspace into a stalled ticket.
#: STAGE_REPORT_CONTRACT and GIT_WRITABLE are here on the same test
#: REPO_HAS_COMMIT fails: nothing downstream reports them well. An empty
#: contract is reported nowhere at all — the stage just fails on a report it was
#: never told how to write. An unwritable git directory is not discovered until
#: commit time, after the whole run has been spent.
#:
#: GATE_COMMANDS_RESOLVE is deliberately absent, for REPO_HAS_COMMIT's reason:
#: `gate_runner` already turns an exec failure into `GateOutcome.UNAVAILABLE`
#: carrying the OS error and the command, and parking would replace that precise
#: message with an approval someone has to clear.
#:
#: TOOLCHAIN_INSTALLED is absent for a harder reason: it cannot tell a toolchain
#: a run needs from one it does not, and parking on the difference is worse than
#: not asking. Loregarden's own root `package.json` is the Tauri desktop host —
#: devDependencies only, never installed for an agent run, with the real
#: `node_modules` under `client/`. The check reads that as a missing toolchain
#: and would park every dispatch in this very workspace. It stays valuable on
#: demand, where a human reads the finding and knows which manifests matter.
DISPATCH_PREFLIGHT_CHECKS = (
    DoctorCheck.GIT_CORE_BARE,
    DoctorCheck.GIT_ENV_LEAK,
    DoctorCheck.STAGE_REPORT_CONTRACT,
    DoctorCheck.GIT_WRITABLE,
)


def _ok(check: DoctorCheck, finding: str) -> DoctorFinding:
    return DoctorFinding(check=check, status=DoctorStatus.PASS, finding=finding)


def check_git_core_bare(session: Session, workspace: Workspace, repo_root: Path) -> DoctorFinding:
    """`core.bare` set true in a checkout that has a working tree.

    Agent worktree creation has left this behind, and the symptom is unrelated to
    the cause: every work-tree operation afterwards fails with an exit-128
    checkout error naming a path that is perfectly fine.
    """
    proc = run_git(
        ["config", "--local", "--get", "core.bare"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0 or proc.stdout.strip() != "true":
        return _ok(DoctorCheck.GIT_CORE_BARE, "core.bare is not set on this checkout.")
    return DoctorFinding(
        check=DoctorCheck.GIT_CORE_BARE,
        status=DoctorStatus.FAIL,
        finding=f"core.bare=true in {repo_root}, which has a working tree.",
        remediation="git config --local core.bare false",
    )


#: What `ssh` needs to survive a pre-push hook. GitHub closes an idle session
#: while the hook runs; git then writes the pack into a dead socket, takes
#: SIGPIPE and exits 141 having printed only "Connection to github.com closed by
#: remote host". Measured 2026-12-14/15 (lg-carry-product-3346): eleven
#: consecutive pushes died that way behind hooks of 10-20 minutes, and
#: `ssh -T git@github.com` answered in under a second throughout — only a
#: long-held session fails. The count is deliberately generous: at 30s apart it
#: covers an hour of hook, past this machine's 1800s wall limit plus its time in
#: the capacity line.
SSH_KEEPALIVE_INTERVAL = 30
SSH_KEEPALIVE_COUNT_MAX = 120
SSH_KEEPALIVE_COMMAND = (
    f"ssh -o ServerAliveInterval={SSH_KEEPALIVE_INTERVAL} "
    f"-o ServerAliveCountMax={SSH_KEEPALIVE_COUNT_MAX}"
)


def _keepalive_interval(ssh_command: str) -> int:
    """`ServerAliveInterval` in an ssh command line, or 0 when it sets none.

    Reads the value rather than the whole string so a checkout that already
    keeps its session alive some other way — a longer interval, a different ssh
    binary, options in another order — passes instead of being told to overwrite
    a working config with ours.
    """
    tokens = ssh_command.split()
    for index, token in enumerate(tokens):
        option = ""
        if token.startswith("ServerAliveInterval="):
            option = token
        elif token == "-o" and index + 1 < len(tokens):
            option = tokens[index + 1]
        if option.startswith("ServerAliveInterval="):
            _, _, value = option.partition("=")
            # A value ssh itself would reject reads as no keepalive, and the
            # caller's FAIL quotes the whole command, so the malformed option is
            # in front of whoever has to fix it.
            return int(value) if value.isdigit() else 0
    return 0


def check_git_ssh_keepalive(
    session: Session, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    """An SSH `origin` with no keepalive, which a long pre-push hook turns into rc 141.

    Only SSH is affected: an HTTPS push does ref discovery in one request and
    sends the pack in another, so nothing idles. The symptom names neither the
    hook nor the timeout, and because the ref never moves the push looks like it
    was never attempted — eleven of them in two days.

    Checked here rather than prevented in the hook because by the time any hook
    runs the connection is already open; the only fix is configuration git reads
    before it dials.
    """
    url = run_git(
        ["remote", "get-url", "origin"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    remote = url.stdout.strip() if url.returncode == 0 else ""
    if not remote:
        return _ok(DoctorCheck.GIT_SSH_KEEPALIVE, "No origin remote to push over.")
    if not (remote.startswith("ssh://") or ("@" in remote and ":" in remote.split("@", 1)[1])):
        return _ok(
            DoctorCheck.GIT_SSH_KEEPALIVE,
            f"origin is {remote}, which does not hold a session across the hook.",
        )

    configured = run_git(
        ["config", "--get", "core.sshCommand"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    ssh_command = configured.stdout.strip() if configured.returncode == 0 else ""
    interval = _keepalive_interval(ssh_command)
    if 0 < interval <= SSH_KEEPALIVE_INTERVAL:
        return _ok(
            DoctorCheck.GIT_SSH_KEEPALIVE,
            f"core.sshCommand keeps the session alive every {interval}s.",
        )
    held = f"core.sshCommand is `{ssh_command}`" if ssh_command else "core.sshCommand is unset"
    return DoctorFinding(
        check=DoctorCheck.GIT_SSH_KEEPALIVE,
        status=DoctorStatus.FAIL,
        finding=(
            f"origin is {remote} over SSH and {held}, so no keepalive is sent while the "
            "pre-push hook runs. A hook longer than GitHub's idle timeout ends in rc 141 "
            "with the ref unmoved, after paying for the whole suite."
        ),
        remediation=f'git config --local core.sshCommand "{SSH_KEEPALIVE_COMMAND}"',
    )


def check_git_env_leak(session: Session, workspace: Workspace, repo_root: Path) -> DoctorFinding:
    """GIT_DIR / GIT_WORK_TREE in the ambient environment.

    They beat `cwd`, so a leaked pair silently points every git call at another
    repository. `run_git` scrubs them for this process's own calls; what this
    catches is the environment a *subprocess* would inherit — an agent shelling
    out to git itself, or a hook running under one.
    """
    leaked = sorted(name for name in GIT_LOCATION_ENV_VARS if os.environ.get(name))
    if not leaked:
        return _ok(DoctorCheck.GIT_ENV_LEAK, "No git location variables in the environment.")
    return DoctorFinding(
        check=DoctorCheck.GIT_ENV_LEAK,
        status=DoctorStatus.FAIL,
        finding=f"{', '.join(leaked)} set in the environment; they override cwd for git.",
        remediation=(
            f"unset {' '.join(leaked)} — or run through .lefthook/scripts/"
            "hook-noninteractive.sh, which unsets them for hooks. If this is the "
            "dev server's own environment (started from a terminal that exported "
            "them, e.g. a Claude Code shell propagating `git -c` through "
            "GIT_CONFIG_PARAMETERS), every dispatch in every workspace parks on "
            "this check, and ./scripts/reload-backend.sh does not clear it: stop "
            "the supervisor and restart `task server` from a clean shell."
        ),
    )


def check_repo_has_commit(session: Session, workspace: Workspace, repo_root: Path) -> DoctorFinding:
    """A repository with no commit. Several helpers here assume HEAD resolves."""
    proc = run_git(
        ["rev-parse", "--verify", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
        return _ok(DoctorCheck.REPO_HAS_COMMIT, "HEAD resolves.")
    return DoctorFinding(
        check=DoctorCheck.REPO_HAS_COMMIT,
        status=DoctorStatus.FAIL,
        finding=f"{repo_root} has no commit, or is not a git repository.",
        remediation="git init && git commit --allow-empty -m 'initial'",
    )


def check_db_resolution(session: Session, workspace: Workspace, repo_root: Path) -> DoctorFinding:
    """The database this process resolved, and whether anything is in it.

    A worktree resolves `data/loregarden.db` relative to itself, finds an empty
    file or none, and answers every ticket query with a silent zero — which reads
    as "no such ticket" rather than "wrong database".
    """
    path = resolved_database_path()
    if not path.is_file():
        return DoctorFinding(
            check=DoctorCheck.DB_RESOLUTION,
            status=DoctorStatus.FAIL,
            finding=f"No database at {path}.",
            remediation=(
                f"Point LOREGARDEN_REPO_ROOT at the main checkout (currently {settings.repo_root})."
            ),
        )
    if not session.exec(select(Ticket).limit(1)).first():
        return DoctorFinding(
            check=DoctorCheck.DB_RESOLUTION,
            status=DoctorStatus.WARN,
            finding=f"The database at {path} holds no tickets.",
            remediation=(
                "Expected? If not, this is probably a worktree resolving its own empty "
                f"copy — set LOREGARDEN_REPO_ROOT to the main checkout "
                f"(currently {settings.repo_root})."
            ),
        )
    return _ok(DoctorCheck.DB_RESOLUTION, f"Database at {path} has tickets.")


def check_backend_reload_sentinel(
    session: Session, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    """Backend sources newer than the reload sentinel.

    WARN rather than FAIL: it only bites when a dev server is up, and it is not
    this code's business whether one is. When it does bite it costs a debugging
    session, because the fix under test is stale code behaving exactly as the bug
    it was meant to remove.
    """
    server_root = repo_root / "server"
    sentinel = server_root / ".self-improve-restart"
    if not server_root.is_dir():
        return _ok(DoctorCheck.BACKEND_RELOAD_SENTINEL, "No server tree; not applicable.")
    if not sentinel.exists():
        return DoctorFinding(
            check=DoctorCheck.BACKEND_RELOAD_SENTINEL,
            status=DoctorStatus.WARN,
            finding="No reload sentinel; a running dev server would not pick up .py edits.",
            remediation=f"touch {sentinel}",
        )

    sentinel_mtime = sentinel.stat().st_mtime
    newer = next(
        (
            source
            for source in server_root.rglob("*.py")
            if ".venv" not in source.parts and source.stat().st_mtime > sentinel_mtime
        ),
        None,
    )
    if newer is None:
        return _ok(
            DoctorCheck.BACKEND_RELOAD_SENTINEL, "Sentinel is newer than every backend source."
        )
    return DoctorFinding(
        check=DoctorCheck.BACKEND_RELOAD_SENTINEL,
        status=DoctorStatus.WARN,
        finding=f"{newer.relative_to(repo_root)} is newer than the reload sentinel.",
        remediation=f"touch {sentinel}",
    )


def check_cli_credentials(session: Session, workspace: Workspace, repo_root: Path) -> DoctorFinding:
    """Whether a credential *source* exists for the agent CLIs.

    Presence only — no value is read, logged, or returned. A missing one makes
    the CLI exit reporting "not logged in", which reads as a bug in the code that
    spawned it rather than as an expired session.
    """
    sources = {
        "claude": bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "").strip())
        or (settings.repo_root / "data" / ".claude-oauth-token").is_file(),
        "cursor": bool(os.environ.get("CURSOR_API_KEY", "").strip()),
    }
    present = sorted(name for name, found in sources.items() if found)
    if present:
        return _ok(
            DoctorCheck.CLI_CREDENTIALS, f"Credential source present for: {', '.join(present)}."
        )
    return DoctorFinding(
        check=DoctorCheck.CLI_CREDENTIALS,
        status=DoctorStatus.WARN,
        finding="No credential source found for any agent CLI.",
        remediation=(
            "claude setup-token, saved to data/.claude-oauth-token — or export "
            "CLAUDE_CODE_OAUTH_TOKEN before launching the backend."
        ),
    )


def portability_state(repo_root: Path) -> PortabilityState:
    """Where the branch stands against its upstream, from refs already on disk.

    Deliberately without a fetch: a diagnostic that touches the network answers a
    different question each time it runs, and a slow one gets switched off.
    """
    upstream = run_git(
        ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if upstream.returncode != 0:
        return PortabilityState.LOCAL_ONLY

    counts = run_git(
        ["rev-list", "--left-right", "--count", "HEAD...@{upstream}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if counts.returncode != 0:
        return PortabilityState.LOCAL_ONLY

    ahead_raw, _, behind_raw = counts.stdout.strip().partition("\t")
    ahead, behind = int(ahead_raw or 0), int(behind_raw or 0)
    if ahead and behind:
        return PortabilityState.REMOTE_DIVERGED
    if ahead:
        return PortabilityState.PUSH_REQUIRED
    return PortabilityState.REMOTE_READY


def check_git_portability(session: Session, workspace: Workspace, repo_root: Path) -> DoctorFinding:
    """Report, not verdict. PUSH_REQUIRED is the normal state mid-ticket, and
    only REMOTE_DIVERGED needs a decision from anyone."""
    state = portability_state(repo_root)
    if state is PortabilityState.REMOTE_DIVERGED:
        return DoctorFinding(
            check=DoctorCheck.GIT_PORTABILITY,
            status=DoctorStatus.WARN,
            finding="The branch is both ahead of and behind its upstream.",
            remediation="Rebase or merge before pushing; a push will be rejected as is.",
        )
    return _ok(DoctorCheck.GIT_PORTABILITY, f"Branch is {state.value}.")


def check_stage_report_contract(
    session: Session, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    """The stage-report contract reaches the agent's prompt with content in it.

    Agents always get loregarden's own copy (`resolve_stage_report_contract`),
    because that is what the code parsing their report reads. A workspace copy
    that has the section is a WARN: nobody is given it, and someone editing it
    would expect an effect it cannot have. The FAIL case is loregarden's own
    module losing the section, which would hand every agent in every workspace
    an empty report format.

    This is the check with the clearest claim on running before dispatch:
    nothing downstream reports an empty contract at all. The failure surfaces as
    unparseable output several minutes and one agent turn later, naming the
    report rather than the missing instructions.
    """
    # Either audience proves the section is there and readable; OTHER is the one
    # most stages are dispatched with.
    agent_context_dir = resolve_agent_context_dir(workspace)
    contract = resolve_stage_report_contract(agent_context_dir, audience=ContractAudience.OTHER)
    if not contract.text.strip():
        return DoctorFinding(
            check=DoctorCheck.STAGE_REPORT_CONTRACT,
            status=DoctorStatus.FAIL,
            finding="The stage-report contract is empty, so agents are given no report format.",
            remediation=(
                f"Restore the '{STAGE_REPORT_SECTION_TITLE}' section of "
                f"{settings.agent_context_dir / WORKFLOW_ENFORCEMENT_DOC_REL}: every workspace's "
                "agents are given that copy."
            ),
        )
    if contract.ignored_copy is not None:
        # WARN, not FAIL: agents get a working contract, so parking every
        # dispatch over a copy nobody reads would stop work for nothing.
        return DoctorFinding(
            check=DoctorCheck.STAGE_REPORT_CONTRACT,
            status=DoctorStatus.WARN,
            finding=(
                f"{contract.ignored_copy} has its own '{STAGE_REPORT_SECTION_TITLE}' section, "
                f"which no agent is given: they get loregarden's, from {contract.source}."
            ),
            remediation=(
                f"Delete the '{STAGE_REPORT_SECTION_TITLE}' section from {contract.ignored_copy}, "
                "so nobody edits it expecting an effect."
            ),
        )
    return _ok(
        DoctorCheck.STAGE_REPORT_CONTRACT,
        f"Stage-report contract is {len(contract.text)} characters, from {contract.source}.",
    )


#: What a declared toolchain requires before an agent can use it, as
#: (manifest, installed directory). Derived from the tree rather than assumed:
#: hardcoding `node_modules` and `.venv` would be loregarden's own shape imposed
#: on every workspace, and a repo with no `package.json` is not missing one.
_TOOLCHAIN_REQUIREMENTS: tuple[tuple[str, str], ...] = (
    ("package.json", "node_modules"),
    ("pyproject.toml", ".venv"),
)


def check_toolchain_installed(
    session: Session, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    """A toolchain the execution tree declares but has not installed.

    Checked against `repo_root`, which is the tree the agent will actually run
    in — a per-ticket worktree, not the shared checkout. That distinction is the
    whole point: a worktree is created empty of ignored directories, so
    `node_modules` and `.venv` are exactly what it lacks while the checkout
    beside it has both.

    ON DEMAND ONLY, not a dispatch check. A manifest does not tell you whether
    the run needs what it declares. Loregarden's own root `package.json` is the
    Tauri desktop host with devDependencies it never installs, while the real
    `node_modules` sits under `client/` — so this reports a missing toolchain for
    a tree that is working perfectly, and parking on it would stop every dispatch
    in this workspace. A human reading the finding knows which manifests matter;
    the preflight does not.

    A tree loregarden provisioned (`worktree_environment`) answers first from its
    own record, which names the command that failed and what it printed.
    """
    provisioned = stamped_report(repo_root)
    if provisioned is not None and not provisioned.ok:
        return DoctorFinding(
            check=DoctorCheck.TOOLCHAIN_INSTALLED,
            status=DoctorStatus.FAIL,
            finding=f"{repo_root}: {provisioned.describe_failure()}",
            remediation=(
                "Fix the cause and start the next stage, which installs again, or store "
                "the commands this repository needs with loregarden_set_worktree_setup."
            ),
        )
    missing = [
        installed
        for manifest, installed in _TOOLCHAIN_REQUIREMENTS
        if (repo_root / manifest).is_file() and not (repo_root / installed).is_dir()
    ]
    if not missing:
        return _ok(DoctorCheck.TOOLCHAIN_INSTALLED, "Declared toolchains are installed.")
    return DoctorFinding(
        check=DoctorCheck.TOOLCHAIN_INSTALLED,
        status=DoctorStatus.FAIL,
        finding=f"{repo_root} declares a toolchain it has not installed: {', '.join(missing)}.",
        remediation=(
            "Install them in this tree, not the shared checkout — a worktree does not "
            "inherit ignored directories (npm ci / uv sync, as the manifest requires)."
        ),
    )


def check_git_writable(session: Session, workspace: Workspace, repo_root: Path) -> DoctorFinding:
    """The git directory the run must write to accepts a write.

    Asked by writing rather than by reading a permission bit: the case this
    exists for is a sandbox that denies the write while the mode bits still say
    it is allowed, which is how agents produced work they could never stage.
    """
    proc = run_git(
        ["rev-parse", "--git-dir"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return _ok(DoctorCheck.GIT_WRITABLE, "No git directory to write to.")
    git_dir = Path(proc.stdout.strip())
    if not git_dir.is_absolute():
        git_dir = repo_root / git_dir

    # Unique per call. Parallel stages fan out against one ticket's worktree, so
    # a fixed name lets one run's unlink race another's write — and the
    # FileNotFoundError that follows is an OSError, which this would report as an
    # unwritable git directory and park a run whose tree was perfectly fine.
    probe = git_dir / f".loregarden-write-probe-{os.getpid()}-{uuid4().hex}"
    try:
        probe.write_text("probe", encoding="utf-8")
        probe.unlink()
    except OSError as error:
        return DoctorFinding(
            check=DoctorCheck.GIT_WRITABLE,
            status=DoctorStatus.FAIL,
            finding=f"The git directory {git_dir} is not writable: {error}.",
            remediation=(
                "Grant the agent write access to it. Work produced without it cannot be "
                "staged or committed, and the failure surfaces at commit time instead."
            ),
        )
    return _ok(DoctorCheck.GIT_WRITABLE, f"{git_dir} is writable.")


def check_gate_commands_resolve(
    session: Session, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    """Every command the orchestration profile configures can start.

    Four profile fields are read: `gates.commands`, `gates.transition_script`,
    `git.land_verify_commands` and `gates.criterion_test_commands`. The land
    verifier does not run until a ticket is otherwise finished, so a missing
    script there was found only after the whole pipeline had completed; this
    moves that discovery to a doctor call.

    A path with a separator in it is resolved against `repo_root` — the tree the
    agent runs in, not the shared checkout, which is how three hooks reported a
    missing file that was never missing. A bare name is resolved on PATH, because
    that is what a shell does with one; note this is the doctor process's PATH,
    which is not always the PATH the agent's shell will have.

    An interpreter (`sh`, `bash`, `python3`, `node`) or `uv run` is resolved past
    to the script it is given, since `sh missing.sh` starts fine and then exits
    127. Arguments after the script, and the arguments of any other command, are
    the command's own business and are not read. The full rules and the known
    gaps (interpreter flags with a separate value, `env`/`cd &&` forms) are in
    `services.doctor_gate_commands`.

    DELIBERATELY NOT IN `DISPATCH_PREFLIGHT_CHECKS`, for the reason that constant
    gives for excluding REPO_HAS_COMMIT: `gate_runner` already catches OSError at
    exec time and reports `GateOutcome.UNAVAILABLE` with the OS error and the
    command, which is a better message than an approval a human has to clear.
    This earns its place as an on-demand check — knowing before a run starts that
    a gate cannot start — not as a park.

    WHAT IT DOES NOT CATCH, stated because the ticket's motivating case is one of
    them: a gate script that starts fine and then mis-resolves paths internally.
    Blobert's `asset_python.sh` fell back to a `cd` that re-resolved relative
    script paths, so three hooks reported a missing file that was never missing —
    the executable resolved, and this check would have passed it. Catching that
    needs the gate to run, which a read-only preflight must not do.
    """
    configured = configured_gate_commands(resolve_orchestration_profile(workspace))
    if not configured:
        return _ok(DoctorCheck.GATE_COMMANDS_RESOLVE, "No gate commands configured.")

    unresolved = unresolved_gate_commands(configured, repo_root)
    if not unresolved:
        return _ok(
            DoctorCheck.GATE_COMMANDS_RESOLVE,
            f"All {len(configured)} gate command(s) resolve from {repo_root}.",
        )
    fields = ", ".join(source.value for source in GateCommandSource)
    return DoctorFinding(
        check=DoctorCheck.GATE_COMMANDS_RESOLVE,
        status=DoctorStatus.FAIL,
        finding=(
            f"Gate command(s) do not resolve from {repo_root}: "
            f"{'; '.join(command.describe() for command in unresolved)}."
        ),
        remediation=(
            f"Point the named profile field ({fields}) at a path that exists in the tree "
            "the agent runs in, or install the executable. A command that cannot start "
            "reports a missing file that is usually present somewhere else."
        ),
    )


def check_studio_draft_drift(
    session: Session, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    """Studio drafts that have fallen out of step with their published template.

    The drift that motivated this was invisible without a check: the
    `loregarden-tdd-v3` draft sat at 9 stages against a live 12-stage template,
    and would have dropped `verify` and the terminal stage on the next publish.
    Nobody had opened Studio in between, so nothing had a reason to look.

    Reported, never repaired. Which copy is right depends on whether the draft is
    an unfinished edit or a stale one, and only a person knows that.
    """
    drifted = [item for item in detect_all_drift(session) if item.drifted]
    if not drifted:
        return _ok(DoctorCheck.STUDIO_DRAFT_DRIFT, "Every Studio draft matches its template.")
    detail = "; ".join(
        f"{item.slug}: "
        + ", ".join(
            part
            for part in (
                f"+{len(item.stages_added)} stage(s)" if item.stages_added else "",
                f"-{len(item.stages_removed)} stage(s)" if item.stages_removed else "",
                f"{len(item.stages_changed)} stage(s) changed" if item.stages_changed else "",
                (f"{item.draft_transition_count} vs {item.template_transition_count} transitions")
                if item.draft_transition_count != item.template_transition_count
                else "",
                "workflow gate commands changed"
                if item.draft_gate_commands != item.template_gate_commands
                else "",
            )
            if part
        )
        for item in drifted
    )
    return DoctorFinding(
        check=DoctorCheck.STUDIO_DRAFT_DRIFT,
        status=DoctorStatus.FAIL,
        finding=f"{len(drifted)} Studio draft(s) differ from their published template — {detail}",
        remedy=(
            "Open Studio and reconcile the draft with its template before publishing. "
            "Publishing now would overwrite the live workflow with the draft."
        ),
    )


def check_migration_ledger(
    session: Session, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    """Migrations this database applied under ids the build no longer registers.

    `assert_migration_ids_are_sound` guards the REGISTERED list and never reads
    what was APPLIED, so the renumber its own docstring warns about is invisible
    to it. Branches claim a number when written and main moves before they merge,
    so renumbering on rebase is routine — five collisions on 2026-09-10.

    WARN rather than FAIL: every orphan currently in this database is benign,
    because the migrations involved happen to be idempotent. It is a standing
    risk rather than a broken state, and failing the doctor on it would train
    people to ignore the doctor.
    """
    orphans = ledger_orphans(session, [migration_id for migration_id, _ in MIGRATIONS])
    if not orphans:
        return _ok(DoctorCheck.MIGRATION_LEDGER, "Every applied migration is registered.")

    renumbered = [item for item in orphans if item.was_renumbered]
    deleted = [item for item in orphans if not item.was_renumbered]

    parts = []
    if renumbered:
        parts.append(
            "ran twice under two ids: "
            + ", ".join(f"{item.applied_id} -> {item.renumbered_to}" for item in renumbered)
        )
    if deleted:
        parts.append(
            "applied but no longer in the build: " + ", ".join(item.applied_id for item in deleted)
        )
    return DoctorFinding(
        check=DoctorCheck.MIGRATION_LEDGER,
        status=DoctorStatus.WARN,
        finding="; ".join(parts) + ".",
        remediation=(
            "Safe while those migrations are idempotent, which the suite now asserts. "
            "A renumbered one has already run twice here; a deleted one left changes "
            "nothing will undo. Check both before relying on this schema."
        ),
    )


def check_migration_chain(session: Session, workspace: Workspace, repo_root: Path) -> DoctorFinding:
    """Which versioned migrations follow the same id, for the record.

    A fork is legitimate: two branches written at once both follow the tip they
    saw. What it could risk, siblings that interact applied in a different
    order on a fresh database than on this one, is what
    `test_migration_forks_commute` rules out before a fork can merge. So this
    reports forks and passes; a dangling `after` or a cycle never gets this far,
    because the registry refuses it at import.
    """
    if not VERSION_CHAIN.forks:
        return _ok(DoctorCheck.MIGRATION_CHAIN, "Versioned migrations form one chain.")
    forks = "; ".join(
        f"{', '.join(fork.children)} follow {fork.parent}" for fork in VERSION_CHAIN.forks
    )
    return _ok(
        DoctorCheck.MIGRATION_CHAIN,
        f"Versioned migrations fork, and the suite proves each fork commutes: {forks}.",
    )


def check_gh_account(session: Session, workspace: Workspace, repo_root: Path) -> DoctorFinding:
    """Which `gh` account loregarden acts as, and whether that is a decision.

    Reads `gh auth status` — account names only, never a token — and asks
    nothing of GitHub, so it cannot say whether an account can write a given
    repository. It reports the case that produced that failure: several
    accounts signed in, and the one in use chosen by `gh auth switch` rather
    than by loregarden.
    """
    configured = configured_gh_user()
    try:
        logins = gh_logins()
    except GhAccountUnavailable as exc:
        return DoctorFinding(
            check=DoctorCheck.GH_ACCOUNT,
            status=DoctorStatus.FAIL if configured else DoctorStatus.WARN,
            finding=f"Could not list gh accounts: {exc}.",
            remediation="Install gh and run `gh auth login`; PR, merge and issue calls need it.",
        )
    signed_in = [login for login in logins if login.signed_in]
    names = [login.login for login in signed_in]
    if configured:
        if configured in names:
            return _ok(DoctorCheck.GH_ACCOUNT, f"gh calls act as {configured} ({GH_USER_ENV}).")
        return DoctorFinding(
            check=DoctorCheck.GH_ACCOUNT,
            status=DoctorStatus.FAIL,
            finding=(
                f"{GH_USER_ENV}={configured}, but gh is signed in to "
                f"{', '.join(names) or 'no account'}. Every gh call loregarden makes will fail."
            ),
            remediation=f"`gh auth login` as {configured}, or correct {GH_USER_ENV} in .env.",
        )
    active = next((login.login for login in signed_in if login.active), None)
    if len(names) <= 1:
        return _ok(DoctorCheck.GH_ACCOUNT, f"gh calls act as {active or 'no account'}.")
    return DoctorFinding(
        check=DoctorCheck.GH_ACCOUNT,
        status=DoctorStatus.WARN,
        finding=(
            f"gh is signed in to {', '.join(names)}, and loregarden acts as whichever is "
            f"active (now {active}). A `gh auth switch` anywhere changes who opens and merges PRs."
        ),
        remediation=(
            f"Set {GH_USER_ENV}=<the account that can write the workspace repos> in .env "
            "and restart the backend."
        ),
    )


def check_agent_detach_transport(
    session: Session, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    """Whether a detached agent run will get a session an operator can attach to.

    WARN rather than FAIL: a run without tmux still survives a restart and still
    streams — that is the `sh -c` wrapper's three output files, not tmux's. What
    is lost is `tmux attach`, so the honest report is "this works, and this one
    affordance is missing", said before a run instead of inferred afterwards
    from an `agent_transport` column reading `file`.
    """
    if shutil.which("tmux"):
        return _ok(
            DoctorCheck.AGENT_DETACH_TRANSPORT,
            "tmux is installed; a detached run gets a session an operator can attach to.",
        )
    return DoctorFinding(
        check=DoctorCheck.AGENT_DETACH_TRANSPORT,
        status=DoctorStatus.WARN,
        finding=(
            "tmux is not installed, so detached agent runs use the file transport. They "
            "still survive a restart and still stream, but there is no session to "
            "`tmux attach` to while one is working."
        ),
        remediation=(
            "Install tmux (`brew install tmux`), or set "
            "LOREGARDEN_AGENT_DETACH_TRANSPORT=file in .env to pin the choice explicitly."
        ),
    )


def check_threshold_audit(session: Session, workspace: Workspace, repo_root: Path) -> DoctorFinding:
    """Numbers an agent-facing document quotes that the code does not enforce.

    DELIBERATELY NOT IN `DISPATCH_PREFLIGHT_CHECKS`, as `check_gate_commands_resolve`
    is not, and for a sharper reason than that one: a preflight FAIL parks the
    stage into the approval inbox (`park_for_environment` ->
    `ApprovalCardStagePark`), so one prose number out of step with its constant
    would halt every stage in every workspace behind a hand-cleared approval.
    This check's whole subject is prose drift, which is worth reporting and
    never worth stopping the control plane for. It earns its place on demand.

    The corpus is loregarden's own `SOURCE_DOCS` plus the database bodies an
    agent reads, so it is read from THIS checkout rather than from the workspace
    under test: the registry's locators are paths in this tree. `repo_root` is
    therefore IGNORED, and taken from `render.default_repo_root()` instead; the
    argument stays in the signature because every entry in `CHECKS` has it.
    Passing it through would scan another workspace's AGENTS.md against this
    registry and name this checkout's corpus as unreadable there.

    WHAT IT DOES NOT CATCH: a number in a document the table does not declare,
    and a numeral inside a fenced block. Both are counted and published as
    stated holes rather than left as a silence, because an exemption with no
    number beside it reads as coverage.
    """
    del workspace, repo_root
    try:
        audit = run_audit(
            default_repo_root(),
            docs=SOURCE_DOCS,
            thresholds=THRESHOLDS,
            db_bodies=db_bodies(session),
        )
    except OSError as exc:
        # A scan that died must never read as a clean audit: every count would
        # be zero, which is exactly what a spotless tree looks like. `run_checks`
        # would catch this too, but this check is also called directly.
        return DoctorFinding(
            check=DoctorCheck.THRESHOLD_AUDIT,
            status=DoctorStatus.FAIL,
            finding=f"The threshold scan could not run, so nothing was checked: {exc}",
            remediation=(
                "Fix the error above and re-run `loregarden_doctor`; until then no number in "
                "any agent-facing document has been compared with the code."
            ),
        )
    return audit_finding(audit)


CHECKS: dict[DoctorCheck, Callable[[Session, Workspace, Path], DoctorFinding]] = {
    DoctorCheck.GIT_CORE_BARE: check_git_core_bare,
    DoctorCheck.GIT_ENV_LEAK: check_git_env_leak,
    DoctorCheck.GIT_SSH_KEEPALIVE: check_git_ssh_keepalive,
    DoctorCheck.REPO_HAS_COMMIT: check_repo_has_commit,
    DoctorCheck.DB_RESOLUTION: check_db_resolution,
    DoctorCheck.BACKEND_RELOAD_SENTINEL: check_backend_reload_sentinel,
    DoctorCheck.DEV_SERVER_RELOAD: check_dev_server_reload,
    DoctorCheck.SERVER_FOLLOWS_MAIN: check_server_follows_main,
    DoctorCheck.NATIVE_PYTHON: check_native_python,
    DoctorCheck.NATIVE_GIT: check_native_git,
    DoctorCheck.CLI_CREDENTIALS: check_cli_credentials,
    DoctorCheck.GIT_PORTABILITY: check_git_portability,
    DoctorCheck.STAGE_REPORT_CONTRACT: check_stage_report_contract,
    DoctorCheck.TOOLCHAIN_INSTALLED: check_toolchain_installed,
    DoctorCheck.GIT_WRITABLE: check_git_writable,
    DoctorCheck.GATE_COMMANDS_RESOLVE: check_gate_commands_resolve,
    DoctorCheck.STUDIO_DRAFT_DRIFT: check_studio_draft_drift,
    DoctorCheck.DOCKER_CAPACITY: check_docker_capacity,
    DoctorCheck.DOCKER_UNACCOUNTED: check_docker_unaccounted,
    DoctorCheck.MIGRATION_LEDGER: check_migration_ledger,
    DoctorCheck.MIGRATION_CHAIN: check_migration_chain,
    DoctorCheck.GH_ACCOUNT: check_gh_account,
    DoctorCheck.AGENT_DETACH_TRANSPORT: check_agent_detach_transport,
    DoctorCheck.LANDED_FILES_REACH_BASE: check_landed_files_reach_base,
    DoctorCheck.KEPT_CODE_TICKETS: check_kept_code_tickets,
    DoctorCheck.THRESHOLD_AUDIT: check_threshold_audit,
    DoctorCheck.MEMORY_GRAPHS_READABLE: check_memory_graphs_readable,
    DoctorCheck.PRIMARY_CHECKOUT_MIGRATIONS: check_primary_checkout_migrations,
    DoctorCheck.WORKSPACE_READINESS: check_workspace_readiness,
    DoctorCheck.UNRUN_GATES: check_unrun_gates,
    DoctorCheck.LIVE_PROMPTS_CURRENT: check_live_prompts_current,
    DoctorCheck.NIGHTLY_CANARY: check_nightly_canary,
}


def preflight_run(
    session: Session,
    run: AgentRun,
    workspace: Workspace,
    repo_root: Path,
    *,
    ledger: PreflightLedger,
) -> list[DoctorFinding]:
    """Run the fast subset before a stage, and record which checks failed.

    Recorded on the run rather than raised: knowing that a stage started in a
    broken environment is worth having afterwards even when nobody stopped it at
    the time. The caller decides what a failure means; this only observes.

    A repository-shape check this orchestration run already passed for
    `repo_root` is taken from `ledger` instead of asked again; see
    `services.preflight_ledger`.
    """
    reused = ledger.passed(run.orchestration_run_id, repo_root)
    fresh = run_checks(
        session,
        workspace,
        repo_root,
        checks=tuple(check for check in DISPATCH_PREFLIGHT_CHECKS if check not in reused),
    )
    ledger.record(run.orchestration_run_id, repo_root, fresh)
    by_check = {**reused, **{finding.check: finding for finding in fresh}}
    findings = [by_check[check] for check in DISPATCH_PREFLIGHT_CHECKS]
    failures = [f.check.value for f in findings if f.status is DoctorStatus.FAIL]
    run.start_preflight_failures_json = json.dumps(failures)
    session.add(run)
    session.commit()
    return findings


def park_for_environment(
    session: Session, *, run: AgentRun, ticket: Ticket, summary: str
) -> Approval:
    """Send a failed preflight to the approval inbox instead of blocking.

    A broken checkout is a fact about this machine, not about the ticket — see
    `services.stages.stage_parking`.
    """
    return park_stage(
        session,
        run=run,
        ticket=ticket,
        title=f"Environment preflight failed on {ticket.external_id}",
        impact=summary,
    )


def preflight_summary(findings: list[DoctorFinding]) -> str:
    """The failing checks and their remediations, for an approval's impact text.

    Written for whoever opens the inbox: the remediation is the whole point, and
    it is the part that otherwise lives only in someone's memory.
    """
    failures = [f for f in findings if f.status is DoctorStatus.FAIL]
    lines = ["Environment preflight failed before this stage could run."]
    for finding in failures:
        lines.append(f"  {finding.check.value}: {finding.finding}")
        lines.append(f"    fix: {finding.remediation}")
    lines.append(
        "Approving re-runs this stage once with the checks above waived. It does not "
        "fix them, and the stage may still fail on the same cause. Rejecting leaves "
        "the stage blocked here until the environment is fixed."
    )
    return "\n".join(lines)


def run_checks(
    session: Session,
    workspace: Workspace,
    repo_root: Path,
    *,
    checks: tuple[DoctorCheck, ...] | None = None,
) -> list[DoctorFinding]:
    """Run `checks` (all of them by default) against `repo_root`.

    A check that raises becomes a FAIL naming the exception, and the rest still
    run. Reporting six results and one broken check beats reporting a traceback.

    What it is reported *as* depends on whether the repository is there. Every
    check but the first reads the workspace's tree, so on a workspace whose
    repository does not exist yet they raise — and the old wording blamed each
    of them. Measured on `tinkercg` before its repository existed, five of six
    failures were a check raising `FileNotFoundError` and carrying "a bug in
    the check itself, not in the workspace" (finding F-B on
    lg-carry-product-817), which is false and is what an operator read five
    times. A check that raises while `repo_root` is absent names the missing
    repository; a check that raises with the repository there is still a bug in
    the check.
    """
    selected = checks if checks is not None else tuple(CHECKS)
    findings: list[DoctorFinding] = []
    for check in selected:
        try:
            findings.append(CHECKS[check](session, workspace, repo_root))
        except Exception as exc:  # noqa: BLE001 - a broken check must not hide the others
            findings.append(_raised(check, exc, workspace, repo_root))
    return findings


def _raised(
    check: DoctorCheck, exc: Exception, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    """A raising check as a finding, blaming the missing repository where that is the cause."""
    if not repo_root.is_dir():
        return DoctorFinding(
            check=check,
            status=DoctorStatus.FAIL,
            finding=f"{check.value} could not run: workspace {workspace.slug}'s repository "
            f"does not exist at {repo_root} ({type(exc).__name__}: {exc}).",
            remediation="Create the repository at that path with "
            "loregarden_bootstrap_workspace, or point the workspace at an existing checkout.",
        )
    return DoctorFinding(
        check=check,
        status=DoctorStatus.FAIL,
        finding=f"Check raised {type(exc).__name__}: {exc}",
        remediation="This is a bug in the check itself, not in the workspace.",
    )
