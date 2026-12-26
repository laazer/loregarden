"""The contention query costs what its window holds, not what the workspace has ever run.

R6 of the spec (artifact 32a1c530, A6.1-A6.6). `runs_writing_tree` answers
correctly today and `test_gate_tree_contention.py` pins that it does; this
module is about what the answer COSTS. At 79f6b83f3a the function selects every
non-queued run in the workspace as whole ORM objects, hands all of them to
`_trees_by_run` — one bound parameter each — and only then narrows to the
window in Python (`run_concurrency.py:186-191`). The gate calls it twice per
command now, so the cost is paid twice per command.

Four separate defects live in that one shape, and a fix for one is not a fix
for the others. Each gets its own test, because an implementation that pushes
the predicate into SQL without an index measured SLOWER in the filing that
became this requirement (431 ms against 12 ms), and one that adds the index
without bounding `_trees_by_run`'s parameter list still raises
`OperationalError` once a workspace passes SQLite's variable limit:

* the window is applied in SQL rather than after every row is loaded (A6.1),
* an index covers the predicate, asserted on the PLAN and never on elapsed time
  (A6.2), which on a shared machine would be a flake rather than a check,
* the index reaches a live database through a registered migration (A6.3) and
  not only through `SQLModel.metadata` where the test database gets it free,
* the worktree lookup binds the overlapping runs, not the run history (A6.4),
* only the four columns the function reads are selected (A6.5).

`_overlaps` must survive as a tested pure helper: A4.5's five window cases read
it through `runs_writing_tree` in `test_gate_tree_contention.py` and must pass
unchanged (A6.6), so pushing the predicate into SQL may not delete the function
those cases pin.
"""

from __future__ import annotations

import inspect
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from loregarden.db import versions
from loregarden.models.domain import AgentRun, RunStatus, Ticket, Workspace
from loregarden.models.domain.enums import utcnow
from loregarden.services.runs import run_concurrency
from loregarden.services.runs.run_concurrency import runs_writing_tree
from sqlalchemy import Connection, create_engine, event, text
from sqlmodel import Session
from tests.db_templates import copy_database

#: The only columns the function reads: the two it returns to the caller and the
#: two `_overlaps` judges the window on.
COLUMNS_READ = {"id", "run_code", "started_at", "finished_at"}

#: The window the gate asks about, in seconds before now.
WINDOW_SECONDS = 60

#: Runs seeded outside the window, to make "bounded by the window" measurable at
#: all. Small enough to keep this module well inside the per-test budget and far
#: more than the window holds, which is what A6.1 and A6.4 need.
HISTORY = 24


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session, tmp_path: Path) -> Workspace:
    workspace = Workspace(
        slug=f"cost-{uuid4().hex[:8]}", name="Cost", repo_path=str(tmp_path / "checkout")
    )
    db_session.add(workspace)
    db_session.commit()
    db_session.refresh(workspace)
    return workspace


def _ticket(db_session: Session, workspace: Workspace, number: int) -> Ticket:
    ticket = Ticket(
        workspace_id=workspace.id,
        external_id=f"cost-{number}-{uuid4().hex[:6]}",
        ticket_number=number,
        title="cost",
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    return ticket


def _run(
    db_session: Session,
    workspace: Workspace,
    ticket: Ticket,
    *,
    started: int,
    finished: int | None,
    status: RunStatus = RunStatus.SUCCEEDED,
) -> AgentRun:
    now = utcnow()
    run = AgentRun(
        run_code=f"run_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        status=status,
        started_at=now + timedelta(seconds=started),
        finished_at=None if finished is None else now + timedelta(seconds=finished),
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return run


@pytest.fixture(name="history")
def history_fixture(db_session: Session, workspace: Workspace) -> list[AgentRun]:
    """`HISTORY` finished runs, each on its OWN ticket, every one outside the window.

    Own tickets on purpose: `_trees_by_run` issues one lookup keyed by ticket
    and one keyed by run id, and a shared ticket would leave the first list at
    length one and hide half the defect A6.4 is about.
    """
    return [
        _run(
            db_session,
            workspace,
            _ticket(db_session, workspace, number),
            started=-(3600 + number),
            finished=-(1800 + number),
        )
        for number in range(1, HISTORY + 1)
    ]


def _window() -> tuple:
    now = utcnow()
    return now - timedelta(seconds=WINDOW_SECONDS), now


def _ask(db_session: Session, workspace: Workspace, repo_root: Path) -> list:
    since, until = _window()
    return runs_writing_tree(
        db_session,
        workspace_id=workspace.id,
        repo_root=repo_root,
        since=since,
        until=until,
    )


@contextmanager
def _statements(db_session: Session) -> Iterator[list[tuple[str, object]]]:
    """Every statement the block issues, as the driver receives it.

    Read at the cursor rather than at the ORM so the assertions are about the
    SQL that reaches SQLite — which is the only place "applied in SQL" and "one
    parameter per overlapping run" are observable at all.
    """
    seen: list[tuple[str, object]] = []
    bind = db_session.get_bind()

    def record(conn, cursor, statement, parameters, context, executemany) -> None:  # noqa: ANN001
        seen.append((statement, parameters))

    event.listen(bind, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(bind, "before_cursor_execute", record)


def _against(seen: list[tuple[str, object]], table: str) -> list[tuple[str, object]]:
    return [(sql, params) for sql, params in seen if f"FROM {table}" in sql]


def _selected_columns(sql: str, table: str) -> set[str]:
    """The bare column names in a SELECT's own select list."""
    select_list = sql[len("SELECT ") : sql.index(f"FROM {table}")]
    return {
        match.group(1)
        for match in re.finditer(rf"{table}\.([a-z_]+)", select_list.split(" FROM ")[0])
    }


def _index_columns(conn: sqlite3.Connection, index: str) -> tuple[str, ...]:
    return tuple(row[2] for row in conn.execute(f"PRAGMA index_info({index})"))


def _window_index_names(conn: sqlite3.Connection, table: str) -> list[str]:
    """Indexes on ``table`` whose leading columns are (workspace_id, started_at)."""
    return [
        name
        for (name,) in [(row[1],) for row in conn.execute(f"PRAGMA index_list({table})")]
        if _index_columns(conn, name)[:2] == ("workspace_id", "started_at")
    ]


# -- A6.1: the window narrows the rows before they are loaded -------------------------


def test_only_the_runs_whose_window_overlaps_the_gates_come_back(
    db_session, workspace, history, tmp_path
):
    """A6.1's behaviour half. The history is seeded and must not be in the answer."""
    ticket = _ticket(db_session, workspace, HISTORY + 1)
    overlapping = _run(
        db_session, workspace, ticket, started=-30, finished=None, status=RunStatus.RUNNING
    )

    found = _ask(db_session, workspace, tmp_path / "checkout")

    assert [row.id for row in found] == [overlapping.id]
    assert len(history) == HISTORY, "the history is what makes this assertion mean anything"


def test_the_window_is_applied_in_sql_and_not_after_every_row_is_loaded(
    db_session, workspace, history, tmp_path
):
    """A6.1's cost half, and the one a correct-but-unchanged implementation fails.

    Narrowing in Python returns the same rows, so the behaviour test above
    passes against the shape this requirement exists to remove. Only the SQL
    says which happened.
    """
    with _statements(db_session) as seen:
        _ask(db_session, workspace, tmp_path / "checkout")

    runs = _against(seen, "agent_runs")
    assert len(runs) == 1, f"one select over agent_runs, got {len(runs)}"
    sql = runs[0][0]
    assert re.search(r"agent_runs\.started_at\s*<=?", sql), (
        f"the until bound is not in the select: {sql}"
    )
    assert re.search(r"agent_runs\.finished_at\s*>=?", sql), (
        f"the since bound is not in the select: {sql}"
    )
    assert "finished_at IS NULL" in sql, "a run still in flight has no finished_at to compare"


# -- A6.5: only what the function reads ------------------------------------------------


def test_only_the_four_columns_the_function_reads_are_selected(
    db_session, workspace, history, tmp_path
):
    """A6.5. `agent_runs` carries 70-odd columns; the caller reads two of them."""
    with _statements(db_session) as seen:
        _ask(db_session, workspace, tmp_path / "checkout")

    sql = _against(seen, "agent_runs")[0][0]

    assert _selected_columns(sql, "agent_runs") == COLUMNS_READ


# -- A6.2: the plan, not the clock -----------------------------------------------------


def test_the_window_select_is_planned_over_an_index_covering_workspace_and_started_at(
    db_session, workspace, history, tmp_path
):
    """A6.2. The predicate alone measured SLOWER than the full scan it replaced.

    EXPLAIN QUERY PLAN over the statement the function actually issued, with its
    own parameters: a timing assertion on a shared machine is a flake, and the
    filing's own 431 ms measurement is why a number here would point the wrong
    way.
    """
    with _statements(db_session) as seen:
        _ask(db_session, workspace, tmp_path / "checkout")
    sql, params = _against(seen, "agent_runs")[0]
    raw = db_session.connection().connection

    plan = " ".join(
        str(row[-1]) for row in raw.cursor().execute(f"EXPLAIN QUERY PLAN {sql}", params)
    )

    assert "SCAN agent_runs" not in plan, f"the window select still scans the table: {plan}"
    used = re.findall(r"USING (?:COVERING )?INDEX (\w+)", plan)
    covering = set(used) & set(_window_index_names(raw, "agent_runs"))
    assert covering, f"no index covering (workspace_id, started_at) in the plan: {plan}"


def test_the_index_reaches_a_live_database_through_a_registered_migration(
    tmp_path, schema_template
):
    """A6.3. A declared index the test database gets from `create_all` for free.

    Every assertion above would pass on a branch that added `Index(...)` to the
    model and no migration, and the index would then exist on every fresh
    database and on none of the ones this control plane actually runs against.
    So: strip the index from a current schema and assert a REGISTERED migration
    puts it back, twice (the suite applies every migration twice).
    """
    database = tmp_path / "stripped.db"
    copy_database(schema_template, database)
    engine = create_engine(f"sqlite:///{database}")
    adders = [
        item
        for item in versions.REGISTRY.registered()
        if {"agent_runs", "started_at"}
        <= set(re.findall(r"[a-z_]+", inspect.getsource(item.migrate)))
        and "INDEX" in inspect.getsource(item.migrate).upper()
    ]
    assert adders, (
        "no registered migration creates an index on agent_runs (workspace_id, started_at)"
    )

    try:
        with engine.connect() as conn:
            for name in _window_index_names(conn.connection, "agent_runs"):
                conn.execute(text(f"DROP INDEX {name}"))
            conn.commit()
            assert not _window_index_names(conn.connection, "agent_runs"), "stripped"
            for item in adders:
                _apply_twice(conn, item.migrate)
            conn.commit()

            assert _window_index_names(conn.connection, "agent_runs"), (
                f"{[item.id for item in adders]} did not create the index"
            )
    finally:
        engine.dispose()


def _apply_twice(conn: Connection, migrate) -> None:  # noqa: ANN001
    """A migration runs against databases that already have its change; so does this."""
    migrate(conn)
    migrate(conn)


# -- A6.4: the parameter list follows the window ---------------------------------------


def test_the_worktree_lookup_binds_the_overlapping_runs_not_the_run_history(
    db_session, workspace, history, tmp_path
):
    """A6.4, the half that is a crash rather than a slowness.

    `_trees_by_run` binds one parameter per candidate. Fed the workspace's run
    history it raises `OperationalError` past SQLite's variable limit — which
    arrives silently, as a gate that can no longer compute any verdict.
    """
    ticket = _ticket(db_session, workspace, HISTORY + 2)
    _run(db_session, workspace, ticket, started=-30, finished=None, status=RunStatus.RUNNING)

    with _statements(db_session) as seen:
        _ask(db_session, workspace, tmp_path / "checkout")

    bound = [len(params) for _, params in _against(seen, "worktrees")]
    assert bound, "the worktree lookup was not issued at all"
    assert max(bound) < HISTORY, (
        f"the worktree lookup binds the workspace's run history, not the window: {bound}"
    )
    # One overlapping run: its ticket, its id, and the lookups' own state value.
    assert max(bound) <= 3, f"more parameters than the window holds: {bound}"


# -- A6.6: the pure helper the window cases are pinned on ------------------------------


def test_the_window_predicate_is_still_a_pure_helper_with_no_session(db_session, workspace):
    """A6.6. Pushing the predicate into SQL must not delete the function A4.5 reads.

    Named here rather than left to `test_gate_tree_contention.py` because those
    cases go through `runs_writing_tree`: a branch that deleted `_overlaps` and
    inlined it in the select would pass all five and still remove the helper
    this requirement says to keep.
    """
    overlaps = run_concurrency._overlaps
    now = utcnow()
    inside = AgentRun(
        run_code="run_inside",
        workspace_id=workspace.id,
        agent_id="a",
        started_at=now - timedelta(seconds=40),
        finished_at=now - timedelta(seconds=20),
    )

    assert "session" not in inspect.signature(overlaps).parameters
    assert overlaps(inside, since=now - timedelta(seconds=60), until=now) is True
    assert overlaps(inside, since=now - timedelta(seconds=10), until=now) is False


# -- The break pass: what the assertions above still let through -----------------------


def test_a_run_that_started_after_the_window_closed_is_not_contention(
    db_session, workspace, history, tmp_path
):
    """The half of the predicate no existing case covers.

    A4.5's five cases cover a run that finished before the window and one that
    started and finished inside it — none covers a run that started AFTER it.
    So a SQL predicate that keeps only `finished_at >= :since` and drops
    `started_at <= :until` passes every window case in
    `test_gate_tree_contention.py` and charges the gate with a run that began
    after its command was over.
    """
    ticket = _ticket(db_session, workspace, HISTORY + 3)
    later = _run(
        db_session, workspace, ticket, started=+120, finished=None, status=RunStatus.RUNNING
    )

    assert later.id not in [row.id for row in _ask(db_session, workspace, tmp_path / "checkout")]


def test_the_rows_it_returns_still_answer_to_the_two_fields_its_caller_reads(
    db_session, workspace, tmp_path
):
    """Narrowing the select changes what the caller holds, and the caller reads it.

    `gate_runner._writers_of` takes `run.run_code` off each row and nothing else
    (`gate_runner.py:613-623`), so a select narrowed to the wrong columns — or a
    return of raw tuples — breaks the gate with an AttributeError at the one
    moment the tree is contended, which is the moment nobody can reproduce.
    """
    ticket = _ticket(db_session, workspace, 1)
    run = _run(db_session, workspace, ticket, started=-30, finished=None, status=RunStatus.RUNNING)

    found = _ask(db_session, workspace, tmp_path / "checkout")

    assert [row.run_code for row in found] == [run.run_code]
    assert [row.id for row in found] == [run.id]


def test_the_boundaries_of_the_window_are_inside_it(db_session, workspace):
    """`_overlaps` at its two equalities, which an inequality flip silently moves.

    `started > until` and `finished < since` are the exclusions; a `>=`/`<=`
    slip at either end loses a run that overlapped the window by an instant, and
    every other case in the suite still passes.
    """
    overlaps = run_concurrency._overlaps
    now = utcnow()
    since, until = now - timedelta(seconds=WINDOW_SECONDS), now

    def run(started: int, finished: int | None) -> AgentRun:
        return AgentRun(
            run_code="run_edge",
            workspace_id=workspace.id,
            agent_id="a",
            started_at=now + timedelta(seconds=started),
            finished_at=None if finished is None else now + timedelta(seconds=finished),
        )

    assert overlaps(run(0, None), since=since, until=until) is True, "started as the window closed"
    assert overlaps(run(-600, -WINDOW_SECONDS), since=since, until=until) is True, (
        "finished as the window opened"
    )
    assert overlaps(run(1, None), since=since, until=until) is False
    assert overlaps(run(-600, -WINDOW_SECONDS - 1), since=since, until=until) is False


def test_a_queued_run_is_not_contention_however_the_window_is_applied(
    db_session, workspace, tmp_path
):
    """The status exclusion must survive the rewrite, and is easy to drop with it.

    A queued run has no supervising process, so it is writing nothing. Moving
    the window into the same `where` is where a hand loses the clause beside it.
    """
    ticket = _ticket(db_session, workspace, 2)
    _run(db_session, workspace, ticket, started=-30, finished=None, status=RunStatus.QUEUED)

    assert _ask(db_session, workspace, tmp_path / "checkout") == []


def test_the_window_select_is_issued_once_per_question(db_session, workspace, history, tmp_path):
    """An index and a narrow select buy nothing if the function asks N times.

    The gate calls this twice per command, and a per-candidate lookup would turn
    the Python-side filter into a query-per-row — a fix that reads as one.
    """
    ticket = _ticket(db_session, workspace, HISTORY + 4)
    _run(db_session, workspace, ticket, started=-30, finished=None, status=RunStatus.RUNNING)

    with _statements(db_session) as seen:
        _ask(db_session, workspace, tmp_path / "checkout")

    assert len(_against(seen, "agent_runs")) == 1
    assert len(_against(seen, "worktrees")) <= 2, "one lookup by ticket and one by run id"
