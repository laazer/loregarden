from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from loregarden.models.domain.process_enums import AgentTransport
from loregarden.services.claude_oauth_env import prime_claude_oauth_token_env
from loregarden.services.gh_account_env import prime_gh_user_env
from loregarden.services.locale_env import prime_locale_env
from loregarden.services.path_resolve import (
    expand_path,
    resolve_icloud_root,
    resolve_sqlite_path,
)


def _find_repo_root() -> Path:
    """The checkout this package sits in. `LOREGARDEN_REPO_ROOT` overrides it,
    read by pydantic-settings into the field and resolved by its validator."""
    here = Path(__file__).resolve()
    for parent in [here, *here.parents]:
        if (parent / "agent_context").is_dir() and (parent / "server").is_dir():
            return parent
    return here.parents[2]


#: The control-plane database every entry point opens unless `LOREGARDEN_DATABASE_URL`
#: says otherwise. Named once, because anything asking "is this target the live
#: database?" has to resolve the same url `Settings.database_url` defaults to. A
#: second spelling of this path agrees with this one right up until one of them
#: changes, after which that question silently answers no — a failure with no
#: symptom, which is why the name rather than the literal is what gets read.
DEFAULT_DATABASE_URL = "sqlite:///data/loregarden.db"

#: How long a landed server change may wait for in-flight work before follow-main
#: stops waiting for a moment that cuts nothing short and drains toward a reload (`reload_hold`).
FOLLOW_MAIN_DRAIN_AFTER_SECONDS = 7200
#: How long that drain holds new work back before the reload goes ahead with
#: whatever is still running, which the next boot's interruption sweep settles.
FOLLOW_MAIN_DRAIN_SECONDS = 600
#: How long the server may run behind main before the doctor says so.
FOLLOW_MAIN_BEHIND_WARN_SECONDS = 1800
#: The longest a workspace's nightly canary is skipped for unchanged pipeline
#: inputs: a night this many days after its last pass runs whatever the
#: fingerprint says (`nightly_canary.skip_reason`).
NIGHTLY_CANARY_MAX_SKIP_DAYS = 7
#: How long a linked worktree nothing tracks must sit untouched before the idle
#: worktree sweep asks whether it may go (`worktree_sweep`).
WORKTREE_SWEEP_IDLE_HOURS = 72
#: How long a local branch nothing tracks must go unmoved before the landed
#: branch sweep may delete it (`landed_branch_sweep`).
LANDED_BRANCH_SWEEP_IDLE_HOURS = 336


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LOREGARDEN_")

    repo_root: Path = _find_repo_root()
    database_url: str = DEFAULT_DATABASE_URL
    #: Idle connections the database pool keeps, and how many more it may open
    #: (-1: no limit). A limit deadlocks. FastAPI runs a sync endpoint in AnyIO's
    #: forty threads, and one with a response model then queues for a *second*
    #: turn on those threads to validate its response, with its session still
    #: holding a connection. So connections held are bounded by requests in
    #: flight, not by threads: at 20 + 40, past about a hundred requests, sixty
    #: finished endpoints wait for a thread while forty threads wait for a
    #: connection, and only the thirty-second pool timeout breaks it. On
    #: 2026-11-25 that stopped the server until it was restarted.
    #:
    #: A SQLite connection is two descriptors (database and WAL), and the server
    #: raises its limit to 65536 (``core.open_file_limit``), so descriptors run
    #: out past twenty thousand requests in flight. SQLite keeps a closed
    #: connection's database descriptor for reuse while any other is open, so the
    #: count after a burst stays at that burst's peak and does not grow.
    #:
    #: The idle size is the burst it absorbs without opening a connection. Every
    #: connection past it is opened for the burst and closed on return, and
    #: opening one runs the per-connection pragmas (`_configure_sqlite_connection`,
    #: 5.3% of the server's active time in a 120s profile, 2026-12-07). The live
    #: server then held 40 database descriptors, so its bursts reached 40
    #: connections against an idle pool of 20; 48 holds that peak with headroom.
    #: The limit stays at -1, so this changes what is kept, never what may wait.
    db_pool_size: int = 48
    db_max_overflow: int = -1
    #: Seconds between reconciliation passes. Short enough that a wedged lane or
    #: a stranded stage clears itself well inside the time it takes an operator
    #: to notice; 0 or less turns the timer off and leaves repair to startup,
    #: which is the cadence this replaced.
    reconcile_interval_seconds: float = 30.0
    #: Stopping processes left running from a deleted loregarden temp checkout
    #: (`services.orphaned_temp_processes`), on the reconciliation pass. A
    #: sandbox never runs it: the main server owns this machine's processes.
    orphaned_temp_process_sweep_enabled: bool = True
    #: Removing a loregarden temp checkout whose owner file names a process
    #: that is gone (`services.temp_holders`), on the reconciliation pass. A
    #: sandbox never runs it, for the same reason as the process sweep.
    orphaned_temp_holder_sweep_enabled: bool = True
    #: The nightly workspace canary (`services.nightly_canary`), started by the
    #: reconciliation pass. Off here turns it off everywhere; a workspace's
    #: profile (`canary.enabled`) turns it off for that workspace alone.
    #: Off by default since 2026-12-19, by the operator's decision: the nightly
    #: runs were spending capacity and filing work faster than it drained. Set
    #: LOREGARDEN_NIGHTLY_CANARY_ENABLED=true to bring them back. This is only the
    #: default: an operator's choice in Settings → Canaries, stored in the
    #: database, wins over it (`services.canary_settings.canaries_enabled`).
    nightly_canary_enabled: bool = False
    #: The UTC hour a night's canaries start (7 is 02:00 US Eastern). A night
    #: stays due until the next one starts, so a server that was down (or a
    #: machine asleep) at the hour starts that night's canary late when it is
    #: back; a night that passes with the server down throughout is recorded
    #: as missed (`CanaryStatus.MISSED`).
    nightly_canary_utc_hour: int = Field(default=7, ge=0, le=23)
    #: A canary still unfinished this long after it started is failed, naming
    #: the stage it was on.
    nightly_canary_timeout_hours: float = Field(default=8.0, gt=0)
    #: A night whose pipeline inputs (`canary_fingerprint`) match the workspace's
    #: last passing canary is recorded as skipped instead of run, for at most
    #: this many days after that pass. 1 runs every night.
    nightly_canary_max_skip_days: int = Field(default=NIGHTLY_CANARY_MAX_SKIP_DAYS, ge=1)
    #: The model and effort a canary's stages run on (`canary_runtime`), pinned
    #: on the canary's own ticket so no real ticket is touched. A canary tests
    #: the plumbing, not judgment. Sonnet, not haiku:
    #: `cli_settings.WEAK_MCP_CLAUDE_MODELS` names haiku as too weak to drive the
    #: `loregarden_*` tools every stage must call. "" inherits the workspace's.
    nightly_canary_claude_model: str = "sonnet"
    #: Applied to every adapter with an effort ladder; each has these three.
    nightly_canary_effort: Literal["", "low", "medium", "high"] = "low"
    #: Host the network-wait probe connects to (port 443) to decide whether a
    #: ticket parked on an unreachable provider can resume. Empty disables
    #: network waits: an unreachable provider then spends its transient retries.
    network_probe_host: str = "api.anthropic.com"
    #: How often the idle worktree sweep runs, and the landed branch sweep with it
    #: (`worktree_sweep`); 0 disables both.
    worktree_sweep_interval_seconds: float = 6 * 3600.0
    #: A linked worktree untouched this long is asked about; see
    #: `WORKTREE_SWEEP_IDLE_HOURS`.
    worktree_sweep_idle_hours: float = Field(default=WORKTREE_SWEEP_IDLE_HOURS, gt=0)
    #: A landed branch unmoved this long goes; see `LANDED_BRANCH_SWEEP_IDLE_HOURS`.
    landed_branch_sweep_idle_hours: float = Field(default=LANDED_BRANCH_SWEEP_IDLE_HOURS, gt=0)
    # How often the GitHub issue scheduler looks for a workspace whose
    # background sync is due. Each workspace sets its own interval; this is
    # only the resolution. 0 disables the scheduler entirely.
    github_sync_tick_seconds: float = 60.0
    #: How often the research schedule looks for a saved question whose re-run is due.
    #: Each question sets its own interval in days; this is only the resolution. 0 is off.
    research_schedule_tick_seconds: float = 300.0
    #: How often initiative autopilot looks for ready work. Non-positive is off.
    autopilot_interval_seconds: float = 60.0
    #: How often the reference survey dispatches the head of its queue. Non-positive is off.
    reference_survey_interval_seconds: float = 120.0
    #: Survey passes running at once. Each holds a queue lane like any ticket.
    reference_survey_max_concurrent_passes: int = 1
    #: A launched branch instance unused this long is stopped (`services/instance_idle.py`);
    #: its record stays, exited, with the reason. One whose launching run is still live is
    #: never stopped. Non-positive is off.
    instance_idle_stop_minutes: float = 30.0
    #: How often the idle instance sweep runs. Non-positive is off.
    instance_idle_sweep_seconds: float = 60.0
    #: A launched branch instance whose whole process tree uses more physical memory than
    #: this is killed (`services/instance_memory.py`), with the reason on its record. Main
    #: servers peak near 1.2 GB; one runaway preview reached 56 GB. Non-positive is off.
    instance_memory_limit_mb: float = 4096.0
    #: How often that is measured. That runaway gained about 3 GB a minute, so seconds,
    #: not minutes. Non-positive is off.
    instance_memory_check_seconds: float = 5.0
    #: Files a map-bounded pass is assigned; one entry over it is still assigned whole.
    reference_survey_pass_file_budget: int = 60
    # Push-on-edit: how often the worker drains edited tickets (0 disables the
    # worker), and how long an edit waits for more before it is pushed.
    github_push_poll_seconds: float = 0.5
    github_push_debounce_seconds: float = 2.0
    #: How long shutdown waits for in-flight agent runs to land before handing
    #: what is left to the interruption path. Short by default: a silent hang on
    #: shutdown is worse than the interruption it is trying to avoid. 0 disables
    #: the wait, restoring the pre-drain behaviour of exiting immediately.
    drain_timeout_seconds: float = 20.0
    #: The bound on waiting to reload onto a landed change (`reload_hold`): past
    #: `follow_main_drain_after_seconds` behind main new work is held whatever is
    #: running, and `follow_main_drain_seconds` later the server reloads (0 never
    #: drains). See the module constants above.
    follow_main_drain_after_seconds: float = FOLLOW_MAIN_DRAIN_AFTER_SECONDS
    follow_main_drain_seconds: float = FOLLOW_MAIN_DRAIN_SECONDS
    follow_main_behind_warn_seconds: float = FOLLOW_MAIN_BEHIND_WARN_SECONDS
    #: Files attached to Home chat turns, one directory per conversation.
    #: Relative paths resolve against ``repo_root``, beside the database.
    chat_attachments_dir: Path = Path("data/chat-attachments")
    #: Screenshots an agent attaches as review evidence, one directory per
    #: ticket. Copied in at attach time so the review page never serves a path
    #: an agent named.
    review_captures_dir: Path = Path("data/review-captures")
    #: Where a detached agent writes its own stdout, stderr and exit code, one
    #: `<run_code>-<run_id[:8]>.{out,err,rc}` trio per run. Resolved against
    #: ``repo_root`` below, beside the other data dirs: the agent runs with a
    #: ticket worktree as its cwd, so a relative path would scatter these.
    run_log_dir: Path = Path("data/run-logs")
    #: How an agent process is detached from this server. ``None`` means decide
    #: at spawn — tmux when it is installed, files otherwise — which is not the
    #: same as pinning FILE. The per-run toggle is lg-durable-remote-338.
    agent_detach_transport: AgentTransport | None = None
    #: The tmux socket (`tmux -L <name>`) every tmux-transport agent runs on. A
    #: server of loregarden's own rather than the operator's default one: it
    #: never exits when its last session does (see `_spawn_in_tmux`), and an
    #: operator's `kill-server` or `~/.tmux.conf` cannot reach the agents on it.
    agent_tmux_socket: str = "loregarden"
    agent_context_dir: Path = Path("agent_context")
    #: The agent_context/ of the checkout this code runs from, which `repo_root`
    #: may not be: the CLI points `repo_root` at the primary checkout to reach the
    #: shared database. A migration copies seed files that ship in its own commit,
    #: so it reads them here; set below, never from the environment.
    seed_context_dir: Path = Path("agent_context")
    workflow_templates_dir: Path = Path("agent_context/workflows")
    #: The harness a run uses when no env, ticket or workspace pin names one. Never
    #: `local`: that is a test stub that runs no model and reports `pass`, and when
    #: it was this default every stage in a workspace with no provider passed
    #: without doing anything (lg-protocol-executors-2843). Tests pin it via
    #: `LOREGARDEN_CLI_ADAPTER` in conftest.
    cli_adapter: str = "claude"
    claude_model: str = ""
    cursor_model: str = ""
    codex_model: str = ""
    lmstudio_base_url: str = "http://127.0.0.1:1234/v1"
    lmstudio_model: str = ""
    #: Default-off closed-decision shadow beside classify DEFAULT
    #: (lg-code-knowledge-1140). When true, records a DecisionResult without
    #: steering the dispatched agent.
    classify_shadow_decision: bool = False
    #: How many fresh-context iterations one LM Studio stage may take. Small
    #: local models drown in an ever-growing conversation long before a stage is
    #: done, so each iteration restarts from a prompt rebuilt out of the
    #: database rather than replaying the last one's messages. Bounded because an
    #: unbounded loop is the failure this replaces, not an improvement on it.
    lmstudio_max_iterations: int = 4
    opencode_model: str = ""
    claude_effort: str = ""
    cursor_effort: str = ""
    lmstudio_effort: str = ""
    opencode_effort: str = ""
    claude_permission_mode: str = "default"
    claude_output_format: str = "stream-json"
    cursor_output_format: str = "stream-json"
    allow_permission_bypass: bool = False
    permission_approval_timeout_seconds: float = 3600.0
    triage_timeout_seconds: int = 300
    mcp_url: str = "http://127.0.0.1:8000/mcp"
    #: Where this process is serving, as `scripts/dev-server.sh` started it.
    #: Unset (tests, the packaged sidecar) means "not a dev server", and the
    #: process does not advertise itself in the local instance registry.
    dev_host: str = "127.0.0.1"
    dev_port: int | None = None
    #: A branch instance launched from the Local instances panel: running on a
    #: snapshot of main's database, beside main's live agents and worktrees.
    #: Boot skips everything that acts on what the database *describes* —
    #: adopting run processes, failing "interrupted" runs, pruning worktrees,
    #: resuming orchestrations — because in a snapshot all of that describes
    #: main's machinery, not this process's. See `local_instances`.
    sandbox: bool = False
    # Vite dev server origins, plus Tauri's fixed webview origins for the
    # packaged desktop app (tauri://localhost on macOS/Linux, the
    # http(s)://tauri.localhost variants on Windows) — none of these are
    # user-configurable, so it's safe to always allow them.
    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "tauri://localhost",
        "http://tauri.localhost",
        "https://tauri.localhost",
    ]
    # Optional shared-secret bearer token. When set, all /api and /mcp requests
    # must present it (Authorization: Bearer <token> or X-Loregarden-Token).
    # Empty (default) keeps the zero-config local dev flow with auth disabled.
    api_token: str = ""
    # Filesystem ceiling for the workspace path browser / importer. Empty
    # defaults to the user's home directory (legacy behaviour). Set this to a
    # narrower directory (e.g. your projects folder) to restrict how far the
    # unauthenticated browse/import endpoints can read.
    browse_root: str = ""
    # Reference repos: third-party checkouts the ticket studio scoper reads
    # alongside the workspace repo. Empty defaults to ~/.loregarden/reference_repos.
    reference_repo_cache_dir: str = ""
    reference_repo_clone_timeout: int = 600
    # Fetch-through cache for reference MCP tools (wired by later tickets).
    reference_cache_ttl_seconds: int = 604800  # 7 days
    reference_fetch_timeout_seconds: float = 15.0
    reference_fetch_max_bytes: int = 5_000_000
    reference_fetch_max_redirects: int = 5
    # iCloud + Obsidian memory (optional — empty disables external memory backends)
    icloud_root: str = ""
    obsidian_vault_dir: str = ""
    obsidian_memory_subdir: str = "Loregarden/Memory"
    obsidian_learnings_subdir: str = "Loregarden/Learnings"
    obsidian_blogposts_subdir: str = "Loregarden/BlogPosts"
    obsidian_checkpoints_subdir: str = "Loregarden/Checkpoints"
    # Structured memory graph SQLite (optional; defaults under iCloud when vault is set)
    memory_sqlite_url: str = ""
    # CI integration: `services.ci_service` (the loop), `ci_poll_scheduler` (its input).
    ci_webhook_secret: str = ""  # GitHub webhook secret (empty disables signature verification)
    ci_enabled: bool = True  # Off: no poll, the webhook records nothing, no fix turns
    ci_poll_tick_seconds: float = 120.0  # How often open PRs' checks are read; 0 disables
    ci_retry_limit: int = 3  # Fix turns per ticket between passing CI results
    ci_auto_fix_timeout: int = 600  # Agent run timeout for a fix turn, in seconds
    ci_log_retention_days: int = 30  # Failed-job logs kept on a CI result this long
    # Merge queue (`services.merge_queue_loop`), advanced on the CI poll tick.
    # A staged commit whose required checks have not all finished within this
    # long is timed out, visibly, rather than waited on forever. CI runs ~7-15
    # minutes; the margin covers a queued runner and one rerun.
    merge_queue_check_timeout_seconds: float = 5400.0
    # Restages one entry may take (base moved, push refused) before it fails.
    merge_queue_max_attempts: int = 6
    # Automatic retries one entry may spend on recoverable stops (checks timed
    # out, a flaky check, a failed base fetch, a merge call GitHub answered
    # with a 5xx) before its card asks a person
    # (`merge_queue_stop_reasons`). 2 because, in the 30 days to 2026-12-04,
    # one PR's suite-time check failed twice on a tree that then landed.
    merge_queue_auto_retries: int = 2
    # Checks whose failure alone is retried rather than judged: each failed and
    # then passed on the same tree every time the queue saw it (4/4 then).
    merge_queue_flaky_checks: list[str] = ["Suite time (vs main)"]
    # While a queue's head is testing or merging, its cycle also runs this often
    # (`ci_poll_scheduler.run_merge_queue_fast_tick`): the head's own PR is read,
    # never `gh pr list`, so it lands seconds after its last check. 0 disables.
    merge_queue_fast_poll_seconds: float = 15.0
    # The dev server fast-forwards its own checkout onto landed main and reloads
    # (`services.follow_main`). Off by default so no test, sandbox or ad-hoc
    # server moves a checkout; `scripts/dev-server.sh` turns it on.
    follow_main: bool = False
    # Parallel Execution settings
    max_parallel_agents: int = 3  # Max concurrent agent runs (2-5)
    worktree_cleanup_delay_hours: int = 1  # Auto-cleanup after merge
    parallel_enabled: bool = True  # Feature flag for parallel execution

    # Docker capacity ledger. The ceiling is derived from `docker info` unless
    # both overrides below are set; `headroom` is the fraction of the machine
    # this control plane is willing to book, and `reserved_*` is the standing
    # baseline of containers that no lease accounts for (a personal Postgres,
    # say). The ledger tracks leases only and must not pretend to attribute
    # load it did not grant.
    docker_capacity_enabled: bool = True
    docker_capacity_headroom: float = 0.75
    docker_capacity_cpus: float = 0.0  # override; 0 = derive from docker info
    docker_capacity_memory_mb: int = 0  # override; 0 = derive
    docker_capacity_max_leases: int = 4  # concurrency, the third dimension
    docker_reserved_cpus: float = 1.0
    docker_reserved_memory_mb: int = 2048
    docker_binary: str = "docker"
    docker_probe_timeout_seconds: float = 10.0
    docker_info_cache_seconds: float = 300.0
    docker_lease_ttl_seconds: int = 900
    docker_lease_max_ttl_seconds: int = 7200
    docker_lease_orphan_grace_seconds: int = 300
    docker_waiting_ttl_seconds: int = 600
    # An MCP reserve may wait inline this long before telling the caller to
    # poll. Capped hard: the call runs inside an agent's turn and spends the
    # run's wall-clock budget.
    docker_lease_inline_wait_max_seconds: float = 10.0
    # A stage that declared a footprint waits in line while it moves; when nothing
    # ahead has finished or been seen working for this long its run fails
    # (services/capacity/capacity_line.py). The orchestrator is a background thread, so it
    # may block where an MCP handler may not.
    docker_stage_wait_seconds: float = 300.0
    # Wait estimation and poll back-pressure. The estimate is what makes the
    # poll interval honest — a fixed interval wastes calls on a long wait and
    # misses a short one — and the minimum interval is what stops a caller that
    # ignores the advice from turning the ledger into its own bottleneck.
    docker_wait_lookback_days: int = 30
    docker_poll_min_interval_seconds: float = 5.0
    docker_poll_max_interval_seconds: float = 120.0
    # Containers this machine runs that no lease will ever account for — a
    # personal database, a service left up on purpose. Named explicitly rather
    # than guessed at by age or naming convention: a standing container reported
    # as unaccounted on every sweep is noise, and noise is how a check stops
    # being read. Comma-separated.
    docker_baseline_projects: str = ""
    docker_baseline_containers: str = ""
    # The host pool — the machine itself, which docker claims are also charged
    # to. Same shape as the docker knobs; the reserve is what the editor, the
    # browser and the control plane itself use, which no lease accounts for.
    host_capacity_headroom: float = 0.8
    host_capacity_cpus: float = 0.0  # override; 0 = derive from the OS
    host_capacity_memory_mb: int = 0  # override; 0 = derive
    host_capacity_max_leases: int = 6
    host_reserved_cpus: float = 1.0
    host_reserved_memory_mb: int = 4096
    # Load from outside the ledger (the browser, the window server, a dev server's
    # reloader) holds back a claim of at least `host_load_gate_min_cpus` while the
    # ledger already holds something — GNU make's `-l` rule — for at most
    # `host_load_patience_seconds` of that claim's wait, after which it is judged
    # on the ceiling alone so a box that is always busy cannot starve the line.
    # See services/capacity/host_capacity.py.
    host_load_aware: bool = True
    host_load_gate_min_cpus: float = 1.0
    host_load_patience_seconds: float = 600.0
    # ...scaled by how far past `host_pressure.LOAD_CEILING_PER_CPU` the load
    # average is, up to this many times: 5 x 600s stays under the capacity
    # wrapper's one-hour stall timeout.
    host_load_patience_max_factor: float = 5.0
    host_load_max_age_seconds: float = 15.0
    # Every agent run holds a small host lease for its lifetime (see
    # services/runs/run_capacity.py). A run waits in line while it moves; when nothing
    # ahead has finished or been seen working for this long it fails naming who
    # holds the line (services/capacity/capacity_line.py). It once failed after this long
    # however fast the line moved, which blocked a survey pass behind an orderly
    # queue of suites.
    agent_run_capacity_enabled: bool = True
    agent_run_capacity_wait_seconds: float = 1800.0
    # A transition's gate commands keep their place in line while it moves; when
    # nothing ahead has finished or been seen working for this long the gate
    # reports UNAVAILABLE naming who holds the line — never passes unexamined
    # (services/capacity/capacity_line.py).
    gate_capacity_wait_seconds: float = 1800.0
    # How long a run whose capacity lease was just granted polls for an execution
    # lane to come back into (services/capacity/lane_yield.py). It gave its lane
    # up for the wait, so the pool may have filled behind it; a one-shot re-claim
    # would report UNAVAILABLE for a lane that frees a second later. Seconds, not
    # the half-hour the capacity line waits: lanes turn over with every stage,
    # and a run that cannot get one back quickly is better refused than parked.
    lane_reclaim_wait_seconds: float = 60.0
    # The verified-locations brief injected into an implementer's prompt
    # (agents/verified_locations_context.py). Fields rather than constants because
    # the budgets are autodev-studio's starting point, to be tuned against this
    # control plane's own measured spend; `verified_locations_enabled` is what
    # makes a before/after measurement reproducible on one ticket and one tree.
    verified_locations_enabled: bool = True
    verified_locations_excerpt_total_chars: int = 9000
    verified_locations_excerpt_per_file_chars: int = 4000
    verified_locations_block_chars: int = 16000
    # The per-lane review directive injected into a review lane's prompt
    # (agents/review_directive_context.py). 6000 against a block R9.d bounds at
    # 4,000 characters: the cap is a backstop for a catalog that grew, not the
    # bound itself, and a cap below the block would truncate every round at a
    # cost nobody chose. A cut is reported by `titled_block`, never silent.
    review_directive_block_chars: int = 6000
    # The ancestor-document index injected into every stage prompt
    # (agents/ancestor_documents_context.py). Derived rather than guessed: 20
    # documents × (105-char worst live title + 704-char worst live summary +
    # ~60 chars of framing) ≈ 17 KB worst case, while at the measured mean
    # summary of 38 chars a full 20-document block is under 3 KB. 8000 lets
    # every realistic chain through whole and makes the pathological one cut at
    # a `### ` document boundary, where the truncation notice and the
    # unconsumed-context notice both name what it dropped. There is no
    # per-summary cap: a per-summary cut would be a second truncation with no
    # reporter.
    ancestor_documents_block_chars: int = 8000
    #: The operator's time zone, as an IANA name (``America/Los_Angeles``). A
    #: wait given a bare date wakes when that date begins here, not at UTC
    #: midnight, which is the evening before for anyone west of UTC. Empty: the
    #: zone of the machine the server runs on, which for this local control
    #: plane is the operator's (`services.operator_clock`).
    operator_timezone: str = ""

    @field_validator("repo_root")
    @classmethod
    def _absolute_repo_root(cls, value: Path) -> Path:
        """Every data dir is joined onto this, and a detached agent's shell
        resolves those paths against its own cwd, not the server's: a relative
        root writes run output where the server never reads it."""
        return value.expanduser().resolve()

    @field_validator("operator_timezone")
    @classmethod
    def _known_operator_zone(cls, value: str) -> str:
        """An unknown name would otherwise fail on the first sweep, not at startup."""
        name = value.strip()
        if name:
            try:
                ZoneInfo(name)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise ValueError(
                    f"LOREGARDEN_OPERATOR_TIMEZONE: unknown time zone {name!r}"
                ) from exc
        return name

    @field_validator("database_url", "memory_sqlite_url", mode="before")
    @classmethod
    def _strip_sqlite_url(cls, value: object) -> object:
        # isinstance: pydantic before-validator receives raw input
        if isinstance(value, str):  # py-org: allow-isinstance
            return value.strip()
        return value


settings = Settings()
settings.run_log_dir = settings.repo_root / settings.run_log_dir
settings.agent_context_dir = settings.repo_root / settings.agent_context_dir
settings.seed_context_dir = _find_repo_root() / "agent_context"
settings.workflow_templates_dir = settings.repo_root / settings.workflow_templates_dir


def _prime_cursor_api_key_env() -> None:
    """Export Cursor auth for headless ``cursor-agent -p`` subprocesses.

    Prefer an explicit User API key file; otherwise reuse the Cursor IDE session
    token already on this machine (same store the Usage modal reads).
    """
    from loregarden.services.cursor_cli_auth import prime_cursor_api_key_env

    prime_cursor_api_key_env(repo_root=settings.repo_root)


# Every `claude` subprocess needs the cached token; see `claude_oauth_env`.
prime_claude_oauth_token_env(repo_root=settings.repo_root)
_prime_cursor_api_key_env()
# The `gh` account a publish acts as, for every launcher and not only
# dev-server.sh in the primary checkout; see `gh_account_env`.
prime_gh_user_env(repo_root=settings.repo_root)
# The locale a shell would give every workspace command; see `locale_env`.
prime_locale_env()

from loregarden.services.memory_config import load_local_memory_config_into_settings  # noqa: E402
from loregarden.services.memory_scope import graph_path_for_workspace  # noqa: E402

# A sandbox's database and memory come from its launcher's environment. The
# local file could point either back at main's — it is in the checkout, and
# the primary checkout is a legitimate thing to launch a sandbox from.
if not settings.sandbox:
    load_local_memory_config_into_settings()


def resolved_icloud_root() -> Path | None:
    return resolve_icloud_root(settings.icloud_root)


def resolved_obsidian_vault() -> Path | None:
    raw = settings.obsidian_vault_dir.strip()
    if not raw:
        return None
    path = expand_path(raw, repo_root=settings.repo_root)
    return path if path.is_dir() else None


def resolved_database_path() -> Path:
    return resolve_sqlite_path(settings.database_url, settings.repo_root)


def _memory_sqlite_base_path() -> Path | None:
    raw = settings.memory_sqlite_url.strip()
    if raw:
        return resolve_sqlite_path(raw, settings.repo_root)
    vault = resolved_obsidian_vault()
    icloud = resolved_icloud_root()
    if vault:
        return vault / "Loregarden" / "memory.db"
    if icloud:
        return icloud / "Loregarden" / "memory.db"
    return None


def resolved_memory_sqlite_path(workspace_slug: str = "") -> Path | None:
    """The workspace's graph file, under the one slug rule.

    This was a verbatim second copy of that rule, unguarded: it stripped the
    slug and joined it raw, so `'/etc'` discarded the vault root entirely,
    `'   '` collapsed onto the shared multi-tenant base file, and
    `'./loregarden'` was silently rewritten onto a live workspace's own
    stores. `AgentMemoryService.status()` reaches it, so one MCP argument
    handed an agent a path every read and write path refuses. There is one
    copy now, in `memory_scope`; see `graph_path_for_workspace` for why a
    refusal beats a rewrite.
    """
    return graph_path_for_workspace(_memory_sqlite_base_path(), workspace_slug)


def memory_backends_enabled() -> bool:
    return resolved_obsidian_vault() is not None or resolved_memory_sqlite_path() is not None
