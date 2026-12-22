"""Every failed agent run says what kind of failure it was.

`AgentRun.failure_kind` arrived with one writer, the integration merge turn;
426 of 509 failed runs on the live database (2026-11-18) carried none, so a
usage limit, a checkout conflict and a broken test all read the same. These
tests hold the seam that closes it: `run_state` is the only place a run's
status is written, and it stamps the kind with FAILED;
`test_run_state.py::test_no_module_writes_run_status_directly` fails a writer
that goes around it, and the writers below must keep reaching it.
"""

from __future__ import annotations

import ast
import pathlib

import pytest
from loregarden.models.domain import AgentRun, BlockKind, RunStatus
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.pre_spawn_failure_invariant import PRE_SPAWN_FAILURES_ARE_NOT_WORK
from loregarden.services.runs import run_failure, run_state
from loregarden.services.runs.run_errors import RECOVERED_FROM_STDOUT_PREFIX
from loregarden.services.runs.run_failure import (
    CHECKOUT_FAILED_PREFIX,
    PRE_SPAWN_FAILURE_PREFIXES,
    RUN_SETUP_FAILED_PREFIX,
    SPAWN_FAILED_PREFIX,
    UNKNOWN_AGENT_PREFIX,
    UNKNOWN_WORKSPACE_PREFIX,
    WORKSPACE_MISSING_PREFIX,
    classify_run_failure,
)
from loregarden.services.runs.run_failure_invariant import (
    FAILED_RUNS_HAVE_A_FAILURE_KIND,
    classify_failed_runs,
    failed_runs_without_a_kind,
)
from sqlmodel import Session
from tests.factories import make_agent_run, make_workspace
from tests.source_ast import parse_path, parse_source

_SOURCE_ROOT = pathlib.Path(__file__).resolve().parents[1] / "loregarden"

#: Every function that settles a run as FAILED itself (rather than handing a
#: FAILED result to `complete_run`). Each must reach `run_state`. The permission
#: bridge's rejection and scope denial hand theirs over now (lg-workflow-integrity-3266).
_KNOWN_WRITERS = (
    ("services/agent_turn_runner.py", "_finish_run"),
    # Home chat's and branch triage's `_settle` end their turn's run through this.
    ("services/chat_turn_run.py", "settle_turn_run"),
    ("services/integration_merge_agent.py", "_finish_run"),
    ("services/orchestration.py", "complete_run"),
    ("services/runs/run_resupervise.py", "_complete"),
    # The chat reapers and the triage cancel fail their runs through this.
    ("services/runs/run_state.py", "fail_run_in_place"),
    ("services/triage_run_service.py", "_finish"),
    ("services/triage_run_service.py", "execute_triage_turn_background"),
)


def _mentions_failed(node: ast.AST) -> bool:
    return any(
        isinstance(sub, ast.Attribute)
        and sub.attr == "FAILED"
        and isinstance(sub.value, ast.Name)
        and sub.value.id == "RunStatus"
        for sub in ast.walk(node)
    )


def _parse(relative: str) -> ast.Module:
    return parse_path(_SOURCE_ROOT / relative)


@pytest.mark.parametrize(("relative", "function"), _KNOWN_WRITERS)
def test_every_known_writer_goes_through_the_helper(relative: str, function: str):
    tree = _parse(relative)
    fn = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function
    )
    called = {
        sub.func.attr if isinstance(sub.func, ast.Attribute) else getattr(sub.func, "id", "")
        for sub in ast.walk(fn)
        if isinstance(sub, ast.Call)
    }
    assert called & {"transition", "settle", "stamp_claimed", "fail_run_in_place"}, (
        f"{relative}::{function} no longer sets a run's status"
    )


# Real failure text, as stored on the live database's failed runs.
@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("ActionRequiredError: You've hit your usage limit You've saved", BlockKind.HARNESS),
        ("You've hit your session limit · resets 11:40am (America/New_York)", BlockKind.HARNESS),
        ("ActionRequiredError: Weekly usage limit reached. It resets in 3 days", BlockKind.HARNESS),
        (
            "Parent orchestration is already terminal; this run was left in flight.",
            BlockKind.HARNESS,
        ),
        (
            f"{CHECKOUT_FAILED_PREFIX}Branch 'loregarden/lg-x-954' could not take "
            "'integration/lg-x-463' before starting: CONFLICT (content): Merge conflict in a.py",
            BlockKind.CONFLICT,
        ),
        (
            f"{CHECKOUT_FAILED_PREFIX}'integration/lg-milestone-that-491' cannot take 'main': "
            "merge conflicts in server/loregarden/services/land_ticket.py",
            BlockKind.CONFLICT,
        ),
        (
            "'integration/lg-durable-remote-335' cannot take 'main': merge conflicts in a.tsx",
            BlockKind.CONFLICT,
        ),
        (
            f"{CHECKOUT_FAILED_PREFIX}Cannot refresh 'integration/x' from 'main': fatal: "
            "cannot lock ref",
            BlockKind.HARNESS,
        ),
        (
            f"{CHECKOUT_FAILED_PREFIX}Command '['git', 'checkout', '-B', 'b']' returned "
            "non-zero exit status 128.",
            BlockKind.HARNESS,
        ),
        (
            f"{CHECKOUT_FAILED_PREFIX}Nothing was deleted; the branch is still held by another "
            "checkout. Kept the checkout",
            BlockKind.HARNESS,
        ),
        # Pre-spawn refusals: the agent was never started (lg-workflow-integrity-3044).
        (f"{WORKSPACE_MISSING_PREFIX}/Users/x/workspace/tinkercg", BlockKind.HARNESS),
        (
            f"{SPAWN_FAILED_PREFIX}[Errno 63] File name too long: '/Users/x/.worktrees/t'",
            BlockKind.HARNESS,
        ),
        (f"{UNKNOWN_AGENT_PREFIX}planner", BlockKind.HARNESS),
        (f"{UNKNOWN_WORKSPACE_PREFIX}d359c042", BlockKind.HARNESS),
        (
            f"{RUN_SETUP_FAILED_PREFIX}Skill 'plan-lenses' is not registered (searched: /a)",
            BlockKind.HARNESS,
        ),
        ("API Error: 529 Overloaded. This is a server-side issue", BlockKind.HARNESS),
        (
            "Agent timed out after 600s with no output — killed as a presumed hang",
            BlockKind.HARNESS,
        ),
        (
            "Error: Cursor couldn't find your saved login in the macOS keychain. Log out",
            BlockKind.HUMAN_ACTION,
        ),
        ("Agent timed out after 600s", BlockKind.WORK),
        ("3 tests failed in test_runs.py", BlockKind.WORK),
        ("", BlockKind.WORK),
    ],
)
def test_failure_text_classifies_by_who_failed(text: str, kind: BlockKind):
    assert classify_run_failure(text) is kind


def test_a_transition_clears_the_kind_off_a_non_failure():
    run = AgentRun(
        run_code="r",
        workspace_id="w",
        agent_id="a",
        status=RunStatus.RUNNING,
        failure_kind=BlockKind.WORK,
    )
    run_state.transition(run, RunStatus.SUCCEEDED, caller="test", failure_text="usage limit")
    assert run.failure_kind is None


def test_an_explicit_kind_wins_over_the_text():
    run = AgentRun(run_code="r", workspace_id="w", agent_id="a", status=RunStatus.RUNNING)
    run_state.transition(
        run,
        RunStatus.FAILED,
        caller="test",
        failure_text="usage limit",
        failure_kind=BlockKind.WORK,
    )
    assert run.failure_kind is BlockKind.WORK


@pytest.fixture
def running_run(db_session: Session) -> AgentRun:
    workspace = make_workspace(db_session)
    return make_agent_run(
        db_session,
        workspace_id=workspace.id,
        run_code="RUN-FAILURE-KIND",
        stage_key="implement",
        status=RunStatus.RUNNING,
    )


def test_complete_run_records_the_kind_with_the_failure(db_session: Session, running_run):
    OrchestrationService(db_session).complete_run(
        running_run,
        status=RunStatus.FAILED,
        stderr="ActionRequiredError: You've hit your usage limit",
        advance_workflow=False,
    )
    stored = db_session.get(AgentRun, running_run.id)
    assert stored.status is RunStatus.FAILED
    assert stored.failure_kind is BlockKind.HARNESS


def test_complete_run_classifies_the_recovered_reason(db_session: Session, running_run):
    """An empty stderr is replaced by what stdout says; the kind follows it."""
    OrchestrationService(db_session).complete_run(
        running_run,
        status=RunStatus.FAILED,
        stdout='{"type":"turn.failed","error":{"message":"You\'ve hit your usage limit."}}',
        stderr="",
        advance_workflow=False,
    )
    assert db_session.get(AgentRun, running_run.id).failure_kind is BlockKind.HARNESS


#: The Claude CLI's final stream-json line on all six 2026-12-14 canary runs,
#: verbatim but for the session and uuid. Everything is zero and the refusal is
#: the `result` field, after `usage` and `modelUsage`.
CLAUDE_WEEKLY_LIMIT_RESULT = (
    '{"is_error":true,"duration_api_ms":0,"num_turns":1,"stop_reason":"stop_sequence",'
    '"session_id":"00000000-0000-0000-0000-000000000000","total_cost_usd":0,"usage":'
    '{"output_tokens_details":{"thinking_tokens":0},"input_tokens":0,'
    '"cache_creation_input_tokens":0,"cache_read_input_tokens":0,"output_tokens":0,'
    '"server_tool_use":{"web_search_requests":0,"web_fetch_requests":0},'
    '"service_tier":"standard","cache_creation":{"ephemeral_1h_input_tokens":0,'
    '"ephemeral_5m_input_tokens":0},"inference_geo":"","iterations":[],"speed":"standard"},'
    '"modelUsage":{},"permission_denials":[],"terminal_reason":"api_error",'
    '"fast_mode_state":"off","fast_mode_disabled_reason":"sdk_opt_in_required",'
    '"subtype":"success","api_error_status":429,'
    '"result":"You\'ve hit your weekly limit \u00b7 resets Dec 17 at 5pm (America/New_York)",'
    '"type":"result","duration_ms":335,"uuid":"00000000-0000-0000-0000-000000000001"}'
)


def test_a_claude_weekly_limit_recovered_from_stdout_is_harness(db_session: Session, running_run):
    """It read as WORK, so the fallback chain skipped it as not the provider's."""
    OrchestrationService(db_session).complete_run(
        running_run,
        status=RunStatus.FAILED,
        stdout=f'{{"type":"system"}}\n{CLAUDE_WEEKLY_LIMIT_RESULT}\n',
        stderr="",
        advance_workflow=False,
    )
    stored = db_session.get(AgentRun, running_run.id)
    assert stored.stderr.startswith(RECOVERED_FROM_STDOUT_PREFIX)
    assert stored.failure_kind is BlockKind.HARNESS


def test_agent_prose_naming_a_limit_with_no_reset_stays_work():
    """The recovered tail can be the agent's words; without a reset window it is not a refusal."""
    text = f"{RECOVERED_FROM_STDOUT_PREFIX}I added handling for the weekly limit to the client."
    assert classify_run_failure(text) is BlockKind.WORK


def test_a_succeeded_run_has_no_kind(db_session: Session, running_run):
    OrchestrationService(db_session).complete_run(
        running_run, status=RunStatus.SUCCEEDED, advance_workflow=False
    )
    assert db_session.get(AgentRun, running_run.id).failure_kind is None


def test_the_invariant_backfills_an_unkinded_failure(db_session: Session):
    workspace = make_workspace(db_session)
    unkinded = make_agent_run(
        db_session,
        workspace_id=workspace.id,
        run_code="RUN-UNKINDED",
        status=RunStatus.FAILED,
        stderr="",
        stdout="You've hit your session limit · resets 11:40am",
    )
    kinded = make_agent_run(
        db_session,
        workspace_id=workspace.id,
        run_code="RUN-KINDED",
        status=RunStatus.FAILED,
        stderr="3 tests failed",
        failure_kind=BlockKind.WORK,
    )
    make_agent_run(
        db_session, workspace_id=workspace.id, run_code="RUN-OK", status=RunStatus.SUCCEEDED
    )

    violations = failed_runs_without_a_kind(db_session)
    assert [v.subject_id for v in violations] == [unkinded.id]

    assert classify_failed_runs(db_session, violations) == 1
    db_session.refresh(unkinded)
    db_session.refresh(kinded)
    assert unkinded.failure_kind is BlockKind.HARNESS
    assert kinded.failure_kind is BlockKind.WORK
    assert failed_runs_without_a_kind(db_session) == []


def test_the_repair_rechecks_a_run_that_moved_since_detection(db_session: Session):
    workspace = make_workspace(db_session)
    run = make_agent_run(
        db_session,
        workspace_id=workspace.id,
        run_code="RUN-REQUEUED",
        status=RunStatus.FAILED,
        stderr="boom",
    )
    violations = failed_runs_without_a_kind(db_session)
    run.status = RunStatus.QUEUED  # requeued between detection and repair
    db_session.add(run)
    db_session.commit()
    assert classify_failed_runs(db_session, violations) == 0
    db_session.refresh(run)
    assert run.failure_kind is None


def test_the_invariant_is_registered_as_a_defect():
    assert FAILED_RUNS_HAVE_A_FAILURE_KIND.prevented_by.endswith(
        "::test_no_module_writes_run_status_directly"
    )


# ---- every pre-spawn failure is the control plane's, not the work's --------
#
# lg-workflow-integrity-3044: a missing workspace checkout, a CLI the OS would
# not start and a branch held by another checkout all read as WORK, and each
# earned a repair turn that could not start either (92 blocks on ~20 tickets
# in 30 days). The executor now builds every such text from a `run_failure`
# prefix; this enumerates its FAILED completions so a new one cannot go around.

_EXECUTOR = "agents/executors/cli.py"

#: The executor's FAILED completions whose text is computed after the CLI ran,
#: so it is the CLI's own account rather than a refusal before the spawn.
_POST_SPAWN_TEXTS = {
    "stderr": "the CLI's own stderr, after it exited",
    "msg": "agent_timeout_message, after the CLI was killed",
}


def _failed_completion_texts(tree: ast.Module) -> list[tuple[int, ast.expr]]:
    found = []
    for node in ast.walk(tree):
        if type(node) is not ast.Call or getattr(node.func, "attr", "") != "complete_run":
            continue
        keywords = {kw.arg: kw.value for kw in node.keywords}
        if "status" in keywords and _mentions_failed(keywords["status"]):
            found.append((node.lineno, keywords.get("stderr")))
    return found


def _leading_prefix(text: ast.expr | None) -> str:
    """The run_failure constant a `f"{PREFIX}{detail}"` text starts with, or ""."""
    if type(text) is not ast.JoinedStr or not text.values:
        return ""
    first = text.values[0]
    if type(first) is not ast.FormattedValue or type(first.value) is not ast.Name:
        return ""
    return first.value.id


def test_every_failure_the_executor_writes_before_the_spawn_names_a_harness_prefix():
    prefixes = {
        name
        for name, value in vars(run_failure).items()
        if name.endswith("_PREFIX") and value in PRE_SPAWN_FAILURE_PREFIXES
    }
    completions = _failed_completion_texts(_parse(_EXECUTOR))
    assert completions, "the scan found no FAILED completion in the executor"
    unclassified = [
        f"{_EXECUTOR}:{line} stderr={ast.unparse(text) if text is not None else None}"
        for line, text in completions
        if _leading_prefix(text) not in prefixes
        and not (type(text) is ast.Name and text.id in _POST_SPAWN_TEXTS)
    ]
    assert unclassified == [], unclassified


def test_the_scan_rejects_a_bare_exception_text():
    tree = parse_source(
        "def f(self, run, exc):\n"
        "    return self.orchestration.complete_run(\n"
        "        run, status=RunStatus.FAILED, stderr=str(exc)\n"
        "    )\n"
    )
    [(_, text)] = _failed_completion_texts(tree)
    assert _leading_prefix(text) == ""


@pytest.mark.parametrize("prefix", PRE_SPAWN_FAILURE_PREFIXES)
def test_every_pre_spawn_prefix_classifies_as_harness(prefix: str):
    assert classify_run_failure(f"{prefix}detail") is BlockKind.HARNESS


def test_the_invariant_reclassifies_a_pre_spawn_run_left_as_work(db_session: Session):
    workspace = make_workspace(db_session)
    run = make_agent_run(
        db_session,
        workspace_id=workspace.id,
        run_code="RUN-PRE-SPAWN",
        stage_key="plan",
        status=RunStatus.FAILED,
        stderr=f"{WORKSPACE_MISSING_PREFIX}/Users/x/workspace/tinkercg",
        failure_kind=BlockKind.WORK,
    )
    # A work failure that merely mentions the text is not one.
    make_agent_run(
        db_session,
        workspace_id=workspace.id,
        run_code="RUN-REAL-WORK",
        stage_key="plan",
        status=RunStatus.FAILED,
        stderr="3 tests failed",
        failure_kind=BlockKind.WORK,
    )

    violations = PRE_SPAWN_FAILURES_ARE_NOT_WORK.detect(db_session)
    assert [v.subject_id for v in violations] == [run.id]
    assert PRE_SPAWN_FAILURES_ARE_NOT_WORK.repair(db_session, violations) == 1

    db_session.refresh(run)
    assert run.failure_kind is BlockKind.HARNESS
    assert PRE_SPAWN_FAILURES_ARE_NOT_WORK.detect(db_session) == []
