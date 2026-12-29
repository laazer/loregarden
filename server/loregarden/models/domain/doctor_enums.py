"""The doctor's vocabulary: which environment trap, and how bad.

Next door to `enums` rather than in it only because that module hit its
1500-line size cap; `enums` re-exports both names, so
`models.domain.enums` stays the one address for a domain vocabulary. The
checks themselves live in `services.doctor` and its satellite modules.
"""

from enum import Enum


class DoctorStatus(str, Enum):
    """A doctor check's outcome. WARN exists because several of these matter only
    in a running dev loop, and failing a dispatch over one would be worse than
    the condition it reports."""

    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"


class DoctorCheck(str, Enum):
    """The environment traps this control plane hits repeatedly.

    Each one has cost a real run and each is currently prevented by an agent
    remembering it, which is the thing worth replacing. See `services.doctor`.
    """

    #: `core.bare` true in a working checkout — every work-tree git operation
    #: then fails with a misleading exit-128 checkout error.
    GIT_CORE_BARE = "git_core_bare"
    #: GIT_DIR / GIT_WORK_TREE in the ambient environment, where they beat `cwd`
    #: and point work at the wrong repository.
    GIT_ENV_LEAK = "git_env_leak"
    #: An SSH remote with no keepalive, so a push whose pre-push hook outruns
    #: GitHub's idle timeout dies with rc 141 after paying the whole suite.
    GIT_SSH_KEEPALIVE = "git_ssh_keepalive"
    #: The database resolved relative to a worktree, which answers every ticket
    #: query with a silent zero instead of an error.
    DB_RESOLUTION = "db_resolution"
    #: A migration applied under an id the build no longer registers. Branches
    #: claim the next free number when they are WRITTEN and main moves before
    #: they MERGE, so renumbering on rebase is routine here — five collisions in
    #: one day, 2026-09-10. The renumbered migration then runs a SECOND time
    #: under its new id, which is survivable only while every migration happens
    #: to be idempotent, and nothing enforces that (lg-workflow-integrity-712).
    MIGRATION_LEDGER = "migration_ledger"
    #: Two `db/versions/` migrations that follow the same id. Two branches
    #: merged against one tip with no textual conflict, so the build orders them
    #: by id — which need not be the order the live database applied them in.
    MIGRATION_CHAIN = "migration_chain"

    #: Backend `.py` edits newer than the reload sentinel, so a running dev
    #: server is still serving the code the fix replaced.
    BACKEND_RELOAD_SENTINEL = "backend_reload_sentinel"
    #: No usable credential for the configured agent CLI, which reports "not
    #: logged in" in a way that reads as a code bug.
    CLI_CREDENTIALS = "cli_credentials"
    #: Where the branch stands against its remote.
    GIT_PORTABILITY = "git_portability"
    #: A repository with no commit at all, which several git helpers assume away.
    REPO_HAS_COMMIT = "repo_has_commit"
    #: The stage-report contract reaches the agent's prompt empty, so every
    #: stage in the workspace fails on a report it was never told how to write.
    STAGE_REPORT_CONTRACT = "stage_report_contract"
    #: A toolchain the execution tree declares it needs but has not installed —
    #: a `package.json` with no `node_modules`, and the like.
    TOOLCHAIN_INSTALLED = "toolchain_installed"
    #: The git directory the run must write to is not writable, so the agent
    #: produces work it can never stage.
    GIT_WRITABLE = "git_writable"
    #: A configured transition-gate command that does not resolve from the
    #: directory the agent will run it in.
    GATE_COMMANDS_RESOLVE = "gate_commands_resolve"
    #: A Studio draft that no longer matches the template it publishes to, so
    #: pressing publish would roll the live workflow back. Nobody opens Studio
    #: between a template-editing migration and the next publish, so this is the
    #: only thing that reports it.
    STUDIO_DRAFT_DRIFT = "studio_draft_drift"
    #: The docker capacity ledger cannot see the machine it is booking, or holds
    #: leases it is unable to reap because the probe itself failed. Both make the
    #: ceiling a claim rather than a measurement.
    DOCKER_CAPACITY = "docker_capacity"
    #: Containers running that no lease and no configured baseline explains. The
    #: ledger is advisory, so nothing else can tell a ledger everybody uses from
    #: one everybody ignores — both report capacity free and reap nothing.
    DOCKER_UNACCOUNTED = "docker_unaccounted"
    #: tmux absent, so detached agent runs fall back to the file transport.
    #: Survival is unaffected — that is the wrapper's job — but there is then no
    #: session for an operator to attach to, and reported here so the fallback
    #: is visible BEFORE a run rather than inferred from a column after one.
    AGENT_DETACH_TRANSPORT = "agent_detach_transport"
    #: Which `gh` account loregarden's PR, merge and issue calls act as. With
    #: several signed in and none configured, it is whichever is active — one
    #: here was read-only on every workspace repo while `git push` still worked.
    GH_ACCOUNT = "gh_account"
    #: A done ticket whose landing added files the base's history has never
    #: had: the landing was dropped before it was published, and the ticket
    #: still reads delivered (lg-milestone-that-1316's six files).
    LANDED_FILES_REACH_BASE = "landed_files_reach_base"
    #: The dev server's last reload was refused (the new build does not import,
    #: so the old one still serves) or failed (nothing may be serving).
    DEV_SERVER_RELOAD = "dev_server_reload"
    #: The dev server is not following main: its checkout is on another branch,
    #: has diverged, or refused the fast-forward (`services.follow_main`).
    SERVER_FOLLOWS_MAIN = "server_follows_main"
    #: The server's Python is translated (Rosetta): twice the cpu for the same work.
    NATIVE_PYTHON = "native_python"
    #: The git the server and hooks spawn runs translated (Rosetta), or the hooks'
    #: bash does, so the git a hook script runs itself starts translated.
    NATIVE_GIT = "native_git"
    #: A module kept for a ticket (`kept-for:`) whose ticket is over or unknown.
    KEPT_CODE_TICKETS = "kept_code_tickets"
    #: A number an agent-facing document quotes that the code does not enforce,
    #: and how much of the corpus nothing checked (`services.thresholds.audit`).
    THRESHOLD_AUDIT = "threshold_audit"
    #: A memory graph file that exists under the memory root and is not a SQLite
    #: database, so the next `task sandbox` dies on it after spending the ~4
    #: minutes the ticket-database copy takes. Reported before that is spent;
    #: see `services.doctor_memory_graphs`.
    MEMORY_GRAPHS_READABLE = "memory_graphs_readable"
    #: Whether the workspace can run a ticket at all: its repo path is a git
    #: repository and its gate commands start, plus the visual declarations its
    #: visual lane needs. The same checks hold a ticket before its first stage;
    #: see `services.workspace_readiness`.
    WORKSPACE_READINESS = "workspace_readiness"
    #: How the workspace's last nightly canary ended: the stage and cause when
    #: it failed, and what it cost. See `services.canary_findings`.
    NIGHTLY_CANARY = "nightly_canary"
    #: The primary checkout — the one that boots the live server — parked on a
    #: branch carrying a migration origin/main does not ship, so the next boot
    #: or CLI call from there refuses to migrate the live database. Answered
    #: before anything is spent; see
    #: `services.doctor_primary_checkout_migrations`.
    PRIMARY_CHECKOUT_MIGRATIONS = "primary_checkout_migrations"
    #: A stage parked on a transition gate the environment would not let run:
    #: retrying by itself, or out of retries and waiting for a person
    #: (`services.doctor_unrun_gates`).
    UNRUN_GATES = "unrun_gates"
    #: A built-in agent or skill whose live row no longer says what its file
    #: says, because the file was edited without a migration to copy it in. The
    #: agent runs on the old text (`services.doctor_live_prompts`).
    LIVE_PROMPTS_CURRENT = "live_prompts_current"
