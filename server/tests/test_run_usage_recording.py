"""Every AgentRun gets a non-UNKNOWN usage_status, or says why it has none.

lg-cycles-one-2849. 608 terminal rows in 60 days carried usage_status ''
(UNKNOWN): chat turns discarded the CLI transcript, external harnesses that
omitted usage left the column untouched, and never-spawned settles had no
recorder at all. These tests hold the seam that closes it: every module that
constructs an AgentRun is named in an explicit table, only the usage writers
may assign `.usage_status`, and each settle path that can finish without
figures reaches `record_usage` / `mark_usage_absent` / the complete_run
backstop.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest
from loregarden.agents.cli_invocation import CliInvocation
from loregarden.models.domain import AgentRun, RunStatus, RunUsageStatus
from loregarden.services.orchestration import OrchestrationService
from sqlmodel import Session
from tests.factories import make_agent_run, make_workspace
from tests.source_ast import PACKAGE, parse_source

#: How each production AgentRun( constructor's rows get a non-UNKNOWN status.
#: A new constructor missing from this table fails the census. `test-only`
#: covers factories used by the suite itself.
_AGENT_RUN_USAGE_WRITERS: dict[str, str] = {
    "services/agent_turn_runner.py": "usage_sink/record_usage",
    "services/baxter_chat_run_service.py": "usage_sink/record_usage",
    "services/branch_triage_run_service.py": "usage_sink/record_usage",
    "services/integration_merge_agent.py": "usage_sink/record_usage",
    "services/orchestration_run_start.py": "complete_run backstop",
    "services/stages/stage_ask.py": "record_usage",
    "services/triage_run_service.py": "usage_sink/record_usage",
    "testing/factories.py": "test-only factories",
    "testing/prod_shape_activity.py": "test-only prod-shape scenario; usage_status left at its default",
    "testing/prod_shape_cycles.py": "prod-shape seed sets usage_status in the constructor",
}

#: Modules allowed to assign `.usage_status =` directly. mark_usage_absent lives
#: in run_evidence.py; external_harness writes measured/unavailable from the
#: harness block; everything else must call one of those.
_USAGE_STATUS_ASSIGN_ALLOWLIST = frozenset(
    {
        "agents/executors/run_evidence.py",
        "agents/usage_absent.py",
        "agents/usage_record.py",
        "services/external_harness.py",
    }
)

#: Settle helpers that must reach a recorder before (or as) they finish a run.
#: The third field is a call name (or Name) the AST must see inside that function.
_SETTLE_PATHS_MUST_RECORD: tuple[tuple[str, str, str], ...] = (
    ("services/agent_turn_runner.py", "_run_permission_bridge", "record_usage"),
    ("services/agent_turn_runner.py", "_run_oneshot", "run_cli_agent_turn"),
    ("services/integration_merge_agent.py", "_run_agent", "run_cli_agent_turn"),
    ("services/orchestration.py", "complete_run", "backstop_unknown_as_not_run"),
)

#: Call sites that must pass usage_sink= into run_cli_agent_turn (AC3 / AC5).
_USAGE_SINK_CALLERS: tuple[tuple[str, str], ...] = (
    ("services/agent_turn_runner.py", "_run_oneshot"),
    ("services/integration_merge_agent.py", "_run_agent"),
)


def _rel(path: Path) -> str:
    return path.relative_to(PACKAGE).as_posix()


def _agent_run_constructor_modules(trees: dict[Path, ast.Module]) -> set[str]:
    found: set[str] = set()
    for path, tree in trees.items():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name == "AgentRun":
                found.add(_rel(path))
    return found


def _usage_status_assignments(tree: ast.Module) -> list[str]:
    """Every `x.usage_status = …` write in `tree`."""
    found: list[str] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(fn):
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if isinstance(target, ast.Attribute) and target.attr == "usage_status":
                    found.append(f"{fn.name}:{node.lineno}")
    return found


def _function_named(tree: ast.Module, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise AssertionError(f"no function named {name!r}")


def _calls_in(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    names: set[str] = set()
    for sub in ast.walk(fn):
        if not isinstance(sub, ast.Call):
            continue
        if isinstance(sub.func, ast.Attribute):
            names.add(sub.func.attr)
        elif isinstance(sub.func, ast.Name):
            names.add(sub.func.id)
    return names


def _mentions_name(fn: ast.FunctionDef | ast.AsyncFunctionDef, name: str) -> bool:
    return any(isinstance(node, ast.Name) and node.id == name for node in ast.walk(fn))


def _passes_keyword(
    fn: ast.FunctionDef | ast.AsyncFunctionDef, call_name: str, keyword: str
) -> bool:
    for sub in ast.walk(fn):
        if not isinstance(sub, ast.Call):
            continue
        called = (
            sub.func.attr if isinstance(sub.func, ast.Attribute) else getattr(sub.func, "id", "")
        )
        if called != call_name:
            continue
        if any(kw.arg == keyword for kw in sub.keywords):
            return True
    return False


def test_every_agent_run_writer_records_or_marks_usage(package_trees):
    """AC5 / AC6 prevented_by: every AgentRun( site is named, and settle paths record.

    Weakness this kills: adding a new AgentRun( constructor (or a settle helper)
    that never reaches record_usage / mark_usage_absent / the complete_run
    backstop, so UNKNOWN re-enters under a name the invariant cannot attribute.
    """
    constructors = _agent_run_constructor_modules(package_trees)
    missing = sorted(constructors - set(_AGENT_RUN_USAGE_WRITERS))
    assert not missing, (
        "These modules construct AgentRun( but are absent from "
        f"_AGENT_RUN_USAGE_WRITERS (name how the row gets a usage_status): {missing}"
    )
    stale = sorted(set(_AGENT_RUN_USAGE_WRITERS) - constructors)
    assert not stale, (
        f"These are listed in _AGENT_RUN_USAGE_WRITERS but no longer construct AgentRun(: {stale}"
    )

    by_rel = {_rel(path): tree for path, tree in package_trees.items()}
    for relative, function, expected in _SETTLE_PATHS_MUST_RECORD:
        tree = by_rel[relative]
        fn = _function_named(tree, function)
        called = _calls_in(fn)
        named = _mentions_name(fn, expected)
        assert expected in called or named, (
            f"{relative}::{function} must reach {expected!r} so the run cannot "
            f"finish as UNKNOWN; calls={sorted(called)}"
        )

    for relative, function in _USAGE_SINK_CALLERS:
        fn = _function_named(by_rel[relative], function)
        assert _passes_keyword(fn, "run_cli_agent_turn", "usage_sink"), (
            f"{relative}::{function} must pass usage_sink= into run_cli_agent_turn "
            "(same name/signature as lg-milestone-that-1428); a bare call leaves "
            "the chat/merge run UNKNOWN"
        )


def test_no_module_assigns_usage_status_outside_the_writers(package_trees):
    """AC5: `.usage_status =` is only legal on the named writers.

    Weakness this kills: a settle path stamping NOT_RUN/INTERRUPTED (or
    MEASURED) directly, bypassing mark_usage_absent / record_usage so the
    census cannot see the write and the invariant's prevented_by is a lie.
    """
    offenders: dict[str, list[str]] = {}
    for path, tree in package_trees.items():
        relative = _rel(path)
        if relative in _USAGE_STATUS_ASSIGN_ALLOWLIST:
            continue
        writes = _usage_status_assignments(tree)
        if writes:
            offenders[relative] = writes
    assert not offenders, (
        "Assign usage_status only in usage_absent.py / usage_record.py / "
        f"external_harness.py (or via mark_usage_absent): {offenders}"
    )


@pytest.mark.parametrize(
    "source",
    [
        "def f(run):\n    run.usage_status = RunUsageStatus.NOT_RUN\n",
        "def f(run, status):\n    run.usage_status = status\n",
    ],
)
def test_the_usage_status_scan_catches_a_direct_assignment(source: str):
    """Weakness: a scan that finds nothing anywhere proves nothing."""
    assert _usage_status_assignments(parse_source(source)), source


def test_run_usage_status_names_not_run_and_interrupted():
    """AC4: the two absent-usage statuses exist as distinct members.

    Weakness this kills: reusing UNAVAILABLE for never-spawned or interrupted
    runs (which would trip stage_transient_retry and bury real stream gaps).
    """
    assert hasattr(RunUsageStatus, "NOT_RUN"), "RunUsageStatus.NOT_RUN is missing"
    assert hasattr(RunUsageStatus, "INTERRUPTED"), "RunUsageStatus.INTERRUPTED is missing"
    assert RunUsageStatus.NOT_RUN.value == "not_run"
    assert RunUsageStatus.INTERRUPTED.value == "interrupted"
    assert RunUsageStatus.NOT_RUN is not RunUsageStatus.UNAVAILABLE
    assert RunUsageStatus.INTERRUPTED is not RunUsageStatus.UNKNOWN


def test_mark_usage_absent_writes_only_the_named_absent_status(db_session: Session):
    """AC4: mark_usage_absent is the only way to stamp NOT_RUN / INTERRUPTED.

    Weakness this kills: a helper that also clears/overwrites model/tokens, or
    that accepts MEASURED and silently no-ops, so a mis-routed caller looks
    green while leaving UNKNOWN.
    """
    import loregarden.agents.executors.run_evidence as run_evidence

    assert hasattr(run_evidence, "mark_usage_absent"), "mark_usage_absent is missing"
    mark_usage_absent = run_evidence.mark_usage_absent

    workspace = make_workspace(db_session)
    run = make_agent_run(
        db_session,
        workspace_id=workspace.id,
        run_code="RUN-ABSENT",
        status=RunStatus.RUNNING,
    )
    mark_usage_absent(db_session, run, why=RunUsageStatus.NOT_RUN)
    db_session.refresh(run)
    assert run.usage_status.value == "not_run"
    assert run.input_tokens is None

    live = make_agent_run(
        db_session,
        workspace_id=workspace.id,
        run_code="RUN-INTERRUPTED",
        status=RunStatus.RUNNING,
        handoff_pid=4242,
    )
    mark_usage_absent(db_session, live, why=RunUsageStatus.INTERRUPTED)
    db_session.refresh(live)
    assert live.usage_status.value == "interrupted"


def test_mark_usage_absent_refuses_a_measured_status(db_session: Session):
    """Weakness: accepting MEASURED/UNAVAILABLE here would let a caller skip
    record_usage and still look intentional."""
    import loregarden.agents.executors.run_evidence as run_evidence

    assert hasattr(run_evidence, "mark_usage_absent"), "mark_usage_absent is missing"
    workspace = make_workspace(db_session)
    run = make_agent_run(db_session, workspace_id=workspace.id, run_code="RUN-REFUSE")
    with pytest.raises((ValueError, TypeError)):
        run_evidence.mark_usage_absent(db_session, run, why=RunUsageStatus.MEASURED)


def test_complete_run_backstop_marks_never_spawned_as_not_run(db_session: Session):
    """AC4: a terminal complete_run with no prior recorder is NOT_RUN, not ''.

    Weakness this kills: only asserting status SUCCEEDED/FAILED and leaving
    usage_status UNKNOWN, which is the live shape of sibling-claim cancels and
    checkout failures. Also kills labelling a never-spawned run INTERRUPTED.
    """
    workspace = make_workspace(db_session)
    run = make_agent_run(
        db_session,
        workspace_id=workspace.id,
        run_code="RUN-NEVER-SPAWNED",
        stage_key="implement",
        status=RunStatus.RUNNING,
    )
    assert run.usage_status is RunUsageStatus.UNKNOWN

    OrchestrationService(db_session).complete_run(
        run,
        status=RunStatus.CANCELLED,
        stderr="Sibling tickets claim the same files",
        advance_workflow=False,
    )
    stored = db_session.get(AgentRun, run.id)
    assert stored.usage_status is not RunUsageStatus.UNKNOWN
    assert stored.usage_status.value == "not_run"
    assert stored.usage_status.value != "interrupted"


def test_run_cli_agent_turn_accepts_usage_sink_and_fires_it_with_invocation_and_stdout(
    tmp_path, monkeypatch
):
    """AC3 / AC5 per-caller: the sink receives (CliInvocation, stdout), not a void.

    Weakness this kills: adding a `usage_sink=` parameter that is never called,
    or called with only stdout, so a later merge with lg-milestone-that-1428
    looks textually compatible while the chat recorder still never runs.
    """
    import loregarden.services.cli_agent_runner as cli_agent_runner
    from loregarden.services.cli_agent_runner import CliAgentProfile, run_cli_agent_turn

    repo = tmp_path / "repo"
    repo.mkdir()
    from loregarden.models.domain import Workspace

    ws = Workspace(slug="sink-ws", name="sink", repo_path=str(repo))
    profile = CliAgentProfile(
        agent_id="triage",
        assistant_label="Triage",
        cli_label="Triage",
        stub_env="LOREGARDEN_TRIAGE_STUB_RESPONSE",
        timeout_env="LOREGARDEN_TRIAGE_TIMEOUT_SECONDS",
        tmp_prefix="triage-",
        reply_cap=50_000,
        judged_on_work=False,
    )
    envelope = (
        '{"type":"result","subtype":"success","result":"ok",'
        '"usage":{"input_tokens":3,"output_tokens":1,'
        '"cache_read_input_tokens":0,"cache_creation_input_tokens":0},'
        '"modelUsage":{"claude-opus-5":{"outputTokens":1,'
        '"canonicalModel":"claude-opus-5"}}}\n'
    )
    seen: list[tuple[object, str]] = []

    class _Proc:
        returncode = 0
        stdin = None
        stderr = None
        stdout = None

        def communicate(self, timeout=None):
            return (envelope.encode(), b"")

        def kill(self) -> None:
            return None

    monkeypatch.setattr(
        cli_agent_runner,
        "build_triage_invocation",
        lambda **kwargs: CliInvocation(
            argv=["claude", "-p"],
            adapter="claude",
            model="claude-opus-5",
            cwd=str(repo),
        ),
    )
    monkeypatch.setattr(cli_agent_runner.subprocess, "Popen", lambda *a, **k: _Proc())
    monkeypatch.setattr(cli_agent_runner, "get_agent", lambda _id: {"mcp_tools": []})
    monkeypatch.setattr(cli_agent_runner, "resolve_agent_timeout", lambda *_a, **_k: 30)
    monkeypatch.setattr(cli_agent_runner, "extract_triage_reply", lambda _out: "ok")

    def sink(invocation: CliInvocation, stdout: str) -> None:
        seen.append((invocation, stdout))

    # Signature permanence with 1428: same name and Callable[[CliInvocation, str], None].
    sig = inspect.signature(run_cli_agent_turn)
    assert "usage_sink" in sig.parameters

    reply = run_cli_agent_turn(
        profile,
        workspace=ws,
        prompt="hi",
        adapter="claude",
        usage_sink=sink,
    )
    assert reply == "ok"
    assert len(seen) == 1
    invocation, stdout = seen[0]
    assert isinstance(invocation, CliInvocation)
    assert invocation.adapter == "claude"
    assert "input_tokens" in stdout
    assert stdout == envelope or envelope.strip() in stdout


def test_terminal_runs_have_a_usage_status_invariant_is_registered():
    """AC6: the report-only DEFECT invariant is on the registry with the census.

    Weakness this kills: registering a detector that repairs (hiding writers) or
    pointing prevented_by at a test that does not exist / has the wrong name.
    """
    import importlib

    from loregarden.services.invariant_registry import INVARIANTS

    mod = importlib.import_module("loregarden.services.runs.run_usage_invariant")
    invariant = getattr(mod, "TERMINAL_RUNS_HAVE_A_USAGE_STATUS", None)
    assert invariant is not None, "TERMINAL_RUNS_HAVE_A_USAGE_STATUS is missing"
    assert invariant.name == "terminal_runs_have_a_usage_status"
    assert invariant.repair is None
    assert invariant.unrepaired_action
    assert (
        invariant.prevented_by == "server/tests/test_run_usage_recording.py"
        "::test_every_agent_run_writer_records_or_marks_usage"
    )
    assert any(inv.name == "terminal_runs_have_a_usage_status" for inv in INVARIANTS)


def test_usage_sink_fires_on_cli_turn_timeout_with_partial_stdout(tmp_path, monkeypatch):
    """AC3 break: a sink that only runs on returncode==0 still drops timeout turns.

    Weakness this kills: wiring usage_sink on the success path only, so a
    CliTurnTimeout with partial stdout leaves the owner_run UNKNOWN — the same
    gap the live lease-expired / interrupted rows already show.
    """
    import loregarden.services.cli_agent_runner as cli_agent_runner
    from loregarden.models.domain import Workspace
    from loregarden.services.cli_agent_runner import (
        CliAgentProfile,
        CliTurnTimeout,
        run_cli_agent_turn,
    )

    repo = tmp_path / "repo-timeout"
    repo.mkdir()
    ws = Workspace(slug="sink-timeout", name="sink", repo_path=str(repo))
    profile = CliAgentProfile(
        agent_id="triage",
        assistant_label="Triage",
        cli_label="Triage",
        stub_env="LOREGARDEN_TRIAGE_STUB_RESPONSE",
        timeout_env="LOREGARDEN_TRIAGE_TIMEOUT_SECONDS",
        tmp_prefix="triage-",
        reply_cap=50_000,
        judged_on_work=False,
    )
    partial = '{"type":"result","usage":{"input_tokens":9,"output_tokens":1,'
    partial += '"cache_read_input_tokens":0,"cache_creation_input_tokens":0},'
    partial += '"modelUsage":{"claude-opus-5":{"outputTokens":1,'
    partial += '"canonicalModel":"claude-opus-5"}}}\n'
    seen: list[tuple[object, str]] = []

    class _Proc:
        returncode = None
        stdin = None
        stderr = None
        stdout = None

        def communicate(self, timeout=None):
            import subprocess

            raise subprocess.TimeoutExpired(cmd=["claude"], timeout=1)

        def kill(self) -> None:
            self.returncode = -9

        def communicate_after_kill(self):
            return (partial.encode(), b"")

    real_popen_proc = _Proc()

    def fake_popen(*a, **k):
        return real_popen_proc

    def fake_communicate(self, timeout=None):
        if self.returncode == -9:
            return (partial.encode(), b"")
        import subprocess

        raise subprocess.TimeoutExpired(cmd=["claude"], timeout=1)

    real_popen_proc.communicate = fake_communicate.__get__(real_popen_proc, _Proc)

    monkeypatch.setattr(
        cli_agent_runner,
        "build_triage_invocation",
        lambda **kwargs: CliInvocation(
            argv=["claude", "-p"], adapter="claude", model="claude-opus-5", cwd=str(repo)
        ),
    )
    monkeypatch.setattr(cli_agent_runner.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(cli_agent_runner, "get_agent", lambda _id: {"mcp_tools": []})
    monkeypatch.setattr(cli_agent_runner, "resolve_agent_timeout", lambda *_a, **_k: 1)

    def sink(invocation: CliInvocation, stdout: str) -> None:
        seen.append((invocation, stdout))

    with pytest.raises(CliTurnTimeout):
        run_cli_agent_turn(
            profile,
            workspace=ws,
            prompt="hi",
            adapter="claude",
            usage_sink=sink,
        )
    assert len(seen) == 1
    assert "input_tokens" in seen[0][1]
