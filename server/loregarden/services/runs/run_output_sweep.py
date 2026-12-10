"""Removing a detached run's output files once nothing can need them (lg-workflow-integrity-3070).

`run_resupervise._delete_output_files` deletes a run's `.out`/`.err`/`.rc`/
`.prompt`/`.env` only when a reattaching server settles it. A run settled on the
live path (`print_mode.run_print_mode` returns stdout and the caller commits it)
left them forever. On 2026-12-07 `data/run-logs` held 121,953 files, 6.2 GB:
4,741 settled runs' `.out` (6.3 GB, the same transcripts `agent_runs.stdout`
holds), 35,376 stems no run row names (fake-agent output from tests that did not
isolate `run_log_dir`), and 199 `.env` files, which carry the host's API tokens.

The files cannot be deleted on the live path itself: the transcript is returned
to a caller that has not committed it yet, and a server dying in between would
leave a reattaching one nothing to read. So they go here, once the run's row is
settled, which is the moment `_delete_output_files` already uses.

What is removed, per file:

- any `.env` older than `ENV_GRACE`, whatever its run: a pane deletes its own
  within milliseconds of the spawn, so an old one is a leak of tokens;
- every file of a run whose row is settled (succeeded, failed, cancelled) and
  finished more than `SETTLED_GRACE` ago;
- every file of a stem no row names, older than `ORPHAN_GRACE`.

A run file is `<run_code>-<id8>.<ext>`, and `run_code` is any string a caller
chose (`run_precedence` in a test), not only `run_<hex>`; a stem ending in
`RESUME_STEM_SUFFIX` belongs to the run it resumed. A run that is queued,
running or awaiting permission is never touched, and neither is a file whose
name is not a run file (`session-prompts/`, anything else an operator put
there).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from loregarden.config import settings
from loregarden.models.domain import AgentRun, InvariantReentry, RunStatus
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.runs.run_output_files import RESUME_STEM_SUFFIX, run_file_stem
from sqlalchemy import select
from sqlmodel import Session, col

logger = logging.getLogger(__name__)

#: How long a settled run's files outlive its settlement. A margin, not a
#: correctness bound: the row already holds the transcript when it settles.
SETTLED_GRACE = timedelta(minutes=10)
#: How long a stem no run names is kept: a row is written before the spawn, so
#: a real run is never row-less for long, but a run deleted with its ticket is.
ORPHAN_GRACE = timedelta(days=7)
#: How long a `.env` may exist. The pane removes it before `exec`.
ENV_GRACE = timedelta(hours=1)
#: Files removed per reconcile pass, so the first pass over a large backlog
#: does not hold the reconcile loop for minutes.
REPAIR_BATCH = 5_000

_RUN_FILE = re.compile(r"^(?P<code>run_.+?)-(?P<id8>[0-9a-f]{8})\.(?P<ext>out|err|rc|prompt|env)$")
_LOOKUP_CHUNK = 500


@dataclass(frozen=True)
class _RunFile:
    path: Path
    stem: str
    run_code: str
    ext: str
    modified: datetime


def _owner(path: Path, modified: datetime) -> _RunFile | None:
    """The run file at `path`, keyed by the run that owns it, or None."""
    match = _RUN_FILE.match(path.name)
    if match is None:
        return None
    code = match["code"].removesuffix(RESUME_STEM_SUFFIX)
    return _RunFile(path, f"{code}-{match['id8']}", code, match["ext"], modified)


def _run_files(root: Path) -> list[_RunFile]:
    found: list[_RunFile] = []
    with os.scandir(root) as entries:
        for entry in entries:
            if _RUN_FILE.match(entry.name) is None or not entry.is_file(follow_symlinks=False):
                continue
            modified = datetime.fromtimestamp(entry.stat(follow_symlinks=False).st_mtime, tz=UTC)
            file = _owner(Path(entry.path), modified)
            if file is not None:
                found.append(file)
    return found


@dataclass(frozen=True)
class _RunState:
    ticket_id: str | None
    status: RunStatus
    finished_at: datetime | None


def _runs_by_stem(session: Session, run_codes: Iterable[str]) -> dict[str, _RunState]:
    codes = sorted(set(run_codes))
    states: dict[str, _RunState] = {}
    for start in range(0, len(codes), _LOOKUP_CHUNK):
        rows = session.execute(
            select(
                col(AgentRun.id),
                col(AgentRun.run_code),
                col(AgentRun.ticket_id),
                col(AgentRun.status),
                col(AgentRun.finished_at),
            ).where(col(AgentRun.run_code).in_(codes[start : start + _LOOKUP_CHUNK]))
        ).all()
        for run_id, run_code, ticket_id, status, finished_at in rows:
            finished = finished_at.replace(tzinfo=UTC) if finished_at is not None else None
            states[run_file_stem(run_code, run_id)] = _RunState(ticket_id, status, finished)
    return states


def _removable(file: _RunFile, state: _RunState | None, now: datetime) -> str | None:
    """Why this file may go, or None to keep it."""
    if file.ext == "env" and now - file.modified > ENV_GRACE:
        return "a .env older than an hour (it carries API tokens)"
    if state is None:
        if now - file.modified > ORPHAN_GRACE:
            return "no agent run names this file and it is over a week old"
        return None
    if state.status not in TERMINAL_RUN_STATUSES or state.finished_at is None:
        return None
    if now - state.finished_at > SETTLED_GRACE:
        return f"its run settled {state.status.value} at {state.finished_at:%Y-%m-%d %H:%M} UTC"
    return None


def stale_run_output_files(session: Session) -> list[Violation]:
    """Files in `run_log_dir` no run can still need."""
    root = Path(settings.run_log_dir)
    if not root.is_dir():
        return []
    files = _run_files(root)
    states = _runs_by_stem(session, (f.run_code for f in files))
    now = utcnow()
    found: list[Violation] = []
    for file in files:
        state = states.get(file.stem)
        reason = _removable(file, state, now)
        if reason is None:
            continue
        found.append(
            Violation(
                subject_id=str(file.path),
                ticket_id=state.ticket_id if state is not None else None,
                entered_at=state.finished_at
                if state is not None and state.finished_at
                else file.modified,
                detail=f"{file.path.name}: {reason}",
            )
        )
    return found


def remove_stale_run_output_files(session: Session, violations: Sequence[Violation]) -> int:
    """Delete up to `REPAIR_BATCH` of them, re-judging each against the run's row."""
    batch = violations[:REPAIR_BATCH]
    root = Path(settings.run_log_dir)
    paths = [Path(v.subject_id) for v in batch]
    files: list[_RunFile] = []
    for path in paths:
        if path.parent != root or _RUN_FILE.match(path.name) is None:
            continue
        try:
            modified = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
        except FileNotFoundError:  # silent-ok: already gone is the state this repair wants
            continue
        file = _owner(path, modified)
        if file is not None:
            files.append(file)
    states = _runs_by_stem(session, (f.run_code for f in files))
    now = utcnow()
    removed = 0
    for file in files:
        path = file.path
        # Re-judged, not trusted from detection: a row may have appeared since.
        if _removable(file, states.get(file.stem), now) is None:
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not delete stale run output file %s", path, exc_info=True)
            continue
        removed += 1
    return removed


SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES = Invariant(
    name="settled_runs_leave_no_output_files",
    ticket="lg-workflow-integrity-3070",
    statement=(
        "run_log_dir holds no file of a settled run, no .env older than an hour, "
        "and no week-old file that no run names"
    ),
    detect=stale_run_output_files,
    repair=remove_stale_run_output_files,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 8),
    expected_because=(
        "the live path returns a run's transcript to a caller that has not "
        "committed it yet, so its files can only go once the row has settled; "
        "this sweep is where they go"
    ),
)
