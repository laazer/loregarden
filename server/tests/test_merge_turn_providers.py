"""A merge turn moves down the workspace's provider chain, as a stage run does.

2027-01-01: both merge turns owed to loregarden#1699 died on Cursor's monthly
limit while every stage run in the workspace was running on Codex.

The turns here run to the subprocess: the fake stands where the CLI would, and
each provider is told apart by its own argv.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.cli_invocation import CliInvocation
from loregarden.models.domain import Artifact, BlockKind, RunStatus
from loregarden.models.domain.provider_fallback_enums import ProviderUnavailableCause
from loregarden.services import (
    cli_agent_runner,
    integration_merge_agent,
    provider_fallback,
    provider_limit_release,
    provider_unavailability,
)
from loregarden.services.cli_agent_runner import CliTurnTimeout
from loregarden.services.provider_unavailability import live_unavailability, mark_unavailable
from loregarden.services.target_branch import IntegrationConflictError
from sqlmodel import select
from tests.cli_turn_fakes import FakeCliProcess, claude_stream
from tests.integration_merge_tree import BRANCH, Tree, build_merge_tree
from tests.worktree_helpers import git

LIMIT = "You've hit your usage limit. Your usage limits will reset on 1/20/2099."


@pytest.fixture
def tree(isolated_db, tmp_path: Path, monkeypatch):
    """A conflicted tree on claude, then cursor, then codex, with real turns."""
    monkeypatch.delenv("LOREGARDEN_CLI_ADAPTER", raising=False)
    monkeypatch.delenv("LOREGARDEN_INTEGRATION_MERGE_STUB_RESPONSE")
    monkeypatch.setattr(provider_fallback, "adapter_available", lambda _adapter: True)
    monkeypatch.setattr(provider_unavailability, "adapter_available", lambda _adapter: True)
    for built in build_merge_tree(isolated_db, tmp_path):
        built.workspace.cli_adapter = "claude"
        _chain(built, {"adapter": "cursor"}, {"adapter": "codex", "model": "gpt-chain"})
        yield built


def _chain(tree: Tree, *entries: dict[str, str]) -> None:
    tree.workspace.cli_fallback_chain_json = json.dumps(entries)
    tree.session.add(tree.workspace)
    tree.session.commit()


class Clis:
    """What each provider's CLI does; records the order, and the last argv."""

    def __init__(self, **answers: FakeCliProcess | Exception | None) -> None:
        self.answers = answers
        self.ran: list[str] = []
        self.argv: list[str] = []

    def invocation(self, **kwargs) -> CliInvocation:
        built = _REAL_BUILD(**kwargs)
        self.ran.append(kwargs["adapter"])
        self.argv = built.argv
        return built

    def popen(self, argv, **kwargs) -> FakeCliProcess | subprocess.Popen:
        # `subprocess` is one module for the whole process: git goes through here too.
        if argv is not self.argv:
            return _REAL_POPEN(argv, **kwargs)
        answer = self.answers[self.ran[-1]]
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return answer
        cwd = Path(kwargs["cwd"])
        (cwd / "shared.txt").write_text("branch side\nmain side\n")
        git(cwd, "add", "shared.txt")
        return FakeCliProcess(claude_stream("Kept both sides."))


_REAL_POPEN = subprocess.Popen
_REAL_BUILD = cli_agent_runner.build_triage_invocation


def _refusing() -> FakeCliProcess:
    return FakeCliProcess("", returncode=1, stderr_text=LIMIT)


def _merge(tree: Tree, clis: Clis) -> None:
    with (
        mock.patch.object(cli_agent_runner, "build_triage_invocation", clis.invocation),
        mock.patch.object(cli_agent_runner.subprocess, "Popen", clis.popen),
    ):
        assert tree.resolve() == BRANCH


def _tried_markers(tree: Tree) -> list[Artifact]:
    return [
        row
        for row in tree.session.exec(
            select(Artifact).where(Artifact.ticket_id == tree.root.id)
        ).all()
        if row.title.startswith("stage-provider-fallback-tried")
    ]


def test_a_limit_moves_the_same_turn_to_the_next_provider(tree: Tree):
    clis = Clis(claude=_refusing(), cursor=None)
    _merge(tree, clis)

    assert clis.ran == ["claude", "cursor"]
    run = tree.run()
    assert run.status is RunStatus.SUCCEEDED
    assert (run.fallback_from_adapter, run.fallback_to_adapter) == ("claude", "cursor")
    assert run.fallback_cause is ProviderUnavailableCause.USAGE_LIMIT
    assert set(live_unavailability(tree.session, tree.workspace.id)) == {"claude"}
    assert _tried_markers(tree) == []


def test_a_turns_limit_holds_every_workspace_and_its_own_success_does_not_lift_it(tree: Tree):
    """The run that met Claude's limit succeeded on Cursor: no evidence that Claude works."""
    _merge(tree, Clis(claude=_refusing(), cursor=None))

    with mock.patch.object(
        provider_limit_release, "read_usage_snapshot", return_value={"providers": []}
    ):
        assert provider_limit_release.release_recovered_limits(tree.session) == []
    assert set(live_unavailability(tree.session, "another-workspace")) == {"claude"}


def test_a_provider_already_known_to_be_out_is_not_asked(tree: Tree):
    for adapter in ("claude", "cursor"):
        mark_unavailable(
            tree.session,
            workspace_id=tree.workspace.id,
            adapter=adapter,
            cause=ProviderUnavailableCause.USAGE_LIMIT,
            reset_at=None,
            detail=LIMIT,
        )
    clis = Clis(codex=None)
    _merge(tree, clis)

    assert clis.ran == ["codex"]
    assert "gpt-chain" in clis.argv, "the chain entry's own model"


def test_a_missing_cli_moves_on_too(tree: Tree, monkeypatch):
    monkeypatch.setattr(provider_fallback, "adapter_available", lambda adapter: adapter != "claude")
    clis = Clis(claude=FileNotFoundError("claude"), cursor=None)
    _merge(tree, clis)
    assert clis.ran == ["claude", "cursor"]


def test_when_every_provider_refuses_the_turn_ends_and_spends_no_attempt(tree: Tree):
    clis = Clis(claude=_refusing(), cursor=_refusing(), codex=_refusing())
    with pytest.raises(IntegrationConflictError, match="harness failure, not counted"):
        _merge(tree, clis)

    assert clis.ran == ["claude", "cursor", "codex"]
    run = tree.run()
    assert (run.status, run.failure_kind) == (RunStatus.FAILED, BlockKind.HARNESS)
    assert "usage limit" in run.stderr
    assert _tried_markers(tree) == []


def test_without_a_chain_the_refusal_is_recorded_and_ends_the_turn(tree: Tree):
    _chain(tree)
    clis = Clis(claude=_refusing())
    with pytest.raises(IntegrationConflictError):
        _merge(tree, clis)

    assert clis.ran == ["claude"]
    assert set(live_unavailability(tree.session, tree.workspace.id)) == {"claude"}


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("Integration merge returned an empty response"),
        CliTurnTimeout(f"timed out after 1800s: {LIMIT}", output=""),
    ],
)
def test_a_failure_that_is_the_turns_own_does_not_move_on(tree: Tree, failure):
    with mock.patch.object(
        integration_merge_agent, "run_cli_agent_turn", side_effect=failure
    ) as turn:
        with pytest.raises(IntegrationConflictError):
            tree.resolve()

    assert turn.call_count == 1
    assert live_unavailability(tree.session, tree.workspace.id) == {}
