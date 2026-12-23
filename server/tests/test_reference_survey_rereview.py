"""Auto re-review: when a moved repository is queued again, what that pass reads,
and a person taking a source out."""

from __future__ import annotations

import json
import subprocess
from datetime import timedelta
from unittest import mock

import pytest
from fastapi.testclient import TestClient
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.survey_enums import (
    LicenceBasis,
    LicenceKind,
    LicenceUse,
    SurveyPassMode,
    SurveyPassStatus,
    SurveySourceKind,
    SurveySourceStatus,
)
from loregarden.models.domain.survey_tables import SurveyPass, SurveySource
from loregarden.services.reference_survey import feeder, rereview, upstream
from loregarden.services.reference_survey.coverage import map_tree
from loregarden.services.reference_survey.errors import SurveyError
from loregarden.services.reference_survey.passes import finish_pass, record_reads, store_map
from loregarden.services.reference_survey.report import pass_brief
from loregarden.services.reference_survey.rereview import (
    RereviewSettingsIn,
    fetch_changes,
    queue_due,
    save_settings,
    set_excluded,
    settings_view,
)
from loregarden.services.reference_survey.schemas import PassFinishIn, ReadIn
from sqlmodel import Session, select
from tests.survey_support import MIT_TEXT, build_world, serve, write_tree

PINNED = "a" * 40
NEW_HEAD = "c" * 40


@pytest.fixture(name="ctx")
def ctx_fixture(isolated_db, tmp_path):
    session = Session(isolated_db)
    world = build_world(session)
    tree = write_tree(
        tmp_path / "clone",
        {"LICENSE": MIT_TEXT, "src/a.py": "a", "docs/b.md": "b", "web/c.ts": "c"},
    )
    yield session, world, tree
    session.close()


def _reviewed(session, world, tree, name="widget", *, behind=40, checked_after_read=True):
    """A surveyed MIT repository the upstream check found `behind` commits ahead."""
    now = utcnow()
    source = SurveySource(
        workspace_id=world.workspace_id, kind=SurveySourceKind.REPO, url=f"https://github.com/acme/{name}",
        name=name, question="How do they gate?", queued_reason="r", status=SurveySourceStatus.DONE,
        licence_kind=LicenceKind.OPEN, licence_basis=LicenceBasis.FILE_AT_COMMIT, licence_use=LicenceUse.FULL,
        licence_name="MIT", licence_constraint="MIT: permissive.", pinned_commit=PINNED,
        fetched_at=now - timedelta(days=3), commits_since_review=behind,
        upstream_checked_at=now if checked_after_read else now - timedelta(days=4),
    )  # fmt: skip
    session.add(source)
    session.commit()
    serve(session, source, world.workspace_id)
    store_map(session, source, map_tree(tree), PINNED)
    session.refresh(source)
    return source


def _turn_on(session, *, threshold=25, cap=3):
    save_settings(
        session,
        RereviewSettingsIn(enabled=True, min_new_commits=threshold, max_commits_per_review=cap),
    )


def _rereviews(session, source):
    return session.exec(
        select(SurveyPass).where(
            SurveyPass.source_id == source.id, SurveyPass.mode == SurveyPassMode.REREVIEW
        )
    ).all()


def test_it_is_off_until_someone_turns_it_on(ctx):
    session, world, tree = ctx
    source = _reviewed(session, world, tree)
    assert settings_view(session).enabled is False
    assert queue_due(session) is None
    assert _rereviews(session, source) == []


def test_the_most_moved_repository_is_queued_and_only_one_at_a_time(ctx):
    session, world, tree = ctx
    less = _reviewed(session, world, tree, "less", behind=30)
    most = _reviewed(session, world, tree, "most", behind=900)
    _turn_on(session)
    queued = queue_due(session)
    assert queued is not None and queued.source_id == most.id
    assert (queued.mode, queued.status, queued.since_commit) == (
        SurveyPassMode.REREVIEW,
        SurveyPassStatus.QUEUED,
        PINNED,
    )
    session.refresh(most)
    assert most.status is SurveySourceStatus.ACTIVE
    assert queue_due(session) is None  # one in line already
    assert _rereviews(session, less) == []
    assert settings_view(session).in_flight.source_id == most.id


def test_below_the_threshold_or_counted_before_our_last_read_is_not_due(ctx):
    session, world, tree = ctx
    _reviewed(session, world, tree, "few", behind=10)
    _reviewed(session, world, tree, "stale", behind=500, checked_after_read=False)
    _turn_on(session, threshold=25)
    assert settings_view(session).due == 0
    assert queue_due(session) is None


def test_taking_a_source_out_withdraws_its_queued_rereview_and_it_is_never_due(ctx):
    session, world, tree = ctx
    source = _reviewed(session, world, tree)
    _turn_on(session)
    queued = queue_due(session)
    set_excluded(session, source.id, excluded=True)
    session.refresh(queued)
    session.refresh(source)
    assert queued.status is SurveyPassStatus.REFUSED
    assert "took this source out" in queued.refused_reason
    assert source.status is SurveySourceStatus.DONE
    assert queue_due(session) is None
    assert [e.id for e in settings_view(session).excluded] == [source.id]
    set_excluded(session, source.id, excluded=False)
    assert queue_due(session) is not None


def test_putting_a_source_back_keeps_its_queued_rereview_and_dates_the_change(ctx):
    session, world, tree = ctx
    source = _reviewed(session, world, tree)
    _turn_on(session)
    queued = queue_due(session)
    before = source.updated_at = utcnow() - timedelta(days=2)
    session.add(source)
    session.commit()

    put_back = set_excluded(session, source.id, excluded=False)

    session.refresh(queued)
    assert queued.status is SurveyPassStatus.QUEUED
    assert put_back.auto_rereview_excluded is False
    assert put_back.updated_at.replace(tzinfo=None) > before.replace(tzinfo=None)


def _gh(responses: dict[str, object]):
    def run(args, **_kwargs):
        path = args[1]
        for prefix, body in responses.items():
            if path.startswith(prefix):
                return subprocess.CompletedProcess(args, 0, stdout=json.dumps(body), stderr="")
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="gh: Not Found (HTTP 404)")

    return run


def _commit(sha, subject):
    return {"sha": sha, "commit": {"message": f"{subject}\n\nbody"}}


def _dispatch(session, tree, responses):
    with (
        mock.patch.object(upstream, "run_gh", side_effect=_gh(responses)) as gh,
        mock.patch.object(
            feeder, "clone_or_refresh", return_value=(tree, "main", NEW_HEAD)
        ) as clone,
        mock.patch.object(feeder, "QueueLaneService"),
        mock.patch.object(feeder, "least_busy_lane", return_value=1),
    ):
        result = feeder.feed_once(session)
    return result, gh, clone


def test_a_rereview_reads_only_the_newest_commits_and_the_map_leaves_they_touched(ctx):
    session, world, tree = ctx
    source = _reviewed(session, world, tree, behind=40)
    _turn_on(session, cap=2)
    survey_pass = queue_due(session)
    page = [_commit(NEW_HEAD, "Gate on lease"), _commit("b" * 40, "Docs"), _commit("9" * 40, "Old")]
    responses = {
        "repos/acme/widget/commits?per_page=3": page,
        f"repos/acme/widget/compare/{'9' * 40}...{NEW_HEAD}": {
            "files": [
                {"filename": "src/a.py"},
                {"filename": "docs/b.md"},
                {"filename": "gone/x.txt"},
            ]
        },
    }
    result, gh, _clone = _dispatch(session, tree, responses)
    session.refresh(survey_pass)
    session.refresh(source)
    assert result.dispatched == survey_pass.id
    assert json.loads(survey_pass.slice_json) == ["docs/.", "src/."]
    assert "reading the newest 2 commits" in survey_pass.changes
    assert "38 older ones are not part of this pass" in survey_pass.changes
    assert "Gate on lease" in survey_pass.changes and "Old" not in survey_pass.changes
    assert source.pinned_commit == NEW_HEAD
    assert gh.call_count == 2


def test_a_window_that_reaches_the_reviewed_commit_compares_from_it(ctx):
    session, world, tree = ctx
    source = _reviewed(session, world, tree, behind=30)
    _turn_on(session, cap=5)
    survey_pass = queue_due(session)
    page = [_commit(NEW_HEAD, "Web"), _commit(PINNED, "Reviewed")]
    responses = {
        "repos/acme/widget/commits?per_page=6": page,
        f"repos/acme/widget/compare/{PINNED}...{NEW_HEAD}": {"files": [{"filename": "web/c.ts"}]},
    }
    _dispatch(session, tree, responses)
    session.refresh(survey_pass)
    assert json.loads(survey_pass.slice_json) == ["web/."]
    assert f"`{PINNED[:12]}...{NEW_HEAD[:12]}`" in survey_pass.changes
    assert source.id == survey_pass.source_id


def test_at_most_max_per_day_start_in_24_hours_and_refusals_do_not_count(ctx, monkeypatch):
    session, world, tree = ctx
    monkeypatch.setattr(rereview, "MAX_PER_DAY", 2)
    sources = [_reviewed(session, world, tree, f"r{i}", behind=100 - i) for i in range(4)]
    _turn_on(session)

    def run_one():
        queued = queue_due(session)
        assert queued is not None
        queued.status = SurveyPassStatus.FINISHED
        session.add(queued)
        source = session.get(SurveySource, queued.source_id)
        source.status = SurveySourceStatus.DONE
        source.fetched_at = utcnow()  # read: not due until the next check
        session.add(source)
        session.commit()
        return queued

    withdrawn = queue_due(session)
    set_excluded(session, sources[0].id, excluded=True)  # refused: started nothing
    first, second = run_one(), run_one()
    assert [first.source_id, second.source_id] == [sources[1].id, sources[2].id]
    assert queue_due(session) is None  # the day's two have started
    view = settings_view(session)
    assert (view.max_per_day, view.started_last_day, view.due) == (2, 2, 1)
    session.refresh(withdrawn)
    assert withdrawn.status is SurveyPassStatus.REFUSED
    first.queued_at = utcnow() - timedelta(hours=25)
    session.add(first)
    session.commit()
    assert queue_due(session).source_id == sources[3].id


def _fake_github(heads: dict[str, int]):
    """GitHub for repositories acme/<name>, every one now at NEW_HEAD, `heads[name]`
    commits past PINNED: the upstream check's three reads and the re-review's two."""

    def run(args, **_kwargs):
        path = args[1]
        repo, _, rest = path.removeprefix("repos/acme/").partition("/")
        if not rest:
            body: object = {"default_branch": "main"}
        elif rest == "commits/main":
            body = {"sha": NEW_HEAD, "commit": {"committer": {"date": "2026-12-01T00:00:00Z"}}}
        elif rest.startswith("compare/") and not rest.endswith(f"{NEW_HEAD}...{NEW_HEAD}"):
            body = {"ahead_by": heads[repo], "files": [{"filename": "src/a.py"}]}
        elif rest.startswith("compare/"):
            body = {"ahead_by": 0, "files": []}
        else:  # commits?per_page=
            body = [_commit(NEW_HEAD, "Gate on lease"), _commit(PINNED, "Reviewed")]
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(body), stderr="")

    return run


def test_through_the_loop_each_moved_repository_is_checked_queued_dispatched_and_read_once(ctx):
    """The whole path on the feeder's own tick: the upstream check counts the
    drift, the switch queues the most-moved, dispatch reads only its delta, the
    agent finishes, and the repository is not due again until it moves again."""
    session, world, tree = ctx
    most = _reviewed(session, world, tree, "most", behind=0, checked_after_read=False)
    less = _reviewed(session, world, tree, "less", behind=0, checked_after_read=False)
    for source in (most, less):  # the last check is a day old: the next tick re-checks
        source.upstream_checked_at = utcnow() - timedelta(days=2)
        session.add(source)
    session.commit()
    _turn_on(session, cap=5)

    def tick():
        with (
            mock.patch.object(
                upstream, "run_gh", side_effect=_fake_github({"most": 900, "less": 30})
            ),
            mock.patch.object(feeder, "clone_or_refresh", return_value=(tree, "main", NEW_HEAD)),
            mock.patch.object(feeder, "QueueLaneService"),
            mock.patch.object(feeder, "least_busy_lane", return_value=1),
            mock.patch.object(feeder, "engine", session.get_bind()),
        ):
            feeder._tick()
        session.expire_all()

    tick()  # checks both, queues the most-moved
    (queued,) = _rereviews(session, most)
    assert (queued.status, queued.since_commit) == (SurveyPassStatus.QUEUED, PINNED)
    assert _rereviews(session, less) == []

    tick()  # dispatches it; the other waits its turn
    session.refresh(queued)
    assert queued.status is SurveyPassStatus.DISPATCHED and queued.carrier_ticket_id
    brief = pass_brief(session, queued.id)["pass"]
    assert brief["since_commit"] == PINNED and json.loads(queued.slice_json) == ["src/."]
    assert "Gate on lease" in brief["changes"]
    assert _rereviews(session, less) == []

    record_reads(session, queued.id, [ReadIn(path="src/.", state="read", files_read=1)])
    finish_pass(
        session,
        PassFinishIn(pass_id=queued.id, outcome="answered", outcome_note="n", stopped_at="end"),
    )
    tick()  # the next one; the one just read is not due on the old count
    assert [p.status for p in _rereviews(session, most)] == [SurveyPassStatus.FINISHED]
    assert [p.since_commit for p in _rereviews(session, less)] == [PINNED]

    session.refresh(most)
    most.upstream_checked_at = utcnow() - timedelta(days=2)
    session.add(most)
    session.commit()
    tick()  # re-checked against the commit it read: nothing new, nothing queued
    session.refresh(most)
    assert (most.pinned_commit, most.commits_since_review) == (NEW_HEAD, 0)
    assert len(_rereviews(session, most)) == 1


def test_github_failing_refuses_before_the_clone_and_retries_the_range_a_day_later(ctx):
    session, world, tree = ctx
    source = _reviewed(session, world, tree)
    _turn_on(session)
    survey_pass = queue_due(session)
    result, _gh_mock, clone = _dispatch(session, tree, {})
    session.refresh(survey_pass)
    session.refresh(source)
    assert result.refused == survey_pass.id
    assert "HTTP 404" in survey_pass.refused_reason
    clone.assert_not_called()
    assert (source.pinned_commit, source.status) == (PINNED, SurveySourceStatus.DONE)
    assert queue_due(session) is None  # not every tick
    survey_pass.finished_at = utcnow() - timedelta(days=2)
    session.add(survey_pass)
    session.commit()
    assert queue_due(session) is not None


def test_commits_touching_nothing_in_the_map_refuse_with_the_reason(ctx):
    session, world, tree = ctx
    _reviewed(session, world, tree)
    _turn_on(session, cap=5)
    survey_pass = queue_due(session)
    responses = {
        "repos/acme/widget/commits": [_commit(NEW_HEAD, "Remove"), _commit(PINNED, "Reviewed")],
        "repos/acme/widget/compare/": {"files": [{"filename": "deleted/x.py"}]},
    }
    _dispatch(session, tree, responses)
    session.refresh(survey_pass)
    assert survey_pass.status is SurveyPassStatus.REFUSED
    assert "touched no file in the map" in survey_pass.refused_reason


def test_the_api_reads_saves_and_bounds_the_settings_and_takes_a_source_out(
    client: TestClient, isolated_db, tmp_path
):
    with Session(isolated_db) as session:
        world = build_world(session)
        source_id = _reviewed(session, world, write_tree(tmp_path / "t", {"a.py": "a"})).id
    got = client.get("/api/reference-library/auto-rereview").json()
    assert (got["enabled"], got["min_new_commits"], got["max_commits_per_review"]) == (
        False,
        25,
        50,
    )
    assert got["due"] == 1
    saved = client.put(
        "/api/reference-library/auto-rereview",
        json={"enabled": True, "min_new_commits": 100, "max_commits_per_review": 20},
    ).json()
    assert (saved["enabled"], saved["due"]) == (True, 0)
    too_many = client.put(
        "/api/reference-library/auto-rereview",
        json={"enabled": True, "min_new_commits": 1, "max_commits_per_review": 101},
    )
    assert too_many.status_code == 422
    row = client.put(f"/api/reference-library/{source_id}/auto-rereview", json={"excluded": True})
    assert row.json()["auto_rereview_excluded"] is True
    missing = client.put("/api/reference-library/nope/auto-rereview", json={"excluded": True})
    assert missing.status_code == 404


def test_an_agent_takes_a_source_out_through_the_queue_tool(ctx):
    session, world, tree = ctx
    source = _reviewed(session, world, tree)
    raw = execute_tool(
        session,
        "loregarden_survey_queue",
        {"action": "set_auto_rereview", "source_id": source.id, "excluded": True},
        orchestrated=True,
        run_id="",
    )
    assert json.loads(raw)["auto_rereview_excluded"] is True
    with pytest.raises(SurveyError, match="needs `excluded`"):
        execute_tool(
            session,
            "loregarden_survey_queue",
            {"action": "set_auto_rereview", "source_id": source.id},
            orchestrated=True,
            run_id="",
        )


@pytest.mark.parametrize(
    ("url", "since", "page", "gh_calls"),
    [
        ("https://github.com/acme/widget", "", None, 0),
        ("ftp://github.com/acme/widget", PINNED, None, 0),
        ("https://gitlab.com/acme/widget", PINNED, None, 0),
        ("https://github.com/acme/widget", PINNED, [], 1),
        ("https://github.com/acme/widget", PINNED[:12], [_commit(PINNED, "Reviewed")], 1),
    ],
    ids=["no-since", "not-a-repo-url", "not-github", "no-commits", "not-moved"],
)
def test_changes_github_cannot_describe_are_refused_as_unavailable(url, since, page, gh_calls):
    """Each refusal is UpstreamUnavailable, which the feeder turns into a refused
    pass, and none goes on to ask GitHub for a comparison."""
    responses = {} if page is None else {"repos/acme/widget/commits": page}
    source = SurveySource(url=url, commits_since_review=None)
    survey_pass = SurveyPass(since_commit=since)

    with (
        mock.patch.object(upstream, "run_gh", side_effect=_gh(responses)) as gh,
        pytest.raises(upstream.UpstreamUnavailable),
    ):
        fetch_changes(source, survey_pass, max_commits=5)

    assert gh.call_count == gh_calls
