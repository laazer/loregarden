"""A merge turn's run row records the model it ran on and what it cost (1428).

Both integration merge turns for lg-milestone-that-1216 on 2026-10-19 ran on
`claude-opus-5` and left `agent_runs.model`, `input_tokens` and `output_tokens`
NULL: the only record of either was a Claude CLI session transcript. 157 of the
repair agent's 182 runs are in that state, 138 of them `integration-merge`.

`run_evidence.record_usage` already implements the semantics — the CLI's own
usage event wins, the invocation's pins are the fallback, anything neither
source knows stays NULL, and `usage_status` says which happened. It had no
caller on this path. So these tests ask two things: that the invocation carries
the model argv carries (or the fallback is empty and the fallback is all a
killed turn has), and that the sink fires at **every** exit of
`run_cli_agent_turn`. A happy-path-only sink leaves exactly the expensive runs
unmeasured — a turn that times out or exits non-zero still wrote a run row, and
is precisely the run whose cost you want.
"""

from __future__ import annotations

import json
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.cli_adapters import CliAdapter, build_triage_invocation
from loregarden.agents.cli_invocation import CliInvocation
from loregarden.agents.run_usage import parse_run_usage, usage_status_for
from loregarden.models.domain import AgentRun, RunStatus, RunUsageStatus, Workspace
from loregarden.models.domain.schemas import StudioAgentUpdate
from loregarden.services import cli_agent_runner
from loregarden.services.cli_agent_runner import CliTurnTimeout, run_cli_agent_turn
from loregarden.services.integration_merge_agent import (
    INTEGRATION_MERGE_CLI_PROFILE,
    _start_run,
    merge_base_by_agent,
)
from loregarden.services.integration_merge_budget import INTEGRATION_MERGE_STAGE
from loregarden.services.merge_turn_usage_record import (
    MERGE_USAGE_SINCE,
    merge_runs_that_recorded_no_usage,
)
from loregarden.services.runs.run_log_stream import RunLogStreamer, bootstrap_run_log
from loregarden.services.runs.run_service import fail_interrupted_runs
from loregarden.services.studio_service import StudioService, seed_builtin_agents
from loregarden.services.target_branch import IntegrationConflictError
from sqlmodel import Session, select
from tests.cli_turn_fakes import CAPTURED_MODEL, captured_turn, claude_stream
from tests.integration_merge_tree import BRANCH, Tree, build_merge_tree
from tests.worktree_helpers import commit_on, git

#: `studio_agents.repair.default_model`, and so the model argv carries and the
#: fallback `record_usage` records when the CLI reports no usage event.
REPAIR_PIN = "sonnet"

INPUT_TOKENS = 2
OUTPUT_TOKENS = 4
CACHE_WRITE_TOKENS = 38558

MEASURED = claude_stream(
    "Kept both sides.",
    input_tokens=INPUT_TOKENS,
    output_tokens=OUTPUT_TOKENS,
    cache_write_tokens=CACHE_WRITE_TOKENS,
)
#: What an adapter that printed no usage event leaves behind: a reply and nothing
#: to price it with. `--output-format text` does this, and so does a turn whose
#: stream ended before its `result` event.
NO_USAGE_EVENT = "Kept both sides.\n"


@pytest.fixture(autouse=True)
def real_claude_adapter(monkeypatch):
    """conftest forces the `local` adapter; this path is about a claude turn."""
    monkeypatch.delenv("LOREGARDEN_CLI_ADAPTER", raising=False)
    for name in ("LOREGARDEN_CLAUDE_MODEL", "LOREGARDEN_TRIAGE_CLAUDE_MODEL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def tree(isolated_db, tmp_path: Path):
    yield from build_merge_tree(isolated_db, tmp_path)


@pytest.fixture
def pinned_tree(tree: Tree, monkeypatch) -> Tree:
    """A conflicted tree whose repair agent is pinned, with the stub turn off.

    `stub_response` short-circuits `_run_agent` before an invocation exists, so
    a stubbed turn can neither carry a model nor record one.
    """
    monkeypatch.delenv("LOREGARDEN_INTEGRATION_MERGE_STUB_RESPONSE")
    tree.workspace.claude_model = "opus"
    tree.session.add(tree.workspace)
    seed_builtin_agents(tree.session)
    StudioService(tree.session).update_agent("repair", StudioAgentUpdate(default_model=REPAIR_PIN))
    return tree


def _resolve_conflict(worktree: Path) -> None:
    (worktree / "shared.txt").write_text("branch side\nmain side\n")
    git(worktree, "add", "shared.txt")


def _run_merge(tree: Tree, popen) -> None:
    """Drive one merge turn; a turn that resolved nothing raises, which is not
    what any of these tests are asking about."""
    with mock.patch.object(cli_agent_runner.subprocess, "Popen", popen):
        try:
            tree.resolve()
        except IntegrationConflictError:
            pass


# --- the shape the CLI actually emits -------------------------------------------


def test_the_captured_one_shot_stream_is_measurable():
    """The fixture is the shape `claude -p --output-format stream-json` writes, and
    `parse_run_usage` reads it. Captured from a real one-shot turn built by
    `claude_triage_invocation` on 2026-11-12; see `tests/cli_turn_fakes`.

    Without this, a green AC3 could mean nothing but a fixture agreeing with
    itself — the parser reading a stream the CLI never produces.
    """
    usage = parse_run_usage(MEASURED, adapter=CliAdapter.CLAUDE)

    assert usage.model == CAPTURED_MODEL
    assert (usage.input_tokens, usage.output_tokens) == (INPUT_TOKENS, OUTPUT_TOKENS)
    assert usage.cache_write_tokens == CACHE_WRITE_TOKENS
    assert usage_status_for(usage, adapter=CliAdapter.CLAUDE) is RunUsageStatus.MEASURED


# --- R3: the invocation records what argv carries -------------------------------


def _triage_invocation(repo: Path, workspace: Workspace, *, agent_model: str) -> CliInvocation:
    prompt_file = repo / "prompt.md"
    prompt_file.write_text("probe")
    return build_triage_invocation(
        agent_id="repair",
        adapter="claude",
        prompt="probe",
        prompt_file=prompt_file,
        skill_name="",
        workspace_root=repo,
        workspace=workspace,
        agent_model=agent_model,
        stream_json=True,
    )


def test_a_one_shot_invocation_records_the_model_argv_carries(tmp_path: Path):
    """`record_usage`'s fallback tier is `invocation.model`, so an invocation that
    leaves it empty records nothing for a turn the CLI reported no usage for.

    Asserted against argv rather than against the resolver, because
    `claude_triage_invocation` recomputes the model after the resolver returns.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    workspace = Workspace(slug="inv", name="inv", repo_path=str(repo), claude_model="opus")

    invocation = _triage_invocation(repo, workspace, agent_model=REPAIR_PIN)

    assert invocation.argv[invocation.argv.index("--model") + 1] == REPAIR_PIN
    assert invocation.model == REPAIR_PIN, (
        "the invocation must report the model it put in argv, or a usage recorder "
        "has no fallback for a turn the CLI reported no usage for"
    )


def test_an_invocation_with_no_model_flag_claims_no_model(tmp_path: Path):
    """The fallback is honest about not knowing: `record_usage` writes NULL rather
    than a guess, and a guess here would reach `agent_runs.model` as fact."""
    repo = tmp_path / "repo"
    repo.mkdir()
    workspace = Workspace(slug="inv", name="inv", repo_path=str(repo))

    invocation = _triage_invocation(repo, workspace, agent_model="")

    carried = invocation.argv[invocation.argv.index("--model") + 1]
    assert invocation.model == carried


# --- AC3: every exit of a merge turn records what it ran on ---------------------

#: Each case: the stdout the fake CLI writes, its exit code, whether the turn is
#: killed by its own timeout, and the figures the run row must end up with.
_EXITS = [
    pytest.param(MEASURED, 0, False, (INPUT_TOKENS, OUTPUT_TOKENS), CAPTURED_MODEL, id="success"),
    pytest.param(NO_USAGE_EVENT, 0, False, (None, None), REPAIR_PIN, id="no-usage-event"),
    pytest.param(MEASURED, 2, False, (INPUT_TOKENS, OUTPUT_TOKENS), CAPTURED_MODEL, id="exit-2"),
    pytest.param("", 0, False, (None, None), REPAIR_PIN, id="empty-response"),
    pytest.param(
        MEASURED,
        0,
        True,
        (INPUT_TOKENS, OUTPUT_TOKENS),
        CAPTURED_MODEL,
        id="timed-out-after-writing",
    ),
    pytest.param("", 0, True, (None, None), REPAIR_PIN, id="timed-out-before-writing"),
]


@pytest.mark.parametrize(("stdout", "returncode", "timed_out", "tokens", "model"), _EXITS)
def test_a_merge_turn_records_its_model_and_tokens_on_every_exit(
    pinned_tree: Tree, monkeypatch, stdout, returncode, timed_out, tokens, model
):
    """AC3, and the test `integration_merge_runs_record_their_usage` names.

    Six exits, one claim: whatever ends the turn, the run row says which model
    it ran on, and carries token counts exactly when the CLI reported them.

    The `timed-out` cases drive the real drain loop with a zero budget, so the
    turn is killed before the loop reads a line. What the CLI had already
    written is still taken from the pipe: a turn that wrote its usage before
    the kill spent those tokens, and one that wrote nothing has only the
    invocation's model to report.
    """
    if timed_out:
        monkeypatch.setattr(cli_agent_runner, "resolve_agent_timeout", lambda *_a, **_k: 0)
    popen = captured_turn(stdout, returncode=returncode, on_start=_resolve_conflict)

    _run_merge(pinned_tree, popen)

    run = pinned_tree.run()
    assert run.model == model
    assert (run.input_tokens, run.output_tokens) == tokens
    assert run.usage_status is (
        RunUsageStatus.MEASURED if tokens != (None, None) else RunUsageStatus.UNAVAILABLE
    ), "a run nobody could price says so, rather than reading as free work"


def test_a_merge_turn_that_reported_no_usage_keeps_its_tokens_null(pinned_tree: Tree):
    """Never a zero. A zero puts an unmeasured run into a cost average as free
    work, which is the one answer worse than NULL."""
    popen = captured_turn(NO_USAGE_EVENT, on_start=_resolve_conflict)

    _run_merge(pinned_tree, popen)

    run = pinned_tree.run()
    assert (run.input_tokens, run.output_tokens, run.cache_read_tokens) == (None, None, None)
    assert run.model == REPAIR_PIN


# --- a merge that spent no turn is not an unmeasured one ------------------------


def _age_into_window(tree: Tree, run) -> None:
    """Start the run inside the detector's window.

    `MERGE_USAGE_SINCE` is the line between backlog and re-entry, and a run
    started before it is excluded whatever it recorded — so a test that leaves
    the row at today's clock asserts nothing about the predicate.
    """
    run.started_at = datetime(
        MERGE_USAGE_SINCE.year, MERGE_USAGE_SINCE.month, MERGE_USAGE_SINCE.day
    ) + timedelta(days=1)
    tree.session.add(run)
    tree.session.commit()


def _violations(tree: Tree) -> list[str]:
    return [v.detail for v in merge_runs_that_recorded_no_usage(tree.session)]


def test_a_turn_still_running_is_not_reported(pinned_tree: Tree, isolated_db):
    """A reconcile pass runs on its own clock, so it meets turns mid-flight.

    run_ec8619 was reported as a re-entry seconds after it started, then recorded
    its model and tokens like every other turn.
    """
    during: list[tuple[RunStatus, int]] = []

    def pass_meets_the_turn(worktree: Path) -> None:
        with Session(isolated_db) as reader:
            [run] = reader.exec(
                select(AgentRun).where(AgentRun.stage_key == INTEGRATION_MERGE_STAGE)
            ).all()
            during.append((run.status, len(merge_runs_that_recorded_no_usage(reader))))
        _resolve_conflict(worktree)

    _run_merge(pinned_tree, captured_turn(MEASURED, on_start=pass_meets_the_turn))

    assert during == [(RunStatus.RUNNING, 0)]


def _killed_turn(tree: Tree, *stream: dict) -> AgentRun:
    """A merge run whose server died after the CLI streamed `stream`, then was reaped."""
    run = _start_run(tree.session, tree.workspace, tree.root, branch=BRANCH, branch_sha="a" * 40)
    # Written as each line arrives: the writer's throttle would hold these in memory,
    # where a turn that had run for seconds has long since saved its opening frame.
    with mock.patch.object(RunLogStreamer, "_persist_interval", return_value=0):
        log = bootstrap_run_log(run)
        for frame in stream:
            log.append_stream_line(json.dumps(frame))
    assert [r.id for r in fail_interrupted_runs(tree.session)] == [run.id]
    tree.session.refresh(run)
    return run


def test_a_turn_a_reload_killed_says_interrupted_and_is_not_reported(tree: Tree):
    """run_6b5c34: killed 38s in, closed as NOT_RUN, reported 5,818 times."""
    run = _killed_turn(tree, {"type": "system", "subtype": "init", "model": CAPTURED_MODEL})

    assert run.status is RunStatus.FAILED
    assert run.usage_status is RunUsageStatus.INTERRUPTED
    assert _violations(tree) == []


def test_a_merge_run_killed_before_its_agent_started_is_still_not_run(tree: Tree):
    """The log's own opening lines are the control plane's, not proof of a turn."""
    run = _killed_turn(tree)

    assert run.usage_status is RunUsageStatus.NOT_RUN


def test_a_clean_merge_in_the_worktree_records_that_no_turn_ran(tree: Tree):
    """`git merge --no-ff --no-commit` exiting 0 is one of two exits this lane has
    that never builds an invocation, so the usage sink cannot fire on it.

    Driven through `merge_base_by_agent` rather than `tree.resolve()`, because a
    branch that takes its base cleanly never raises the conflict the dispatch
    path needs to reach the merge agent at all. Both sides hold the same line
    here, which is the shape a real lane meets when another caller merged the
    same work first.
    """
    commit_on(tree.repo, "main", "shared.txt", "branch side\n")

    resolution = merge_base_by_agent(
        tree.session,
        tree.workspace,
        tree.root,
        repo_root=tree.repo,
        branch=BRANCH,
        base="main",
        files=("shared.txt",),
    )

    assert resolution.ok, resolution.detail
    run = tree.run()
    assert run.model is None, "nothing ran, so there is no model to claim"
    assert run.usage_status is RunUsageStatus.NO_TURN
    _age_into_window(tree, run)
    assert _violations(tree) == [], (
        "a merge the lane committed itself never had a turn to price; calling it a "
        "defect is a report-only finding nothing can ever clear"
    )


def test_a_stubbed_merge_turn_records_that_no_turn_ran(tree: Tree):
    """The second exit with no invocation: `stub_response` answers before
    `_run_agent` reaches `get_agent`, let alone the CLI."""
    try:
        tree.resolve()
    except IntegrationConflictError:
        pass

    run = tree.run()
    assert run.model is None
    assert run.usage_status is RunUsageStatus.NO_TURN
    _age_into_window(tree, run)
    assert _violations(tree) == []


def test_a_turn_that_ran_and_could_not_be_priced_is_still_not_a_no_turn(pinned_tree: Tree):
    """The distinction the new status exists for. A real turn whose stdout carried
    no usage event records `UNAVAILABLE` — a measurement of its own — and must not
    be flattened into "no turn ran", which is what would hide an un-wired caller.
    """
    _run_merge(pinned_tree, captured_turn(NO_USAGE_EVENT, on_start=_resolve_conflict))

    run = pinned_tree.run()
    assert run.usage_status is RunUsageStatus.UNAVAILABLE
    assert run.model == REPAIR_PIN
    _age_into_window(pinned_tree, run)
    assert _violations(pinned_tree) == []


# --- R4: the sink fires at all five exits of `run_cli_agent_turn` ---------------


@pytest.fixture
def one_shot(isolated_db, tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    with Session(isolated_db) as session:
        seed_builtin_agents(session)
        StudioService(session).update_agent("repair", StudioAgentUpdate(default_model=REPAIR_PIN))
        workspace = Workspace(slug="sink", name="sink", repo_path=str(repo), claude_model="opus")
        session.add(workspace)
        session.commit()
        session.refresh(workspace)
        yield workspace, repo


class _CollectingSink:
    """A `RunStreamSink` that keeps the lines, so streaming is real in these tests."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def append_stream_line(self, raw_line: str) -> None:
        self.lines.append(raw_line)

    def append(self, tag: str, text: str, *, force: bool = False) -> None:
        self.lines.append(f"{tag}: {text}")

    def set_live(self, text: str) -> None:
        pass

    def touch(self) -> None:
        pass


def _turn(
    workspace: Workspace, repo: Path, popen, *, streaming: bool, timeout: int | None = None
) -> list[tuple[CliInvocation, str]]:
    """Run one turn with a recording `usage_sink`; return what the sink saw."""
    seen: list[tuple[CliInvocation, str]] = []
    with ExitStack() as patches:
        patches.enter_context(mock.patch.object(cli_agent_runner.subprocess, "Popen", popen))
        if timeout is not None:
            patches.enter_context(
                mock.patch.object(
                    cli_agent_runner, "resolve_agent_timeout", lambda *_a, **_k: timeout
                )
            )
        try:
            run_cli_agent_turn(
                INTEGRATION_MERGE_CLI_PROFILE,
                workspace=workspace,
                prompt="probe",
                workspace_root=repo,
                thinking_sink=_CollectingSink() if streaming else None,
                usage_sink=lambda invocation, stdout: seen.append((invocation, stdout)),
            )
        except (RuntimeError, CliTurnTimeout):
            pass
    return seen


@pytest.mark.parametrize(
    ("stdout", "returncode", "streaming", "timeout"),
    [
        pytest.param(MEASURED, 0, True, None, id="success"),
        pytest.param(MEASURED, 2, True, None, id="non-zero-exit"),
        pytest.param("", 0, True, None, id="empty-response"),
        pytest.param(MEASURED, 0, True, 0, id="timeout-while-streaming"),
        pytest.param(MEASURED, 0, False, 0, id="timeout-while-buffered"),
    ],
)
def test_the_usage_sink_fires_at_every_exit_of_a_one_shot_turn(
    one_shot, stdout, returncode, streaming, timeout
):
    """R4. Five exits, counted from `run_cli_agent_turn` itself because two of
    them — the buffered `communicate` timeout above all — are not reachable
    through `integration_merge_agent`, which always streams.

    The sink is handed the invocation and the stdout that exit had, so a caller
    can price the turn without knowing which exit it took.
    """
    workspace, repo = one_shot
    popen = captured_turn(
        stdout,
        returncode=returncode,
        never_exits=timeout is not None and streaming,
        timeout_on_communicate=timeout is not None and not streaming,
    )

    seen = _turn(workspace, repo, popen, streaming=streaming, timeout=timeout)

    assert len(seen) == 1, "every exit past the invocation fires the sink exactly once"
    invocation, _stdout = seen[0]
    assert invocation.model == REPAIR_PIN


def test_a_turn_with_no_usage_sink_still_runs(one_shot):
    """The seam is optional: the other thirteen one-shot callers pass nothing."""
    workspace, repo = one_shot
    popen = captured_turn(MEASURED)

    with mock.patch.object(cli_agent_runner.subprocess, "Popen", popen):
        reply = run_cli_agent_turn(
            INTEGRATION_MERGE_CLI_PROFILE,
            workspace=workspace,
            prompt="probe",
            workspace_root=repo,
        )

    assert reply == "Kept both sides."
