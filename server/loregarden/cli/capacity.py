"""`loregarden capacity run` — run a command while holding machine capacity.

    loregarden capacity run --footprint heavy --label "pre-push server-tests" -- pytest -n 4
    loregarden capacity run --cpus 2 --memory-mb 4096 --label build -- make

Waits in line when the machine is full, renews while the command runs, and
releases when it exits. The command's exit status is this command's. A
failure to get capacity exits *before* the command starts; `--started-file`
is touched just before it does, so a wrapper can tell the two apart without
reserving an exit code the command might also use. Before the command starts,
the code says which failure it was: `EXIT_QUEUE_STALLED` (75) for a line that
stopped moving, 1 for a ledger that could not be used. See
`services/capacity/capacity_run.py`.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from loregarden.cli.errors import UsageError
from loregarden.db import session as db_session
from loregarden.mcp.caller import RUN_ID_ENV
from loregarden.models.domain import CapacityClass, CapacityPool, DockerFootprint, Workspace
from loregarden.services.capacity.capacity_children import agent_run_lease_id
from loregarden.services.capacity.capacity_environment import (
    CALLER_CWD_ENV,
    INSTRUMENT_SELECT_ENV,
    LEASE_ENV,
    instrument_environment,
)
from loregarden.services.capacity.capacity_run import (
    DEFAULT_STALL_SECONDS,
    CapacityQueueStalled,
    CapacityRequest,
    run_holding,
)
from loregarden.services.capacity.docker_capacity import CLASS_WEIGHTS
from loregarden.services.capacity.expected_time import parse_duration
from loregarden.services.push_footprint import PushFootprintError, resolve_push_footprint
from sqlmodel import Session, select

#: Still queued when the line stopped moving — not a ledger failure. EX_TEMPFAIL
#: from sysexits.h; only meaningful when `--started-file` was not touched, since
#: after that every exit code is the command's. capacity-run.sh reads it.
EXIT_QUEUE_STALLED = 75


def _report(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def _workspace_id(slug: str | None) -> str | None:
    if not slug:
        return None
    with Session(db_session.engine) as session:
        workspace = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if workspace is None:
        raise UsageError(f"no workspace with slug {slug!r}")
    return workspace.id


def _caller_cwd() -> Path:
    raw = os.environ.get(CALLER_CWD_ENV)
    if not raw:
        return Path.cwd()
    caller = Path(raw)
    if not caller.is_dir():
        raise UsageError(f"${CALLER_CWD_ENV} is not a directory: {raw}")
    return caller


def _size(args: argparse.Namespace) -> tuple[DockerFootprint, float, int, dict[str, str]]:
    """The claim's size: the flags, or the workspace's recorded push footprint.

    The last item is what the held command is told about its recorded instrument.
    """
    if not args.push_command:
        footprint = DockerFootprint(args.footprint) if args.footprint else DockerFootprint.CUSTOM
        return footprint, args.cpus, args.memory_mb, {}
    with Session(db_session.engine) as session:
        try:
            resolved = resolve_push_footprint(session, args.workspace, args.push_command)
        except PushFootprintError as exc:
            raise UsageError(str(exc)) from exc
    _report(f"capacity: footprint {resolved.footprint.value} from {resolved.source}")
    if resolved.instrument:
        _report(f"capacity:   instrument {resolved.instrument}, for {resolved.instrument_for}")
        if resolved.instrument_select:
            _report(
                f"capacity:   over {resolved.instrument_select} "
                f"(${INSTRUMENT_SELECT_ENV}; the rest runs without it)"
            )
        else:
            _report(
                "capacity:   no instrument_select recorded, so the command applies it where its "
                "script does; record one with loregarden_set_push_footprint"
            )
    environment = instrument_environment(resolved.instrument, resolved.instrument_select)
    return resolved.footprint, resolved.cpus, resolved.memory_mb, environment


def _parent(named: str) -> tuple[str | None, bool]:
    """The lease to nest under, and whether it was found rather than named.

    Named (`--parent-lease` or `$LOREGARDEN_CAPACITY_LEASE_ID`) wins. Otherwise a
    command started from inside a supervised agent run nests under that run's
    host lease: an agent's shell carries its run id but not its lease id, and a
    wrapped suite that queued top-level sat behind its own run and never moved.
    """
    if named:
        return named, False
    run_id = os.environ.get(RUN_ID_ENV, "")
    if not run_id:
        return None, False
    with Session(db_session.engine) as session:
        lease_id = agent_run_lease_id(session, run_id)
    if lease_id is None:
        _report(
            f"capacity: agent run {run_id} holds no host lease to nest under; "
            "joining the ordinary line."
        )
        return None, False
    _report(f"capacity: nesting under agent run {run_id}'s lease {lease_id}.")
    return lease_id, True


def _expected_seconds(text: str) -> int:
    try:
        return parse_duration(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _run(args: argparse.Namespace) -> str:
    command = args.held_command[1:] if args.held_command[:1] == ["--"] else args.held_command
    if not command:
        raise UsageError("give the command to run after `--`")
    if args.push_command:
        if not args.workspace:
            raise UsageError("--push-command needs --workspace: footprints are per workspace")
        if args.footprint or args.cpus or args.memory_mb:
            raise UsageError(
                "--push-command reads the footprint from the database; drop --footprint/--cpus/"
                "--memory-mb, or drop --push-command"
            )
    elif not args.footprint and not (args.cpus and args.memory_mb):
        raise UsageError("pass --footprint, or both --cpus and --memory-mb")
    capacity_class = CapacityClass(args.capacity_class)
    if capacity_class is CapacityClass.SWEEP and not args.repo:
        raise UsageError("--class sweep needs --repo: the limit is one sweep per repository")
    if args.run_timeout is not None and args.run_timeout <= 0:
        raise UsageError("--run-timeout must be above 0 seconds")
    if args.priority is not None and not args.priority.strip():
        raise UsageError(
            "--priority needs a reason; it is kept on the lease and shown on the board"
        )

    cwd = _caller_cwd()
    db_session.open_db(_report)
    footprint, cpus, memory_mb, instrument_env = _size(args)
    parent_lease_id, parent_derived = _parent(args.parent_lease)
    request = CapacityRequest(
        label=args.label,
        pool=CapacityPool(args.pool),
        footprint=footprint,
        cpus=cpus,
        memory_mb=memory_mb,
        stall_seconds=args.stall_timeout,
        ttl_seconds=args.ttl,
        expected_seconds=args.expect,
        workspace_id=_workspace_id(args.workspace),
        parent_lease_id=parent_lease_id,
        parent_derived=parent_derived,
        capacity_class=capacity_class,
        repo_key=args.repo or "",
        priority_reason=args.priority or "",
    )
    try:
        code = run_holding(
            lambda: Session(db_session.engine),
            request,
            command,
            report=_report,
            started_file=cwd / args.started_file if args.started_file else None,
            cwd=cwd,
            run_timeout=args.run_timeout,
            environ={**os.environ, **instrument_env},
        )
    except CapacityQueueStalled as stalled:
        _report(f"capacity: {stalled}")
        raise SystemExit(EXIT_QUEUE_STALLED) from stalled
    # The command's status, not EXIT_OK/EXIT_ERROR: a wrapper must see exactly
    # what the held command returned.
    raise SystemExit(code)


def register(sub: argparse._SubParsersAction) -> None:
    """Add `capacity run` to the root CLI's `capacity` group."""
    run = sub.add_parser("run", help="Run a command while holding machine capacity.")
    run.add_argument("--label", required=True, help="What is running, as the board shows it.")
    run.add_argument(
        "--footprint",
        choices=[footprint.value for footprint in CLASS_WEIGHTS],
        help="A named size; see services/capacity/docker_capacity.CLASS_WEIGHTS.",
    )
    run.add_argument("--cpus", type=float, default=0.0, help="Explicit cpus (with --memory-mb).")
    run.add_argument("--memory-mb", type=int, default=0, help="Explicit memory (with --cpus).")
    run.add_argument(
        "--pool",
        choices=[pool.value for pool in CapacityPool],
        default=CapacityPool.HOST.value,
        help="host (default) for processes; docker for containers, also charged to host.",
    )
    run.add_argument("--workspace", help="Workspace slug the work belongs to.")
    run.add_argument(
        "--push-command",
        help=(
            "A pre-push command of --workspace: reserve the footprint recorded for it "
            "(services/push_footprint.py) instead of --footprint. Read at run time."
        ),
    )
    run.add_argument(
        "--class",
        dest="capacity_class",
        choices=[kind.value for kind in CapacityClass],
        default=CapacityClass.ORDINARY.value,
        help=(
            "sweep for a timing or mutation sweep: at most one per repository holds "
            "at a time. Pushes and landings are ordinary (default) and never wait on it."
        ),
    )
    run.add_argument(
        "--repo",
        help="The repository's git common directory; required with --class sweep.",
    )
    run.add_argument(
        "--stall-timeout",
        # The old name, still accepted: a worktree's wrapper calls the PRIMARY
        # checkout's CLI, so older wrappers keep passing it after this lands.
        "--max-wait",
        dest="stall_timeout",
        type=float,
        default=DEFAULT_STALL_SECONDS,
        help=(
            "Give up the place in line when nothing ahead has finished or been seen "
            f"working for this many seconds (default {DEFAULT_STALL_SECONDS:.0f}). "
            "Time in a moving line never counts."
        ),
    )
    run.add_argument(
        "--parent-lease",
        default=os.environ.get(LEASE_ENV, ""),
        help=(
            "Nest under this lease: draw on its grant, never queue. Defaults to "
            f"${LEASE_ENV}, so a capacity run inside another nests automatically."
        ),
    )
    run.add_argument(
        "--priority",
        metavar="REASON",
        help=(
            "Join the line ahead of every normal waiter (behind earlier priority ones), "
            "for this reason. Never preempts a holder. The reason is shown on the board."
        ),
    )
    run.add_argument(
        "--expect",
        type=_expected_seconds,
        metavar="TIME",
        help=(
            "How long the command should take once it starts: 45m, 1h30m or seconds. The board "
            "marks it when it runs longer; nothing is stopped. Defaults to the longest of the "
            "recent runs of the same --label."
        ),
    )
    run.add_argument("--ttl", type=int, help="Lease TTL in seconds; renewed every third of it.")
    run.add_argument(
        "--run-timeout",
        type=float,
        help=(
            "Stop the command after it has run this many seconds (SIGTERM, then SIGKILL), "
            "exiting 124. Counted from the grant: time in line never counts. A hook's own "
            "timeout would count the wait, which is why the workspace installer moves it here."
        ),
    )
    run.add_argument("--started-file", help="Touched just before the command starts.")
    run.add_argument(
        "held_command",
        metavar="command",
        nargs=argparse.REMAINDER,
        help="After `--`: the command to run.",
    )
    run.set_defaults(run=_run)
