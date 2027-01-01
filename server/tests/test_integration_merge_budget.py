"""A merge turn spends an attempt only when it tried (lg-milestone-that-959).

2026-10-13 12:56 UTC: the sweep handed both blobert trees to merge turns, the
agent CLI answered "You've hit your usage limit", and each tip's two attempts
were spent within a minute without an agent ever seeing the conflict.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ArtifactKind,
    BlockKind,
    RunStatus,
)
from loregarden.models.domain.provider_fallback_enums import ProviderUnavailableCause
from loregarden.services import integration_merge_agent, provider_fallback
from loregarden.services.cli_agent_runner import CliTurnTimeout
from loregarden.services.integration_merge_budget import (
    HARNESS_RETRY_BASE,
    HARNESS_RETRY_CAP,
    INTEGRATION_MERGE_STAGE,
    harness_retry_at,
    refused_turns,
)
from loregarden.services.provider_unavailability import mark_unavailable
from loregarden.services.target_branch import IntegrationConflictError
from sqlmodel import select
from tests.integration_merge_tree import BRANCH, Tree, build_merge_tree
from tests.worktree_helpers import git

#: What the repair agent's CLI said on 2026-10-13, word for word.
CURSOR_QUOTA = (
    "ActionRequiredError: You've hit your usage limit You've saved $496 on API model usage "
    "this month with Pro. Switch to a different model or set a Spend Limit to continue with "
    "Auto. Your usage limits will reset when your monthly cycle ends on 10/20/2026."
)


@pytest.fixture
def tree(isolated_db, tmp_path: Path):
    yield from build_merge_tree(isolated_db, tmp_path)


def _quota(*_args, **_kwargs) -> str:
    raise RuntimeError(CURSOR_QUOTA)


def _giving_up(*_args, **_kwargs) -> str:
    return "This needs a person."


def _resolving(*_args, tree: Path, **_kwargs) -> str:
    (tree / "shared.txt").write_text("branch side\nmain side\n")
    git(tree, "add", "shared.txt")
    return "Kept both sides."


def _age(tree: Tree, run: AgentRun, by: timedelta) -> None:
    """Move a run's finish back in time, as if the backoff had elapsed."""
    run.finished_at = (run.finished_at or datetime.now(timezone.utc)) - by
    tree.session.add(run)
    tree.session.commit()


# --- the budget -----------------------------------------------------------------


def test_a_usage_limited_turn_spends_no_attempt(tree: Tree):
    with mock.patch.object(integration_merge_agent, "_run_agent", side_effect=_quota):
        with pytest.raises(IntegrationConflictError, match="harness failure, not counted"):
            tree.resolve()

    [run] = tree.runs()
    assert (run.status, run.failure_kind) == (RunStatus.FAILED, BlockKind.HARNESS)
    assert "usage limit" in run.stderr
    assert refused_turns(tree.session, tree.root, branch_sha=tree.tip) == []


def test_a_backoff_holds_the_next_turn_and_files_no_card(tree: Tree):
    with mock.patch.object(integration_merge_agent, "_run_agent", side_effect=_quota) as turn:
        for _ in range(3):
            with pytest.raises(IntegrationConflictError):
                tree.resolve()

    assert turn.call_count == 1, "the backoff holds the next turn"
    assert tree.cards() == [], "a backoff is a wait, not a person's decision"
    assert "could not attempt the merge" in tree.refusal()
    assert "next turn runs after" in tree.refusal()
    assert "0 of 2 attempts used" in tree.refusal()


def test_after_the_backoff_a_real_turn_still_has_its_budget(tree: Tree):
    with mock.patch.object(integration_merge_agent, "_run_agent", side_effect=_quota):
        with pytest.raises(IntegrationConflictError):
            tree.resolve()
    [failed] = tree.runs()
    _age(tree, failed, HARNESS_RETRY_BASE + timedelta(minutes=1))

    with mock.patch.object(integration_merge_agent, "_run_agent", side_effect=_resolving):
        assert tree.resolve() == BRANCH

    assert [run.status for run in tree.runs()] == [RunStatus.FAILED, RunStatus.SUCCEEDED]
    git(tree.repo, "merge-base", "--is-ancestor", "main", BRANCH)


def test_a_refused_resolution_spends_an_attempt(tree: Tree):
    with mock.patch.object(integration_merge_agent, "_run_agent", side_effect=_giving_up) as turn:
        for _ in range(3):
            with pytest.raises(IntegrationConflictError):
                tree.resolve()

    assert turn.call_count == 2
    assert [run.failure_kind for run in tree.runs()] == [BlockKind.WORK, BlockKind.WORK]
    assert "2 automatic merge attempt(s)" in tree.card().impact


@pytest.mark.parametrize(
    ("raised", "kind"),
    [
        (FileNotFoundError(2, "No such file or directory", "cursor-agent"), BlockKind.HARNESS),
        (ValueError("Unknown integration merge agent: repair"), BlockKind.HARNESS),
        (TimeoutError("Integration merge timed out after 900s"), BlockKind.WORK),
        (RuntimeError("Integration merge returned an empty response"), BlockKind.WORK),
    ],
    ids=["cli-missing", "misconfigured", "timed-out", "ran-and-said-nothing"],
)
def test_how_the_agent_failed_decides_whether_it_counts(tree: Tree, raised, kind):
    with mock.patch.object(integration_merge_agent, "_run_agent", side_effect=raised):
        with pytest.raises(IntegrationConflictError):
            tree.resolve()

    [run] = tree.runs()
    assert run.failure_kind is kind


def test_a_crash_settles_the_run_as_harness_and_still_surfaces(tree: Tree):
    with mock.patch.object(
        integration_merge_agent, "_merge_in_worktree", side_effect=RuntimeError("boom")
    ):
        with pytest.raises(RuntimeError, match="boom"):
            tree.resolve()

    [run] = tree.runs()
    assert (run.status, run.failure_kind) == (RunStatus.FAILED, BlockKind.HARNESS)
    assert "crashed: boom" in run.stderr


# --- a turn that runs out of time ------------------------------------------------

#: How both turns on lg-milestone-that-1216 ended, 2026-10-19.
TIMED_OUT = "Integration merge timed out after 900s"


def _resolving_then_timing_out(*_args, tree: Path, **_kwargs) -> str:
    _resolving(tree=tree)
    raise CliTurnTimeout(TIMED_OUT, "Resolved shared.txt; running the tests.")


def _timing_out_halfway(*_args, **_kwargs) -> str:
    raise CliTurnTimeout(TIMED_OUT, "Halfway through shared.txt.")


def test_a_turn_that_staged_before_it_ran_out_of_time_still_lands(tree: Tree):
    with mock.patch.object(
        integration_merge_agent, "_run_agent", side_effect=_resolving_then_timing_out
    ):
        assert tree.resolve() == BRANCH

    git(tree.repo, "merge-base", "--is-ancestor", "main", BRANCH)
    [run] = tree.runs()
    assert run.status is RunStatus.SUCCEEDED
    assert run.stdout == "Resolved shared.txt; running the tests."


def test_a_timed_out_turn_keeps_what_it_said_and_the_retry_is_told(tree: Tree):
    with mock.patch.object(
        integration_merge_agent, "_run_agent", side_effect=_timing_out_halfway
    ) as turn:
        for _ in range(2):
            with pytest.raises(IntegrationConflictError):
                tree.resolve()

    first, _second = tree.runs()
    assert first.stdout == "Halfway through shared.txt."
    assert TIMED_OUT in first.stderr
    retry = turn.call_args_list[1].kwargs["refused"]
    assert TIMED_OUT in retry
    assert "Halfway through shared.txt." in retry


def test_the_turn_streams_into_its_run_log(tree: Tree, monkeypatch):
    # conftest stubs every merge turn; this one drives the real `_run_agent`.
    monkeypatch.delenv("LOREGARDEN_INTEGRATION_MERGE_STUB_RESPONSE")

    def turn(_profile, *, workspace_root: Path, thinking_sink, **_kwargs) -> str:
        thinking_sink.append_stream_line(
            '{"type": "assistant", "message": {"content": [{"type": "text", '
            '"text": "Reading both sides."}]}}\n'
        )
        return _resolving(tree=workspace_root)

    with mock.patch.object(integration_merge_agent, "run_cli_agent_turn", side_effect=turn):
        assert tree.resolve() == BRANCH

    [run] = tree.runs()
    log = tree.session.exec(
        select(Artifact).where(Artifact.run_id == run.id, Artifact.kind == ArtifactKind.LOG)
    ).first()
    assert log is not None, "a merge turn's output reaches the run's log as it arrives"


# --- the backoff ----------------------------------------------------------------


def _failed_run(tree: Tree, kind: BlockKind | None, finished: datetime, stderr: str = "") -> None:
    tree.session.add(
        AgentRun(
            run_code=f"run_{kind}_{finished.timestamp():.0f}",
            ticket_id=tree.root.id,
            workspace_id=tree.workspace.id,
            agent_id="repair",
            stage_key=INTEGRATION_MERGE_STAGE,
            status=RunStatus.FAILED,
            failure_kind=kind,
            start_head_sha=tree.tip,
            started_at=finished - timedelta(seconds=5),
            finished_at=finished,
            stderr=stderr,
        )
    )
    tree.session.commit()


T0 = datetime(2026, 10, 13, 12, 0, tzinfo=timezone.utc)


def _retry_at(tree: Tree) -> datetime | None:
    return harness_retry_at(tree.session, tree.root, branch_sha=tree.tip)


def test_the_backoff_doubles_with_each_harness_failure_and_caps(tree: Tree):
    assert _retry_at(tree) is None
    _failed_run(tree, BlockKind.HARNESS, T0)
    assert _retry_at(tree) == T0 + HARNESS_RETRY_BASE
    _failed_run(tree, BlockKind.HARNESS, T0 + timedelta(hours=1))
    assert _retry_at(tree) == T0 + timedelta(hours=1) + 2 * HARNESS_RETRY_BASE
    for hour in range(2, 12):
        _failed_run(tree, BlockKind.HARNESS, T0 + timedelta(hours=hour))
    assert _retry_at(tree) == T0 + timedelta(hours=11) + HARNESS_RETRY_CAP


def test_a_turn_that_tried_resets_the_backoff(tree: Tree):
    _failed_run(tree, BlockKind.HARNESS, T0)
    _failed_run(tree, BlockKind.HARNESS, T0 + timedelta(hours=1))
    _failed_run(tree, BlockKind.WORK, T0 + timedelta(hours=2))
    assert _retry_at(tree) is None
    _failed_run(tree, BlockKind.HARNESS, T0 + timedelta(hours=3))
    assert _retry_at(tree) == T0 + timedelta(hours=3) + HARNESS_RETRY_BASE


def _out(tree: Tree, adapter: str, until: datetime | None) -> None:
    mark_unavailable(
        tree.session,
        workspace_id=tree.workspace.id,
        adapter=adapter,
        cause=ProviderUnavailableCause.USAGE_LIMIT,
        reset_at=until,
        detail="usage limit",
    )


def _chain(tree: Tree, *adapters: str) -> None:
    tree.workspace.cli_adapter = "claude"
    tree.workspace.cli_fallback_chain_json = json.dumps([{"adapter": a} for a in adapters])
    tree.session.add(tree.workspace)
    tree.session.commit()


@pytest.fixture
def chain_applies(monkeypatch):
    """The suite's env pin forces one provider, which the chain never overrides."""
    monkeypatch.delenv("LOREGARDEN_CLI_ADAPTER", raising=False)
    monkeypatch.setattr(provider_fallback, "adapter_available", lambda _adapter: True)


def test_the_wait_is_for_the_first_provider_to_return(tree: Tree, chain_applies):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _chain(tree, "cursor")
    _failed_run(tree, BlockKind.HARNESS, now)
    _out(tree, "claude", now + timedelta(hours=5))
    _out(tree, "cursor", now + timedelta(days=20))
    assert _retry_at(tree) == now + timedelta(hours=5)


def test_a_provider_that_can_take_the_turn_ends_the_wait(tree: Tree, chain_applies):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _failed_run(tree, BlockKind.HARNESS, now, stderr=CURSOR_QUOTA)
    _chain(tree)
    _out(tree, "claude", now + timedelta(days=20))
    assert _retry_at(tree) == now + timedelta(days=20)
    _chain(tree, "codex")
    assert _retry_at(tree) == now + HARNESS_RETRY_BASE


def test_providers_out_with_no_return_time_keep_the_backoff(tree: Tree, chain_applies):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    _chain(tree)
    _failed_run(tree, BlockKind.HARNESS, now)
    _out(tree, "claude", None)
    assert _retry_at(tree) == now + HARNESS_RETRY_BASE


def test_a_harness_failure_with_no_time_on_it_sets_no_retry(tree: Tree):
    tree.session.add(
        AgentRun(
            run_code="run_untimed",
            ticket_id=tree.root.id,
            workspace_id=tree.workspace.id,
            agent_id="repair",
            stage_key=INTEGRATION_MERGE_STAGE,
            status=RunStatus.FAILED,
            failure_kind=BlockKind.HARNESS,
            start_head_sha=tree.tip,
        )
    )
    tree.session.commit()

    assert _retry_at(tree) is None


def test_runs_from_before_the_kind_existed_count_as_neither(tree: Tree):
    _failed_run(tree, None, T0)
    _failed_run(tree, None, T0 + timedelta(minutes=1))
    assert refused_turns(tree.session, tree.root, branch_sha=tree.tip) == []
    assert _retry_at(tree) is None
    assert tree.refusal() == ""
