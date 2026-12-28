"""The queue analytics endpoints (`api/analytics.py`), over real runs."""

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from loregarden.api.analytics import _build_metrics
from loregarden.models.domain import AgentRun, RunStatus, Ticket, WorkItemType, Workspace
from loregarden.models.domain.enums import utcnow
from sqlmodel import Session

GLOBAL = "/api/parallel/analytics"


@pytest.fixture
def workspace(db_session: Session) -> Workspace:
    ws = Workspace(slug="analytics", name="Analytics")
    db_session.add(ws)
    db_session.commit()
    return ws


def _ticket(session: Session, ws: Workspace, work_item_type: WorkItemType, number: int) -> Ticket:
    ticket = Ticket(
        workspace_id=ws.id,
        external_id=f"an-{number}",
        ticket_number=number,
        title=f"Ticket {number}",
        work_item_type=work_item_type,
    )
    session.add(ticket)
    session.commit()
    return ticket


def _run(
    session: Session,
    ticket: Ticket,
    *,
    seconds: float | None = 60,
    status: RunStatus = RunStatus.SUCCEEDED,
    days_ago: float = 1,
    finished: bool = True,
) -> None:
    end = utcnow() - timedelta(days=days_ago)
    started: datetime | None = end - timedelta(seconds=seconds) if seconds is not None else None
    session.add(
        AgentRun(
            run_code=f"run_{uuid4().hex[:8]}",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="planner",
            stage_key="plan",
            status=status,
            started_at=started,
            finished_at=end if finished else None,
        )
    )
    session.commit()


def _get(client: TestClient, ws: Workspace, range: str = "7d") -> list[dict]:
    res = client.get(f"/api/parallel/workspace/{ws.id}/analytics", params={"range": range})
    assert res.status_code == 200
    body = res.json()
    assert (body["workspace_id"], body["range"]) == (ws.id, range)
    return body["metrics"]


def test_runs_are_grouped_by_ticket_type_most_frequent_first(client, db_session, workspace):
    feature = _ticket(db_session, workspace, WorkItemType.FEATURE, 1)
    bug = _ticket(db_session, workspace, WorkItemType.BUG, 2)
    _run(db_session, feature)
    _run(db_session, bug)
    _run(db_session, bug)

    metrics = _get(client, workspace)

    assert [(m["ticket_type"], m["count"]) for m in metrics] == [("bug", 2), ("feature", 1)]


def test_durations_come_from_start_to_finish(client, db_session, workspace):
    ticket = _ticket(db_session, workspace, WorkItemType.BUG, 1)
    for seconds in (10, 20, 60):
        _run(db_session, ticket, seconds=seconds)

    (bug,) = _get(client, workspace)

    assert bug["min_duration_seconds"] == 10
    assert bug["avg_duration_seconds"] == 30
    assert bug["max_duration_seconds"] == 60


def test_a_run_that_never_started_is_counted_but_has_no_duration(client, db_session, workspace):
    """It used to count as zero seconds, so one failed start made the minimum 0
    and pulled the average down."""
    ticket = _ticket(db_session, workspace, WorkItemType.BUG, 1)
    _run(db_session, ticket, seconds=40)
    _run(db_session, ticket, seconds=None, status=RunStatus.FAILED)

    (bug,) = _get(client, workspace)

    assert bug["count"] == 2
    assert bug["success_rate"] == 0.5
    assert bug["min_duration_seconds"] == 40
    assert bug["avg_duration_seconds"] == 40


def test_the_recent_rate_covers_seven_days_whatever_the_range(client, db_session, workspace):
    ticket = _ticket(db_session, workspace, WorkItemType.BUG, 1)
    _run(db_session, ticket, days_ago=1, status=RunStatus.FAILED)
    _run(db_session, ticket, days_ago=6, status=RunStatus.SUCCEEDED)
    for _ in range(2):
        _run(db_session, ticket, days_ago=20, status=RunStatus.SUCCEEDED)

    (bug,) = _get(client, workspace, "30d")

    assert (bug["count"], bug["success_rate"]) == (4, 0.75)
    assert (bug["last_7_days_count"], bug["last_7_days_success_rate"]) == (2, 0.5)


@pytest.mark.parametrize(("range", "count"), [("7d", 1), ("30d", 2), ("90d", 3)])
def test_the_range_bounds_which_runs_count(client, db_session, workspace, range, count):
    ticket = _ticket(db_session, workspace, WorkItemType.BUG, 1)
    for days_ago in (3, 20, 60, 120):
        _run(db_session, ticket, days_ago=days_ago)

    (bug,) = _get(client, workspace, range)

    assert bug["count"] == count


def test_an_unfinished_run_is_not_counted(client, db_session, workspace):
    ticket = _ticket(db_session, workspace, WorkItemType.BUG, 1)
    _run(db_session, ticket, finished=False, status=RunStatus.RUNNING)

    assert _get(client, workspace) == []


def test_a_workspace_sees_only_its_own_runs_and_global_sees_all(client, db_session, workspace):
    other = Workspace(slug="analytics-other", name="Other")
    db_session.add(other)
    db_session.commit()
    _run(db_session, _ticket(db_session, workspace, WorkItemType.BUG, 1))
    _run(db_session, _ticket(db_session, other, WorkItemType.BUG, 2))

    (mine,) = _get(client, workspace)
    assert mine["count"] == 1
    everywhere = client.get(GLOBAL).json()
    assert everywhere["workspace_id"] == ""
    assert sum(m["count"] for m in everywhere["metrics"] if m["ticket_type"] == "bug") == 2


@pytest.mark.parametrize("url", [GLOBAL, "/api/parallel/workspace/any/analytics"])
def test_an_unknown_range_is_refused(client, url):
    assert client.get(url, params={"range": "1y"}).status_code == 422


# --------------------------------------------------------------------------
# lg-code-knowledge-1335
#
# AC2: a rate over a zero denominator is not-applicable, and every derived
# total is computed in the expression that labels it.
# AC4: a ticket with no work type is distinguishable from a real one by type,
# not by the spelling "unknown".
# --------------------------------------------------------------------------


def test_a_type_with_runs_in_the_window_and_none_this_week_has_no_recent_rate(
    client, db_session, workspace
):
    """AC2. `last_7_days_success_rate` is None, not 0.

    This is live `task` today: 601 runs at 30d with 0 in the last 7. The old
    `else 0` made the client grade it 'poor' and print "⚠️ Success rate needs
    attention" for runs that never happened.
    """
    ticket = _ticket(db_session, workspace, WorkItemType.TASK, 1)
    _run(db_session, ticket, days_ago=20, status=RunStatus.SUCCEEDED)
    _run(db_session, ticket, days_ago=25, status=RunStatus.FAILED)

    (task,) = _get(client, workspace, "30d")

    assert task["count"] == 2
    assert task["last_7_days_count"] == 0
    assert task["last_7_days_success_rate"] is None
    # The window's own rate is a measured number and must not go None with it:
    # a mutant that returned None for both would pass the assertion above.
    assert task["success_rate"] == 0.5


def test_a_zero_count_rate_is_absent_rather_than_falsy(client, db_session, workspace):
    """Kills the mutant that reports 0 and relies on the client's truthiness.

    `0` and `None` are both falsy in Python and both falsy in JS, so a test
    written as `assert not metric["last_7_days_success_rate"]` would pass
    against the defect this criterion exists to fix. Asserted by identity.
    """
    ticket = _ticket(db_session, workspace, WorkItemType.BUG, 1)
    _run(db_session, ticket, days_ago=30, status=RunStatus.FAILED)

    (bug,) = _get(client, workspace, "90d")

    recent = bug["last_7_days_success_rate"]
    assert recent is None
    assert recent != 0
    assert recent != 0.0


def test_each_metric_reports_how_many_runs_failed_rather_than_leaving_it_derivable(
    client, db_session, workspace
):
    """AC2's second clause. `failures == count - successes`, for both windows.

    Today the payload carries `count` and a rate rounded to four places, so
    "how many failed" is only reconstructable as `count - round(rate * count)`
    — not merely in a different expression from its label but not recoverable
    at all.
    """
    ticket = _ticket(db_session, workspace, WorkItemType.BUG, 1)
    _run(db_session, ticket, days_ago=1, status=RunStatus.SUCCEEDED)
    _run(db_session, ticket, days_ago=2, status=RunStatus.FAILED)
    _run(db_session, ticket, days_ago=20, status=RunStatus.SUCCEEDED)

    (bug,) = _get(client, workspace, "30d")

    assert (bug["count"], bug["successes"], bug["failures"]) == (3, 2, 1)
    assert bug["failures"] == bug["count"] - bug["successes"]
    assert (
        bug["last_7_days_count"],
        bug["last_7_days_successes"],
        bug["last_7_days_failures"],
    ) == (2, 1, 1)
    assert bug["last_7_days_failures"] == bug["last_7_days_count"] - bug["last_7_days_successes"]


def test_a_cancelled_run_is_a_failure_of_the_total_not_of_a_status_count(
    client, db_session, workspace
):
    """Kills the mutant that counts `RunStatus.FAILED` rows instead.

    AC2 says `failures` is computed as `count - successes` *in the expression
    that names it*. A second pass counting failed rows gives the same answer
    for every run that either succeeded or failed — so the mutant survives
    every test above. A finished CANCELLED run is neither, and separates them:
    one run has status FAILED, two did not succeed.
    """
    ticket = _ticket(db_session, workspace, WorkItemType.BUG, 1)
    _run(db_session, ticket, status=RunStatus.SUCCEEDED)
    _run(db_session, ticket, status=RunStatus.FAILED)
    _run(db_session, ticket, status=RunStatus.CANCELLED)

    (bug,) = _get(client, workspace)

    assert (bug["count"], bug["successes"], bug["failures"]) == (3, 1, 2)


def test_the_counts_still_add_up_when_nothing_ran_in_the_last_week(client, db_session, workspace):
    """The not-applicable arm and the derived total meet.

    `last_7_days_failures` must be 0 — a measured zero over zero runs — while
    `last_7_days_success_rate` is None. A mutant that propagated None into the
    counts would make the card unable to say "no runs", and one that
    propagated 0 into the rate is the defect itself.
    """
    ticket = _ticket(db_session, workspace, WorkItemType.TASK, 1)
    _run(db_session, ticket, days_ago=20, status=RunStatus.SUCCEEDED)

    (task,) = _get(client, workspace, "30d")

    assert task["last_7_days_successes"] == 0
    assert task["last_7_days_failures"] == 0
    assert task["last_7_days_success_rate"] is None


class _OneRowSession:
    """A session that answers `_build_metrics`' single query and nothing else.

    **Why a fake here and nowhere else in this module.** AC4's analytics arm
    is specified over a row the schema cannot hold. Measured against this
    suite's own database on 2026-11-24:

    - `work_item_type` is `NOT NULL`, so `UPDATE tickets SET work_item_type =
      NULL` fails with `IntegrityError`.
    - It is a SQLAlchemy `Enum` column, so a stored `''` raises
      `LookupError: '' is not among the defined enum values` when the ORM
      reads it — *before* `api/analytics.py:43`'s ternary ever runs.

    So the `else "unknown"` branch is unreachable through any live or seeded
    row, and "covered by a hand-built fixture" (the spec's assumption) is not
    possible through the ORM either. The branch is still specified and still
    worth a test, so it is exercised at the only seam that can produce the
    state: the row the query hands back. Everything else in this module goes
    through the real endpoint.
    """

    def __init__(self, rows: list[tuple[AgentRun, Ticket]]) -> None:
        self._rows = rows

    def exec(self, _statement):  # noqa: ANN001 - the one method under test calls
        return _Rows(self._rows)


class _Rows:
    def __init__(self, rows) -> None:  # noqa: ANN001
        self._rows = rows

    def all(self):
        return self._rows


def _untyped_pair(workspace: Workspace, *, status: RunStatus = RunStatus.SUCCEEDED):
    """One finished run against a ticket whose work type is absent in memory."""
    ticket = Ticket(
        workspace_id=workspace.id,
        external_id="untyped",
        ticket_number=9001,
        title="Untyped",
    )
    ticket.work_item_type = None  # type: ignore[assignment]
    end = utcnow() - timedelta(days=1)
    run = AgentRun(
        run_code="run_untyped",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="planner",
        stage_key="plan",
        status=status,
        started_at=end - timedelta(seconds=60),
        finished_at=end,
    )
    return run, ticket


def test_a_ticket_with_no_work_type_is_reported_as_having_none(workspace):
    """AC4. `ticket_type` is None, and the string "unknown" is never emitted.

    A synthesised element must be distinguishable from a real one by type, not
    by spelling: `"unknown"` sat in the same keyspace as `bug` and `feature`
    and reached the operator as a card titled "unknown".
    """
    session = _OneRowSession([_untyped_pair(workspace)])

    body = _build_metrics(session, workspace_id=workspace.id, range="7d")  # type: ignore[arg-type]

    (metric,) = body["metrics"]
    assert metric["ticket_type"] is None
    assert metric["ticket_type"] != "unknown"
    assert metric["count"] == 1


def test_untyped_runs_group_together_rather_than_one_card_each(workspace):
    """Kills the mutant that keys the bucket on the ticket id to dodge the None.

    Two untyped runs are one card with a count of 2. A dict keyed on something
    unique per ticket would pass the test above and give the operator a card
    per ticket — 601 cards past the 12-card ceiling criterion 8 works under.
    """
    first, ticket = _untyped_pair(workspace)
    second, _ = _untyped_pair(workspace, status=RunStatus.FAILED)
    session = _OneRowSession([(first, ticket), (second, ticket)])

    body = _build_metrics(session, workspace_id=workspace.id, range="7d")  # type: ignore[arg-type]

    (metric,) = body["metrics"]
    assert (metric["ticket_type"], metric["count"]) == (None, 2)
    assert (metric["successes"], metric["failures"]) == (1, 1)


def test_the_sort_survives_a_metric_with_no_type(workspace):
    """`metrics.sort(key=...)` orders by count, which a None type does not touch.

    Named because the obvious implementation of AC4 is to key the dict by
    `None`, and a mutant that sorted by `ticket_type` instead would raise
    `TypeError: '<' not supported between 'NoneType' and 'str'` — a 500 out of
    an endpoint whose whole contract is that an empty answer is never the
    error channel.
    """
    untyped_run, untyped = _untyped_pair(workspace)
    typed = Ticket(
        workspace_id=workspace.id,
        external_id="typed",
        ticket_number=9002,
        title="Typed",
        work_item_type=WorkItemType.BUG,
    )
    end = utcnow() - timedelta(days=1)
    typed_runs = [
        (
            AgentRun(
                run_code=f"run_typed_{n}",
                ticket_id=typed.id,
                workspace_id=workspace.id,
                agent_id="planner",
                stage_key="plan",
                status=RunStatus.SUCCEEDED,
                started_at=end - timedelta(seconds=60),
                finished_at=end,
            ),
            typed,
        )
        for n in range(3)
    ]
    session = _OneRowSession([(untyped_run, untyped), *typed_runs])

    body = _build_metrics(session, workspace_id=workspace.id, range="7d")  # type: ignore[arg-type]

    assert [(m["ticket_type"], m["count"]) for m in body["metrics"]] == [("bug", 3), (None, 1)]


def test_the_live_payload_never_carries_the_synthesised_spelling(client, db_session, workspace):
    """The real-path half of AC4, over every work type the database holds.

    The branch above is unreachable in production, so this is what a reviewer
    can actually check on live data: no card is ever titled "unknown".
    """
    for number, work_type in enumerate(WorkItemType, start=1):
        if work_type is WorkItemType.INITIATIVE:
            # An initiative carries no workspace (the table's own CHECK), so
            # it cannot hold a run in this workspace.
            continue
        _run(db_session, _ticket(db_session, workspace, work_type, number))

    metrics = _get(client, workspace)

    assert metrics
    assert all(m["ticket_type"] != "unknown" for m in metrics)
    assert all(m["ticket_type"] for m in metrics)


def test_the_untyped_arm_is_absent_when_every_ticket_carries_a_type(client, db_session, workspace):
    """The arm is reachable, not always present.

    0 live tickets carry a null work type, so the ordinary payload must hold
    no `None` key at all. A mutant that always emitted an untyped bucket
    (count 0) would pass the two tests above and add a permanent empty card.
    """
    _run(db_session, _ticket(db_session, workspace, WorkItemType.BUG, 1))

    metrics = _get(client, workspace)

    assert [m["ticket_type"] for m in metrics] == ["bug"]
