"""Run output files and idle symbol maps do not accumulate (lg-workflow-integrity-3070)."""

from __future__ import annotations

import os
import time
from datetime import timedelta
from pathlib import Path

import pytest
from loregarden.config import settings
from loregarden.models.domain import RunStatus
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.symbol_map_tables import SymbolMapPartition
from loregarden.services.invariant_registry import (
    IDLE_SYMBOL_MAP_PARTITIONS_RETIRE,
    SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES,
)
from loregarden.services.invariants import run_invariant
from loregarden.services.runs.run_output_files import RESUME_STEM_SUFFIX, run_file_stem
from loregarden.services.runs.run_output_sweep import (
    ENV_GRACE,
    ORPHAN_GRACE,
    REPAIR_BATCH,
    SETTLED_GRACE,
    stale_run_output_files,
)
from loregarden.services.symbol_map.idle_partitions import RETENTION, idle_partitions
from loregarden.testing.factories import make_agent_run, make_workspace
from sqlmodel import Session, select

EXTS = ("out", "err", "rc", "prompt")


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="log_dir")
def log_dir_fixture(tmp_path) -> Path:
    root = Path(settings.run_log_dir)
    root.mkdir(parents=True, exist_ok=True)
    assert tmp_path in root.parents, "conftest must keep run_log_dir inside the test's tmp_path"
    return root


def _age(path: Path, delta: timedelta) -> None:
    stamp = time.time() - delta.total_seconds()
    os.utime(path, (stamp, stamp))


def _files(root: Path, stem: str, exts=EXTS, *, age: timedelta = timedelta(0)) -> list[Path]:
    made = []
    for ext in exts:
        path = root / f"{stem}.{ext}"
        path.write_text("x")
        _age(path, age)
        made.append(path)
    return made


def _run(session, workspace, code: str, status: RunStatus, *, finished_ago: timedelta | None):
    finished = utcnow() - finished_ago if finished_ago is not None else None
    return make_agent_run(
        session, workspace_id=workspace.id, run_code=code, status=status, finished_at=finished
    )


# -- run output files --------------------------------------------------------------


def test_a_settled_runs_files_go_and_a_live_runs_stay(session, log_dir):
    workspace = make_workspace(session)
    old = SETTLED_GRACE + timedelta(minutes=5)
    settled = {
        status: _run(session, workspace, f"run_{n:06x}", status, finished_ago=old)
        for n, status in enumerate((RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED))
    }
    just_settled = _run(
        session, workspace, "run_aaaaaa", RunStatus.SUCCEEDED, finished_ago=timedelta(0)
    )
    live = {
        # A stale finished_at too, so only the status keeps these files.
        status: _run(session, workspace, f"run_b{n:05x}", status, finished_ago=old)
        for n, status in enumerate(
            (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.AWAITING_PERMISSION)
        )
    }
    gone = [p for r in settled.values() for p in _files(log_dir, run_file_stem(r.run_code, r.id))]
    kept = [
        p
        for r in (*live.values(), just_settled)
        for p in _files(log_dir, run_file_stem(r.run_code, r.id), age=timedelta(days=30))
    ]
    other = log_dir / "session-prompts"
    other.mkdir()
    (log_dir / "notes.txt").write_text("operator's own file")

    check = run_invariant(session, SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES)

    assert (check.found, check.repaired) == (len(gone), len(gone))
    assert not [p for p in gone if p.exists()]
    assert all(p.exists() for p in kept)
    assert other.is_dir() and (log_dir / "notes.txt").exists()
    assert stale_run_output_files(session) == []


def test_an_old_env_goes_whatever_its_run(session, log_dir):
    workspace = make_workspace(session)
    running = _run(session, workspace, "run_cccccc", RunStatus.RUNNING, finished_ago=None)
    stem = run_file_stem(running.run_code, running.id)
    (stale_env,) = _files(log_dir, stem, ("env",), age=ENV_GRACE + timedelta(minutes=1))
    fresh = _files(log_dir, "run_dddddd-12345678", ("env",))
    out = _files(log_dir, stem, ("out",), age=timedelta(days=30))

    run_invariant(session, SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES)

    assert not stale_env.exists()
    assert all(p.exists() for p in fresh + out)


def test_a_stem_no_run_names_goes_only_after_the_orphan_grace(session, log_dir):
    old = _files(log_dir, "run_eeeeee-87654321", age=ORPHAN_GRACE + timedelta(hours=1))
    recent = _files(log_dir, "run_ffffff-87654321", age=ORPHAN_GRACE - timedelta(hours=1))

    run_invariant(session, SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES)

    assert not [p for p in old if p.exists()]
    assert all(p.exists() for p in recent)


def test_a_run_code_of_any_shape_is_swept_by_its_row(session, log_dir):
    """`run_code` is whatever a caller chose; `run_precedence` left 216 stems on live."""
    workspace = make_workspace(session)
    old = SETTLED_GRACE + timedelta(minutes=5)
    settled = _run(session, workspace, "run_precedence", RunStatus.SUCCEEDED, finished_ago=old)
    live = _run(session, workspace, "run_live-one", RunStatus.RUNNING, finished_ago=old)
    gone = _files(log_dir, run_file_stem(settled.run_code, settled.id))
    (old_env,) = _files(log_dir, run_file_stem(live.run_code, live.id), ("env",), age=ENV_GRACE * 2)
    kept = _files(log_dir, run_file_stem(live.run_code, live.id), age=timedelta(days=30))
    orphan = _files(log_dir, "run_precedence-7ea05e9d", ("env", *EXTS), age=ORPHAN_GRACE * 2)

    run_invariant(session, SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES)

    assert not [p for p in (*gone, old_env, *orphan) if p.exists()]
    assert all(p.exists() for p in kept)


def test_a_resume_turns_files_follow_the_run_it_resumed(session, log_dir):
    workspace = make_workspace(session)
    old = SETTLED_GRACE + timedelta(minutes=5)
    settled = _run(session, workspace, "run_abc123", RunStatus.SUCCEEDED, finished_ago=old)
    live = _run(session, workspace, "run_def456", RunStatus.RUNNING, finished_ago=old)
    # Fresh files: only the owning run's row can decide them, not the orphan grace.
    gone = _files(log_dir, run_file_stem(f"{settled.run_code}{RESUME_STEM_SUFFIX}", settled.id))
    kept = _files(log_dir, run_file_stem(f"{live.run_code}{RESUME_STEM_SUFFIX}", live.id))

    run_invariant(session, SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES)

    assert not [p for p in gone if p.exists()]
    assert all(p.exists() for p in kept)


def test_a_pass_removes_at_most_one_batch(session, log_dir, monkeypatch):
    monkeypatch.setattr("loregarden.services.runs.run_output_sweep.REPAIR_BATCH", 3)
    _files(log_dir, "run_111111-87654321", age=ORPHAN_GRACE * 2)
    _files(log_dir, "run_222222-87654321", age=ORPHAN_GRACE * 2)

    first = run_invariant(session, SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES)
    second = run_invariant(session, SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES)

    assert (first.found, first.repaired) == (8, 3)
    assert (second.found, second.repaired) == (5, 3)
    assert REPAIR_BATCH > 3


def test_a_row_that_appears_after_detection_keeps_its_files(session, log_dir):
    workspace = make_workspace(session)
    paths = _files(log_dir, "run_333333-87654321", age=ORPHAN_GRACE * 2)
    violations = stale_run_output_files(session)
    make_agent_run(
        session,
        workspace_id=workspace.id,
        run_id="87654321-0000-4000-8000-000000000000",
        run_code="run_333333",
        status=RunStatus.RUNNING,
    )

    repaired = SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES.repair(session, violations)

    assert repaired == 0
    assert all(p.exists() for p in paths)


def test_the_suite_writes_nothing_into_the_configured_run_log_dir(tmp_path):
    assert tmp_path in Path(settings.run_log_dir).parents


# -- idle symbol maps --------------------------------------------------------------


def _partition(session, workspace_id: str, name: str, *, age: timedelta) -> SymbolMapPartition:
    row = SymbolMapPartition(
        workspace_id=workspace_id,
        checkout_identity=name,
        checkout_root=f"/checkouts/{name}",
        head_sha="0" * 40,
        built_at=utcnow() - age,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def test_idle_partitions_retire_and_each_workspaces_newest_stays(session):
    one = make_workspace(session, slug="one")
    two = make_workspace(session, slug="two")
    idle = RETENTION + timedelta(hours=1)
    fresh = _partition(session, one.id, "fresh", age=timedelta(hours=1))
    stale_a = _partition(session, one.id, "stale-a", age=idle)
    stale_b = _partition(session, one.id, "stale-b", age=idle * 2)
    only_stale = _partition(session, two.id, "only", age=idle * 3)
    lone_older = _partition(session, two.id, "older", age=idle * 4)

    check = run_invariant(session, IDLE_SYMBOL_MAP_PARTITIONS_RETIRE)

    remaining = {row.checkout_identity for row in session.exec(select(SymbolMapPartition))}
    assert remaining == {fresh.checkout_identity, only_stale.checkout_identity}
    assert (check.found, check.repaired) == (3, 3)
    assert {stale_a.id, stale_b.id, lone_older.id}.isdisjoint(
        {row.id for row in session.exec(select(SymbolMapPartition))}
    )
    assert idle_partitions(session) == []


def test_a_partition_mid_refresh_is_not_idle(session):
    workspace = make_workspace(session)
    _partition(session, workspace.id, "newest", age=timedelta(0))
    busy = _partition(session, workspace.id, "busy", age=RETENTION * 2)
    busy.refresh_started_at = utcnow()
    session.add(busy)
    session.commit()

    assert idle_partitions(session) == []


def test_a_partition_refreshed_after_detection_is_kept(session):
    workspace = make_workspace(session)
    _partition(session, workspace.id, "newest", age=timedelta(0))
    stale = _partition(session, workspace.id, "stale", age=RETENTION * 2)
    violations = idle_partitions(session)
    stale.built_at = utcnow()
    session.add(stale)
    session.commit()

    assert IDLE_SYMBOL_MAP_PARTITIONS_RETIRE.repair(session, violations) == 0
    assert session.get(SymbolMapPartition, stale.id) is not None
