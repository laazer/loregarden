"""The docker capacity ledger: one claim per row, plus the pool it draws from.

**Two tables, and the split is not the one `queued_runs` made.** `docker_leases`
holds waiters and holders together, because a waiter *becomes* a holder in
place: same owner, same weights, same TTL, same docker identity. `queued_runs`
needed `entry_kind` to tell two genuinely different regimes apart; this is one
lifecycle, and splitting it would put a delete and an insert either side of every
grant — precisely where a double-booking would hide. Ended rows stay as the audit
trail the reaper's warnings point at.

`docker_capacity_pool` holds one row per `CapacityPool`: `'global'` (the
docker VM — the id predates the host pool and older builds still read it) and
`'host'` (the machine). The rows exist for one reason: something a conditional
UPDATE can key on. Admission has to decide
"does this claim fit" and "grant it" in one statement, and there is no SQLite
statement that both sums a ledger and inserts conditionally on that sum —
`SELECT SUM(...)` then `INSERT` is the select-then-mutate defect `claim_free_slot`
was written to remove, one aggregate wider. So the pool carries running totals
and a `revision` counter, and the claim is a single UPDATE whose WHERE clause
holds every dimension at once.

**The ledger stays authoritative; the pool is a derived index over it.** Every
reap pass recomputes the totals from the rows in one statement, so a process
killed between the pool update and the row commit leaks capacity for at most one
sweep rather than forever.

The ceiling lives on the pool row too, rather than being passed in per claim: if
each racer supplied its own locally cached number, two processes with different
cache ages would enforce different limits. Comparing against a column means
every racer is judged by one number.

SAME MAPPER-ORDER CAVEAT AS `queue_tables`: these carry bare foreign key columns
with no `Relationship`, so a flush can emit a lease INSERT before the run it
names. Tests must commit parent runs and tickets first — `tests/factories.py`
has always said so.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from loregarden.models.domain.enums import str_enum_column, utcnow
from loregarden.models.domain.enums_capacity import (
    CapacityClass,
    CapacityPool,
    DockerCeilingSource,
    DockerFootprint,
    DockerHolderKind,
    DockerLeaseEndReason,
    DockerLeaseStatus,
)
from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel

#: The docker pool's row. Named rather than implied, so a query reading the
#: wrong row is a typo rather than a silent empty result. Still `'global'`
#: because builds that predate the host pool read it under that id.
GLOBAL_POOL_ID = "global"
#: The machine's own pool, which every lease is charged to.
HOST_POOL_ID = "host"

POOL_ROW_IDS: dict[CapacityPool, str] = {
    CapacityPool.DOCKER: GLOBAL_POOL_ID,
    CapacityPool.HOST: HOST_POOL_ID,
}


class DockerCapacityPool(SQLModel, table=True):
    """Running totals and the ceiling in force. One row per `CapacityPool`.

    `revision` is what tells "lost a race" apart from "genuinely full": a
    conditional UPDATE that matched no row could mean either, and retrying is
    right for the first and wrong for the second.
    """

    __tablename__ = "docker_capacity_pool"

    id: str = Field(default=GLOBAL_POOL_ID, primary_key=True)

    #: Derived from the ledger. Repaired from it at the end of every reap pass.
    held_cpus: float = 0.0
    held_memory_mb: int = 0
    held_count: int = 0

    ceiling_cpus: float = 0.0
    ceiling_memory_mb: int = 0
    ceiling_leases: int = 0
    ceiling_source: DockerCeilingSource = Field(
        default=DockerCeilingSource.UNKNOWN,
        sa_column=str_enum_column(DockerCeilingSource, DockerCeilingSource.UNKNOWN),
    )
    #: When the measurement behind the ceiling was taken. Null while it has never
    #: been measured, which is not the same as measured-as-zero.
    probed_at: datetime | None = None
    #: Why the last probe failed, carried so every payload quoting a stale
    #: ceiling can say what went wrong rather than just that it is old.
    probe_error: str = ""
    #: Busy cores the ledger does not account for, measured with the ceiling
    #: (host pool only; see `host_capacity.external_cpus`). Not part of the
    #: ceiling: the ceiling is the machine's size, which refusals and fitting
    #: read, and this is how much of it something else is using right now.
    #: `server_default` because the pool rows are seeded by raw INSERTs in
    #: migrations that predate this column and name every column they knew of.
    external_cpus: float = Field(default=0.0, sa_column_kwargs={"server_default": "0"})
    #: The load average per cpu measured with `external_cpus`, which scales how
    #: long that load holds a claim back (`docker_ledger.load_patience_seconds`).
    #: 0 is "not measured", which leaves the patience at its base.
    host_load_per_cpu: float = Field(default=0.0, sa_column_kwargs={"server_default": "0"})
    #: CPU held agent runs were measured using beyond what they booked, summed
    #: (`agent_overuse`). Counted as held by every top-level host claim, with no
    #: patience: it is the ledger's own holders, not the browser.
    overuse_cpus: float = Field(default=0.0, sa_column_kwargs={"server_default": "0"})

    #: Bumped by every successful claim and release, so a racer can tell whether
    #: the pool moved under its read.
    revision: int = 0
    #: Handed out to waiters. Monotonic and global, so two concurrent waiters
    #: cannot both take position 7. Only the docker row's counter is used: there
    #: is one line across both pools.
    next_position: int = 1


class DockerLease(SQLModel, table=True):
    """One claim on docker capacity, from request through to release."""

    __tablename__ = "docker_leases"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    status: DockerLeaseStatus = Field(
        default=DockerLeaseStatus.WAITING,
        sa_column=str_enum_column(DockerLeaseStatus, DockerLeaseStatus.WAITING, index=True),
    )

    holder_kind: DockerHolderKind = Field(
        default=DockerHolderKind.AD_HOC,
        sa_column=str_enum_column(DockerHolderKind, DockerHolderKind.AD_HOC),
    )
    #: Free text naming who asked. Required in practice: an unlabelled lease on
    #: a full board tells an operator nothing about what to go and stop.
    holder_label: str = ""
    agent_run_id: str | None = Field(default=None, foreign_key="agent_runs.id", index=True)
    orchestration_run_id: str | None = Field(default=None, foreign_key="orchestration_runs.id")
    ticket_id: str | None = Field(default=None, foreign_key="tickets.id")
    workspace_id: str | None = Field(default=None, foreign_key="workspaces.id")
    #: A shell the lease was taken from, when the caller supplied one. A pid that
    #: no longer exists settles liveness outright, with no docker call at all.
    holder_pid: int | None = None
    #: The process whose death makes this reservation worthless: the `git push`
    #: behind a pre-push hook, or the topmost ancestor below init. Resolved when
    #: the lease is created, because an orphaned hook's chain no longer names it
    #: (`capacity/capacity_launcher.py`). None when it could not be read, which
    #: leaves the lease judged by `holder_pid` and the poll TTL alone.
    launcher_pid: int | None = None
    #: How long this lease may go unrenewed before it is reclaimed, for work
    #: that runs INSIDE the serving process. Such a lease stamps `holder_pid`
    #: with the server's own pid, which is alive for as long as loregarden is
    #: up, so `holder_gone` can never free it and only the TTL ever does
    #: (`services/capacity/capacity_heartbeat.py`). Null means no heartbeat was
    #: promised, which leaves the lease judged by `holder_pid` and the TTL as
    #: before — never "stale". The bound is stamped per lease rather than read
    #: from the constant so that retuning it cannot retroactively reclaim a
    #: lease taken under the old one.
    heartbeat_bound_seconds: int | None = None

    #: A child lease draws on its parent's grant before the pools: a gate run
    #: inside an agent run that already holds capacity. `covered_*` is the part
    #: of this lease's price the parent's unused allotment paid for; only the
    #: rest is booked against the pools, and a child takes no lease-count slot of
    #: its own. Children never wait in line — see `capacity_children`.
    parent_lease_id: str | None = Field(default=None, foreign_key="docker_leases.id", index=True)
    covered_cpus: float = 0.0
    covered_memory_mb: int = 0
    #: Whether this lease takes one of its pools' lease-count slots. The slot
    #: dimension caps how many heavy things run at once; a child runs inside its
    #: parent's slot, and an agent run's lease is a small standing claim that
    #: must not crowd out the test suites the slots exist to space apart.
    takes_slot: bool = True
    #: On a parent: what its live children have drawn from it. A running total
    #: so that covering a child is one conditional UPDATE, like the pool's.
    child_covered_cpus: float = 0.0
    child_covered_memory_mb: int = 0

    #: The pool this claim asked for. A docker claim is also charged to the host
    #: pool; see `CHARGED_POOLS`.
    pool: CapacityPool = Field(
        default=CapacityPool.DOCKER,
        sa_column=str_enum_column(CapacityPool, CapacityPool.DOCKER),
    )
    footprint: DockerFootprint = Field(
        default=DockerFootprint.CUSTOM,
        sa_column=str_enum_column(DockerFootprint, DockerFootprint.CUSTOM),
    )
    #: A sweep holds the one sweep slot of `repo_key`'s repository; see
    #: `services/sweep_limit.py`. The column's DEFAULT reads a lease written by a
    #: build that predates it back as ordinary work.
    capacity_class: CapacityClass = Field(
        default=CapacityClass.ORDINARY,
        sa_column=str_enum_column(CapacityClass, CapacityClass.ORDINARY),
    )
    #: The repository the work runs in, as its git common directory, so every
    #: worktree of one repository shares one key. Empty when the caller named none.
    repo_key: str = ""
    #: The RESOLVED price, not re-derived from `footprint` later. Retuning the
    #: weights table must not retroactively change what a live lease is
    #: accounted at.
    cpus: float = 0.0
    memory_mb: int = 0

    #: What the holder actually started, stamped after the fact. This is what
    #: turns TTL-only reaping into probe-gated reaping: a lease naming nothing
    #: has only its clock to be judged by.
    compose_project: str = ""
    container_names_json: str = "[]"

    #: FIFO order among waiters. Head-of-line: a large claim at the head is not
    #: skipped, except by a small standing claim that cannot delay it
    #: (`services/capacity/capacity_passing.py`). A prioritized waiter's position sits in
    #: a band below every normal one (`docker_ledger.priority_position`), so the
    #: one ordering key every reader already sorts by puts it first.
    position: int = 0
    #: Why this lease was put ahead of the line; empty when it never was.
    #: Required to prioritize, and shown on the board, so a jump is always
    #: attributable.
    priority_reason: str = ""
    prioritized_at: datetime | None = None
    ttl_seconds: int = 900
    #: How long this was expected to hold its capacity (`capacity/expected_time.py`):
    #: what the caller stated, or the longest of the recent runs like it when it
    #: stated nothing. Shown, never enforced. Null: neither was there.
    expected_seconds: int | None = None
    expected_from_history: bool = Field(default=False, sa_column_kwargs={"server_default": "0"})

    requested_at: datetime = Field(default_factory=utcnow)
    granted_at: datetime | None = None
    expires_at: datetime | None = Field(default=None, index=True)
    last_renewed_at: datetime | None = None
    released_at: datetime | None = None
    end_reason: DockerLeaseEndReason | None = Field(
        default=None,
        sa_column=str_enum_column(DockerLeaseEndReason, nullable=True),
    )

    #: What the last liveness probe found, and why it found nothing when it
    #: failed. Recorded rather than discarded because an expired lease held open
    #: by an unreachable daemon and one held open by a running stack look
    #: identical on the board otherwise.
    last_probe_at: datetime | None = None
    last_probe_outcome: str = ""
    last_probe_error: str = ""
    running_container_count: int | None = None

    #: Poll bookkeeping. `poll_count` is how often the caller asked, and
    #: `throttled_poll_count` how often it asked too soon — the second is the
    #: interesting one, because a caller that ignores `poll_after_seconds` shows
    #: up here rather than only as load.
    last_polled_at: datetime | None = None
    poll_count: int = 0
    throttled_poll_count: int = 0

    #: How far the held command has got, as it last reported through its
    #: progress file (`services/capacity/capacity_progress.py`): the step it is on and,
    #: for a test runner, how many of how many. Empty for a command that never
    #: reports — the board then shows only how long it has held.
    progress_step: str = ""
    progress_done: int | None = None
    progress_total: int | None = None
    progress_at: datetime | None = None
    #: When the command passed its time limit and was let go on because it was still
    #: making progress (`services/capacity/time_extension.py`). Null: never extended.
    time_limit_extended_at: datetime | None = None

    #: When the held command's process tree was last sampled, and when a sample
    #: last found it using CPU (`services/capacity/capacity_activity.py`). Null on a lease
    #: nothing samples, which says nothing about whether it is working.
    cpu_sampled_at: datetime | None = None
    cpu_active_at: datetime | None = None

    #: The highest reading any ONE SAMPLE of the held command's process tree
    #: took, with the interval and the number of readings it is a peak over.
    #: Named `observed_peak` and not `peak` because that is what it is: the
    #: sampler reads the tree once every `capacity_activity.SAMPLE_INTERVAL_
    #: SECONDS` (60), so a browser peaking between two readings is not measured
    #: and this number is below the true peak by an unknown amount. A figure
    #: presented as a bound that is an estimate is the dishonesty the whole
    #: ledger exists to avoid, so the field name carries the caveat rather than
    #: leaving it to whoever renders it. The BOUND is the reserved footprint.
    #: Null where nothing sampled this lease — not measured is not zero.
    observed_peak_memory_mb: int | None = None
    #: Always null from the per-minute sampler: `ps` reports no disk figure at
    #: all, per process or otherwise. Carried so a different instrument (a `du`
    #: over the lease's compose project, a different cost) can fill it without
    #: a schema change, and left null rather than filled with a number nobody
    #: measured.
    observed_peak_disk_mb: int | None = None
    observed_peak_sample_interval_seconds: float | None = None
    #: How many readings the peak is over. A reading the sampler could not take
    #: does not count, so this is not the number of attempts.
    observed_peak_sample_count: int = 0
    #: An agent run's process tree, measured in cpus over the last sampling window
    #: (`agent_overuse`); 0.0 where it was not measured.
    observed_cpus: float = Field(default=0.0, sa_column_kwargs={"server_default": "0"})

    #: How the held command ended, for a lease `capacity run` held: its exit
    #: status (128+N for signal N), and the host's free memory and load per cpu
    #: sampled as it ended. They are what decided a CAPACITY_KILLED end, kept
    #: so the board can say why a red was not counted. Null where no command ran
    #: under the lease, or the host could not be read.
    exit_code: int | None = None
    host_memory_available_pct: float | None = None
    host_load_per_cpu: float | None = None

    note: str = ""
    created_at: datetime = Field(default_factory=utcnow)


#: The command name a workspace's default push footprint is stored under. Not a
#: lefthook command name: lefthook keys are YAML map keys and `*` would have to
#: be quoted to be one.
DEFAULT_PUSH_COMMAND = "*"


class WorkspacePushFootprint(SQLModel, table=True):
    """What one pre-push command of one workspace reserves on the host ledger.

    Per command, not per repo: one instrumented pass (coverage, a race
    detector, leak detection) can multiply a suite's memory several times, and
    one number for the repo either starves the machine or gets the run killed.
    The row under `DEFAULT_PUSH_COMMAND` covers every command without its own.
    Read at push time by `loregarden capacity run --push-command`, so resizing
    needs no reinstall of the workspace's hooks.
    """

    __tablename__ = "workspace_push_footprints"
    __table_args__ = (UniqueConstraint("workspace_id", "command"),)

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    command: str = DEFAULT_PUSH_COMMAND
    footprint: DockerFootprint = Field(
        default=DockerFootprint.HEAVY,
        sa_column=str_enum_column(DockerFootprint, DockerFootprint.HEAVY),
    )
    #: The price, for `DockerFootprint.CUSTOM`; zero otherwise.
    cpus: float = 0.0
    memory_mb: int = 0
    #: An expensive instrument the command applies (`--cov`, `-race`,
    #: `--detectLeaks`), and the tests it is for and what it would catch there.
    #: All three or none: an instrument applied over a whole tier is a footprint
    #: decision, and the row has to say what it buys. `instrument_select` is the
    #: tests it runs over, as test paths relative to the runner's test root,
    #: space-separated; the wrapper hands it to the command, which runs those
    #: under the instrument and the rest without it.
    instrument: str = ""
    instrument_for: str = ""
    instrument_select: str = ""
    updated_at: datetime = Field(default_factory=utcnow)
