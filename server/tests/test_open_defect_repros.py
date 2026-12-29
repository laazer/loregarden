"""Runnable reproductions for defects that are open right now.

Why this module exists (674). Seven gate tickets were worked in one session and
the same arc repeated on every one: the description was directionally right, the
defect was often already fixed or smaller than stated, and the real finding only
appeared when the gate was actually exercised. The measured cause is that a
ticket records a claim and nothing re-tests the claim before someone acts on it.

The clearest case: 591 and 592 were filed at 04:29 on 2026-08-30 by a review of
577, and fixed by 577's *own* later rounds in commit 60d74df two days later.
Nothing closed them, so they sat in `backlog` until someone re-derived the answer
by hand five days on. The reviews had already done the work — their bodies say
"Exercised (scratch repo, committed src/loop_a.py -> loop_b.py)" — but as prose,
which only a careful human re-run can cash in.

So: the reproduction lives here, as a test, and it asserts the **correct**
behaviour. While the defect is open the test fails, `xfail` absorbs that, and the
suite stays green. The moment anyone fixes the defect — including the parent
branch's own next round — pytest reports XPASS, `strict=True` turns that into a
failure, and whoever fixed it must close the ticket and drop the marker.

That is the whole mechanism. No scheduled sweep, no new tooling: a fix that
lands anywhere cannot quietly leave its ticket open, because the existing suite
goes red.

Rules for this module:

- Assert the behaviour the gate *should* have, never the defect. A test that
  asserts the bug is present passes forever and has to be deleted by hand.
- `strict=True` always. A non-strict xfail that starts passing is silent, which
  is the failure mode being fixed.
- `reason` names the ticket. That is the link back, and it is what the person
  seeing XPASS needs.
- When a repro starts passing: close the ticket, delete the test from here, and
  move it into the suite that covers that surface permanently.
- **Build the fixture in a pytest fixture, never inside the test body.** `xfail`
  absorbs failures in the call phase, so a repro whose setup is broken looks
  exactly like a healthy open defect. That is not hypothetical: the first
  version of this module built its repository inside the test, with a `git init`
  whose `cwd` did not exist yet. Both repros failed at setup, both reported
  XFAIL, and the module proved nothing while looking green. A setup failure in a
  fixture is reported as an ERROR, which `xfail` does not swallow.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple
from unittest.mock import patch

import pytest
from loregarden.config import settings
from loregarden.models.domain import (
    AgentRun,
    AgentTransport,
    Artifact,
    BlockKind,
    ProcessState,
    RunStatus,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
    Worktree,
    WorktreeState,
)
from loregarden.services.artifact_service import list_ticket_artifacts
from loregarden.services.block_classification import classify_block_message
from loregarden.services.gates.gate_runner import _run_command
from loregarden.services.process_identity import liveness, record_process_identity
from loregarden.services.runs import run_resupervise
from loregarden.services.runs.run_output_files import paths_for
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.worktree_service import WorktreeService
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session
from tests.repo_paths import OWN_CHECKOUT_ROOT

_SCRIPTS = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts"
PY_ORGANIZATION_GATE = [sys.executable, str(_SCRIPTS / "py_organization_check.py")]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=_scrubbed())


def _scrubbed() -> dict:
    env = dict(os.environ)
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(name, None)
    return env


def _repo(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    _git(tmp_path, "init", "-q", "-b", "main", ".")
    _git(tmp_path, "config", "user.email", "t@example.invalid")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "base.py").write_text("x = 1\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "checkout", "-q", "-b", "ticket-branch")
    return tmp_path


def _run(gate: list[str], repo: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*gate, "--repo", str(repo), *extra],
        capture_output=True,
        text=True,
        timeout=60,
        env=_scrubbed(),
    )


def _out(result: subprocess.CompletedProcess) -> str:
    return f"{result.stdout}\n{result.stderr}"


@pytest.fixture
def repo_with_symlinked_parent(tmp_path: Path) -> Path:
    """587's repository. A fixture, so a broken setup ERRORs instead of XFAILing."""
    outside = tmp_path / "outside" / "dir"
    outside.mkdir(parents=True)
    (outside / "x.py").write_text("import subprocess\n")
    repo = _repo(tmp_path / "repo")
    (repo / "src" / "dir").symlink_to(outside)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "directory symlink")
    return repo


@pytest.mark.xfail(
    strict=True,
    reason=(
        "lg-improved-memory-587 — open. `located_path` resolves the parent, so when the "
        "parent is itself a link out of the repository the located path is already "
        "outside, the escape guard never fires, and the foreign file is graded."
    ),
)
def test_a_source_under_a_symlinked_parent_directory_is_refused(
    repo_with_symlinked_parent: Path,
) -> None:
    """587: the guard compares located-inside against resolved-outside.

    Verified live on 2026-09-05: `exit=0`, `Python organization checks passed.`
    over a file that lives outside the repository entirely.
    """
    repo = repo_with_symlinked_parent

    result = _run(PY_ORGANIZATION_GATE, repo, str(repo / "src" / "dir" / "x.py"))

    assert result.returncode != 0, _out(result)
    assert "outside the repository" in _out(result), _out(result)


@pytest.fixture
def repo_with_ignored_link(tmp_path: Path) -> Path:
    """593's repository. Same reason as above: setup belongs in a fixture."""
    repo = _repo(tmp_path / "repo")
    (repo / ".gitignore").write_text(".env.py\n")
    (repo / ".env.py").write_text(
        'AWS_SECRET_KEY = "SENTINEL"\n\n\ndef leak(payload):\n    return isinstance(payload, dict)\n'
    )
    (repo / "src" / "pkg" / "envleak.py").symlink_to(repo / ".env.py")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "link to an ignored file")
    return repo


@pytest.mark.xfail(
    strict=True,
    reason=(
        "lg-improved-memory-593 — open. The boundary is the repository *directory*, not "
        "its tracked content, so a committed link to a gitignored file is graded and its "
        "structure printed."
    ),
)
def test_a_link_to_an_untracked_file_is_not_graded(repo_with_ignored_link: Path) -> None:
    """593: an untracked, gitignored file reaches stdout through an in-repo path.

    Verified live on 2026-09-05: a link to a gitignored `.env.py` holding a
    secret produced `envleak.py:5: isinstance(..., dict)` on stdout — the line
    numbers and structure of a file git is deliberately not tracking, in the CI
    log and the stage transcript.
    """
    repo = repo_with_ignored_link

    result = _run(PY_ORGANIZATION_GATE, repo, "--scope", "worktree", "--base", "main")

    # Not "did it fail" — it fails today, by reporting the contents. The claim is
    # that the untracked file's structure must not be read out at all.
    assert "isinstance" not in _out(result), _out(result)


@pytest.fixture
def gate_warning_on_stderr_finding_on_stdout(tmp_path: Path) -> Path:
    """A gate command shaped like `uv run <check>` with a stray VIRTUAL_ENV:
    uv warns on stderr, the check prints its finding on stdout and exits 1."""
    script = tmp_path / "gate.py"
    script.write_text(
        "import sys\n"
        "print('src/a.py:3: isinstance is forbidden')\n"
        "print('warning: `VIRTUAL_ENV=/x/.venv` does not match', file=sys.stderr)\n"
        "sys.exit(1)\n"
    )
    return script


@pytest.mark.xfail(
    strict=True,
    reason="unfiled — open: a failed gate records `stderr or stdout`, so a stderr "
    "warning (uv's VIRTUAL_ENV mismatch) replaces the finding on stdout",
)
def test_a_failed_gate_keeps_the_finding_printed_on_stdout(
    gate_warning_on_stderr_finding_on_stdout: Path,
) -> None:
    result = _run_command(
        f"{sys.executable} {gate_warning_on_stderr_finding_on_stdout}",
        gate_warning_on_stderr_finding_on_stdout.parent,
    )

    assert not result.ok
    assert "isinstance is forbidden" in result.message


#: The blocking message `settle_stage_after_failed_completion` wrote for
#: lg-run-durability-679's passing test-design run on 2026-10-08, trimmed of the
#: SQL parameters.
_LOCKED_COMPLETION = (
    "Run completion failed: (sqlite3.OperationalError) database is locked\n"
    "[SQL: UPDATE artifacts SET run_id=?, content_json=?, created_at=? WHERE artifacts.id = ?]\n"
    "(Background on this error at: https://sqlalche.me/e/20/e3q8)"
)


@pytest.fixture
def run_whose_identity_ps_could_not_read(db_session) -> AgentRun:
    """A run recorded while `ps` would not answer about its pid.

    The loaded-machine condition of lg-run-durability-679, made deterministic:
    `subprocess.run` raises `TimeoutExpired` across the write, so `identify`
    answers UNKNOWN and `record_process_identity` has no stamp to store.

    In a fixture, not the test body, because `xfail` absorbs call-phase
    failures: a broken setup here would report XFAIL and prove nothing.
    """
    ticket = TicketService(db_session).create_ticket(
        workspace_slug="loregarden",
        title="unknown identity at spawn",
        work_item_type=WorkItemType.MILESTONE,
    )
    run = AgentRun(
        run_code="rc_unknown_identity",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        status=RunStatus.RUNNING,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)

    def times_out(args, *rest, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    with patch("loregarden.services.process_identity.subprocess.run", times_out):
        record_process_identity(run.id, os.getpid())

    db_session.expire_all()
    return db_session.get(AgentRun, run.id)


@pytest.mark.xfail(
    strict=True,
    reason='lg-run-durability-679 — open: record_process_identity stores "" on an UNKNOWN '
    "reading and liveness() short-circuits that to GONE without probing; see the spec "
    "document R5 for the full defect and the two candidate fixes",
)
def test_a_run_whose_identity_could_not_be_read_is_unknown_not_gone(
    run_whose_identity_ps_could_not_read: AgentRun,
) -> None:
    """AC1's own sentence, on the write side.

    `identify` distinguishes "could not tell" from "gone"; the stored column
    does not. A `ps` that times out at the moment a run is spawned therefore
    makes that run permanently unadoptable: every consumer reads GONE, so no
    UNKNOWN branch fires, `runs_to_spare` will not spare it, the boot reaper
    fails it, and `_watch` never renews. The process is alive the whole time.
    """
    stored = run_whose_identity_ps_could_not_read

    assert stored.agent_pid == os.getpid()
    assert liveness(stored.agent_pid, stored.agent_pid_identity) is ProcessState.UNKNOWN


@pytest.mark.xfail(
    strict=True,
    reason="lg-run-durability-906 — open: a transient SQLite lock in the completion tail "
    "is classified as a work block, and the settle offers no repair",
)
def test_a_locked_database_in_run_completion_is_not_a_work_block() -> None:
    assert classify_block_message(_LOCKED_COMPLETION) is BlockKind.HARNESS


class _ShortenedRow(NamedTuple):
    """One shortened feed row, and what it says about its own size."""

    content_bytes: int
    content_shown_bytes: int
    truncated: bool


@pytest.fixture
def compact_oversized_feed_row(db_session: Session) -> _ShortenedRow:
    """One artifact row whose stored text is compact, read back through the feed.

    1,200 keys is the smallest round count that crosses the threshold: default
    separators (`", "` / `": "`) add two bytes per key over the compact ones, so
    the row re-encodes 2,399 bytes larger than it was stored. 1,100 keys does not
    reproduce (stored 13,191, re-encoded 15,390, never shortened).

    Built here and not in the test body, per this module's rules: a feed that
    raised, or a row the bound declined to shorten, would otherwise read as a
    healthy open defect instead of the broken repro it would be.
    """
    workspace = Workspace(slug="ws-compact-row", name="Compact row", repo_path="/tmp")
    db_session.add(workspace)
    db_session.commit()
    db_session.refresh(workspace)
    ticket = Ticket(
        external_id="compact-row-1",
        title="Compact row",
        state=TicketState.IN_PROGRESS,
        workspace_id=workspace.id,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)

    raw = json.dumps({f"k{i:04d}": i for i in range(1200)}, separators=(",", ":"))
    db_session.add(Artifact(ticket_id=ticket.id, kind="context", title="compact", content_json=raw))
    db_session.commit()

    rows = list_ticket_artifacts(db_session, ticket.id)["items"]
    assert len(rows) == 1, "the fixture must produce exactly the row under test"
    row = rows[0]
    assert row.get("content_truncated") is True, (
        "the row must be shortened for this to mean anything"
    )
    return _ShortenedRow(
        content_bytes=row["content_bytes"],
        content_shown_bytes=row["content_shown_bytes"],
        truncated=True,
    )


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason=(
        "unfiled — open: surfaced by lg-milestone-that-1424's test-break stage. "
        "`loregarden_create_ticket` refused the filing (that ticket already holds the maximum "
        "five findings awaiting a scope decision), so the finding lives here and in that "
        "stage's report until a person files it. `content_bytes` is the STORED text "
        "(artifact_service.py:1389) and `content_shown_bytes` is the bounded content "
        "RE-ENCODED with default separators (:1403), so a row stored with compact separators "
        "re-encodes larger than it was stored: measured 14,491 stored against 16,380 shown. "
        "The reader's status line then reads 'Showing the first 16.4 KB — loading all "
        "14.5 KB', and AC11's partial tag says the same inversion. It is NOT an unmet 1424 "
        "criterion — AC4 defines both fields exactly as implemented, and "
        "test_a_row_over_the_limit_only_as_stored_text_is_not_shortened covers the opposite "
        "direction on purpose. No in-app writer reaches it: every write goes through "
        "OrchestrationCallbacks.attach_artifact with json.dumps(content), whose default "
        "separators make stored >= re-encoded. A direct insert, an importer, or a future "
        "writer choosing compact separators does. The fix is a decision about what the Size "
        "column means, not a clamp: clamping shown to total trades one wrong number for "
        "another."
    ),
)
def test_a_shortened_feed_row_never_claims_more_than_it_stores(
    compact_oversized_feed_row: _ShortenedRow,
) -> None:
    """The correct behaviour: a row cannot show more of itself than it has.

    Both numbers the operator is shown come from this one row, and the whole
    point of the pair is the sentence "showing the first X of Y". Y < X makes
    that sentence false on the one surface built to answer "am I looking at the
    whole of this output, or only its beginning?".
    """
    row = compact_oversized_feed_row

    assert row.content_shown_bytes <= row.content_bytes, (
        f"the row says it shows {row.content_shown_bytes} bytes of a stored {row.content_bytes}"
    )


@pytest.fixture
def adopted_run_with_no_ticket(db_session: Session, tmp_path, monkeypatch) -> AgentRun:
    """A workspace-scoped RUNNING run whose agent exited non-zero while no server watched."""
    monkeypatch.setattr(settings, "run_log_dir", tmp_path / "run-logs")
    (tmp_path / "run-logs").mkdir()
    workspace = Workspace(slug="no-ticket-runs", name="No ticket", repo_path=str(tmp_path))
    db_session.add(workspace)
    db_session.commit()
    run = AgentRun(
        workspace_id=workspace.id,
        ticket_id=None,
        run_code="run_noticket1",
        agent_id="baxter",
        stage_key="",
        status=RunStatus.RUNNING,
        agent_pid=4242,
        agent_pid_identity="a start time no later pid can wear",
        agent_transport=AgentTransport.FILE,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    paths = paths_for(run.run_code, run.id)
    paths.out.write_text("it broke\n", encoding="utf-8")
    paths.err.write_text("Traceback: workspace scan\n", encoding="utf-8")
    paths.rc.write_text("2", encoding="utf-8")
    return run


@pytest.mark.xfail(
    strict=True,
    raises=IntegrityError,
    reason="lg-run-durability-2826 — open: the resumed log streamer inserts a LOG artifact "
    "with ticket_id NULL before _complete's no-ticket branch can settle the run",
)
def test_a_reattached_run_with_no_ticket_is_settled(
    db_session: Session, adopted_run_with_no_ticket: AgentRun
) -> None:
    with patch.object(run_resupervise, "liveness", return_value=ProcessState.GONE):
        run_resupervise.resupervise(adopted_run_with_no_ticket.id, interval_seconds=0)

    db_session.expire_all()
    run = db_session.get(AgentRun, adopted_run_with_no_ticket.id)
    assert run.status is RunStatus.FAILED
    assert "Traceback: workspace scan" in run.stderr


# --- lg-cycles-one-2849: usage_status UNKNOWN at writers -----------------------


_CLAUDE_MEASURED_ENVELOPE = json.dumps(
    {
        "type": "result",
        "subtype": "success",
        "result": "ok",
        "usage": {
            "input_tokens": 11,
            "output_tokens": 7,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 100,
        },
        "modelUsage": {
            "claude-opus-5": {"outputTokens": 7, "canonicalModel": "claude-opus-5"},
        },
    }
)


class _ChatUsageFixture(NamedTuple):
    session: Session
    workspace: Workspace
    run: AgentRun


@pytest.fixture
def chat_owner_run_ready(db_session: Session, tmp_path: Path) -> _ChatUsageFixture:
    """An owner AgentRun for a manage_run=False chat turn, with a real checkout."""
    repo = tmp_path / "chat-usage-repo"
    repo.mkdir()
    (repo / "README.md").write_text("chat usage\n", encoding="utf-8")
    workspace = Workspace(
        slug="chat-usage-ws",
        name="Chat usage",
        repo_path=str(repo),
    )
    db_session.add(workspace)
    db_session.commit()
    db_session.refresh(workspace)
    run = AgentRun(
        run_code="run_chat_usage",
        workspace_id=workspace.id,
        agent_id="triage",
        stage_key="triage",
        status=RunStatus.RUNNING,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    assert run.usage_status == "" or run.usage_status.value == ""
    return _ChatUsageFixture(session=db_session, workspace=workspace, run=run)


@pytest.fixture
def oneshot_chat_turn_with_measured_envelope(
    chat_owner_run_ready: _ChatUsageFixture, monkeypatch
) -> _ChatUsageFixture:
    """Drive `_run_oneshot` with a Claude result envelope on stdout; setup in fixture."""
    from loregarden.agents.cli_invocation import CliInvocation
    from loregarden.services import agent_turn_runner, cli_agent_runner
    from loregarden.services.agent_turn_runner import AgentTurnRequest, _run_oneshot
    from loregarden.services.cli_agent_runner import CliAgentProfile

    fixture = chat_owner_run_ready

    class _Proc:
        returncode = 0
        stdin = None
        stderr = None
        stdout = None

        def communicate(self, timeout=None):
            return (_CLAUDE_MEASURED_ENVELOPE.encode(), b"")

        def kill(self) -> None:
            return None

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
    monkeypatch.delenv(profile.stub_env, raising=False)
    monkeypatch.setattr(
        cli_agent_runner,
        "build_triage_invocation",
        lambda **kwargs: CliInvocation(
            argv=["claude", "-p"],
            adapter="claude",
            model="claude-opus-5",
            cwd=fixture.workspace.repo_path,
        ),
    )
    monkeypatch.setattr(cli_agent_runner.subprocess, "Popen", lambda *a, **k: _Proc())
    monkeypatch.setattr(cli_agent_runner, "get_agent", lambda _id: {"mcp_tools": []})
    monkeypatch.setattr(cli_agent_runner, "resolve_agent_timeout", lambda *_a, **_k: 30)
    monkeypatch.setattr(cli_agent_runner, "extract_triage_reply", lambda _out: "ok")
    monkeypatch.setattr(agent_turn_runner, "lease_renewal", lambda _id: patch.object)

    # lease_renewal is a context manager; replace with a no-op CM.
    from contextlib import nullcontext

    monkeypatch.setattr(agent_turn_runner, "lease_renewal", lambda _id: nullcontext())

    _run_oneshot(
        AgentTurnRequest(
            session=fixture.session,
            workspace=fixture.workspace,
            prompt="say ok",
            profile=profile,
            agent={"mcp_tools": []},
            intent="execute",
            adapter="claude",
            stage_key="triage",
            agent_id="triage",
            run_id=fixture.run.id,
            manage_run=False,
        ),
        read_only=False,
        adapter="claude",
    )
    fixture.session.refresh(fixture.run)
    return fixture


@pytest.fixture
def permission_bridge_chat_turn_with_measured_envelope(
    chat_owner_run_ready: _ChatUsageFixture, monkeypatch
) -> _ChatUsageFixture:
    """Drive `_run_permission_bridge` with a measured Claude envelope on BridgeResult."""
    from contextlib import nullcontext

    from loregarden.agents.cli_invocation import CliInvocation
    from loregarden.agents.executors.bridge_state import BridgeResult
    from loregarden.services import agent_turn_runner
    from loregarden.services.agent_turn_runner import AgentTurnRequest, _run_permission_bridge
    from loregarden.services.cli_agent_runner import CliAgentProfile

    fixture = chat_owner_run_ready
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
    invocation = CliInvocation(
        argv=["claude", "-p"],
        adapter="claude",
        model="claude-opus-5",
        cwd=fixture.workspace.repo_path,
    )
    monkeypatch.delenv(profile.stub_env, raising=False)
    monkeypatch.setattr(agent_turn_runner, "lease_renewal", lambda _id: nullcontext())
    monkeypatch.setattr(
        agent_turn_runner,
        "build_interactive_invocation",
        lambda **kwargs: invocation,
    )
    monkeypatch.setattr(
        agent_turn_runner,
        "resolve_model_for_adapter",
        lambda *_a, **_k: "claude-opus-5",
    )
    monkeypatch.setattr(
        agent_turn_runner,
        "resolve_effort_for_adapter",
        lambda *_a, **_k: "high",
    )
    monkeypatch.setattr(agent_turn_runner, "resolve_agent_timeout", lambda *_a, **_k: 30)
    monkeypatch.setattr(
        agent_turn_runner.PermissionBridgeRunner,
        "run",
        lambda self, **kwargs: BridgeResult(
            status=RunStatus.SUCCEEDED,
            stdout=_CLAUDE_MEASURED_ENVELOPE,
            stderr="",
        ),
    )
    monkeypatch.setattr(agent_turn_runner, "extract_triage_reply", lambda _out: "ok")
    monkeypatch.setattr(
        agent_turn_runner,
        "_resolve_turn_root",
        lambda request, run: Path(fixture.workspace.repo_path),
    )

    _run_permission_bridge(
        AgentTurnRequest(
            session=fixture.session,
            workspace=fixture.workspace,
            prompt="say ok",
            profile=profile,
            agent={"mcp_tools": [], "mcp_enabled": True},
            intent="execute",
            adapter="claude",
            stage_key="triage",
            agent_id="triage",
            run_id=fixture.run.id,
            manage_run=False,
        )
    )
    fixture.session.refresh(fixture.run)
    return fixture


def test_oneshot_chat_turn_records_measured_usage_on_owner_run(
    oneshot_chat_turn_with_measured_envelope: _ChatUsageFixture,
) -> None:
    """AC3/AC8: oneshot chat turn → owner_run MEASURED with matching counts."""
    from loregarden.models.domain import RunUsageStatus

    run = oneshot_chat_turn_with_measured_envelope.run
    assert run.usage_status is RunUsageStatus.MEASURED
    assert run.model == "claude-opus-5"
    assert run.input_tokens == 11
    assert run.output_tokens == 7
    assert run.cache_read_tokens == 100


def test_permission_bridge_chat_turn_records_measured_usage_on_owner_run(
    permission_bridge_chat_turn_with_measured_envelope: _ChatUsageFixture,
) -> None:
    """AC3/AC8: permission_bridge chat turn → owner_run MEASURED with matching counts."""
    from loregarden.models.domain import RunUsageStatus

    run = permission_bridge_chat_turn_with_measured_envelope.run
    assert run.usage_status is RunUsageStatus.MEASURED
    assert run.model == "claude-opus-5"
    assert run.input_tokens == 11
    assert run.output_tokens == 7
    assert run.cache_read_tokens == 100


@pytest.fixture
def external_run_with_usage_omitted(db_session: Session) -> AgentRun:
    """An external_harness run settled with usage=None (harness omitted the block)."""
    from loregarden.models.domain import ExternalHarness, RunUsageStatus
    from loregarden.services.external_harness import _record_external_usage

    workspace = Workspace(slug="ext-omit", name="ext", repo_path="/tmp")
    db_session.add(workspace)
    db_session.commit()
    run = AgentRun(
        run_code="run_ext_omit",
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        stage_key="implement",
        status=RunStatus.RUNNING,
        external_harness=ExternalHarness.CLAUDE_CODE,
        model="claude-opus-5-5",
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    assert run.usage_status is RunUsageStatus.UNKNOWN
    _record_external_usage(db_session, run, usage=None, changed_paths=None)
    db_session.refresh(run)
    return run


def test_external_harness_omit_usage_is_unavailable_not_unknown(
    external_run_with_usage_omitted: AgentRun,
) -> None:
    """AC2/AC8: harness omitted usage → UNAVAILABLE, never UNKNOWN."""
    from loregarden.models.domain import RunUsageStatus

    run = external_run_with_usage_omitted
    assert run.usage_status is RunUsageStatus.UNAVAILABLE
    assert run.usage_status is not RunUsageStatus.UNKNOWN
    assert run.usage_status.value != ""


@pytest.fixture
def never_spawned_stage_run_completed(db_session: Session) -> AgentRun:
    """A stage AgentRun closed by complete_run with no CLI turn ever spawned."""
    from loregarden.models.domain import RunUsageStatus
    from loregarden.services.orchestration import OrchestrationService

    workspace = Workspace(slug="never-spawn", name="never", repo_path="/tmp")
    db_session.add(workspace)
    db_session.commit()
    run = AgentRun(
        run_code="run_never_spawn",
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        stage_key="implement",
        status=RunStatus.RUNNING,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    assert run.usage_status is RunUsageStatus.UNKNOWN
    OrchestrationService(db_session).complete_run(
        run,
        status=RunStatus.CANCELLED,
        stderr="Sibling tickets claim the same files",
        advance_workflow=False,
    )
    db_session.refresh(run)
    return run


def test_never_spawned_stage_settle_is_not_run_not_unknown(
    never_spawned_stage_run_completed: AgentRun,
) -> None:
    """AC4/AC8: never-spawned complete_run → NOT_RUN, never UNKNOWN."""
    from loregarden.models.domain import RunUsageStatus

    run = never_spawned_stage_run_completed
    # Compare by value so the failure names the empty string today, not a missing
    # enum member — NOT_RUN lands with the implement change.
    assert run.usage_status is not RunUsageStatus.UNKNOWN
    assert run.usage_status.value == "not_run"


@pytest.fixture
def planted_terminal_unknown_run(db_session: Session) -> AgentRun:
    """A SUCCEEDED row with usage_status UNKNOWN, created at/after the invariant since."""
    from datetime import datetime, timedelta, timezone

    from loregarden.models.domain import RunUsageStatus
    from loregarden.services.runs.run_usage_invariant import TERMINAL_RUNS_HAVE_A_USAGE_STATUS

    since = TERMINAL_RUNS_HAVE_A_USAGE_STATUS.since
    created = datetime(since.year, since.month, since.day, tzinfo=timezone.utc) + timedelta(hours=1)
    workspace = Workspace(slug="planted-unknown", name="planted", repo_path="/tmp")
    db_session.add(workspace)
    db_session.commit()
    run = AgentRun(
        run_code="run_planted_unknown",
        workspace_id=workspace.id,
        agent_id="triage",
        stage_key="triage",
        status=RunStatus.SUCCEEDED,
        usage_status=RunUsageStatus.UNKNOWN,
        finished_at=created,
        created_at=created,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return run


def test_usage_status_invariant_detects_a_planted_terminal_unknown(
    db_session: Session, planted_terminal_unknown_run: AgentRun
) -> None:
    """AC6/AC8: detector reports a terminal UNKNOWN row created at/after since."""
    from loregarden.services.runs.run_usage_invariant import terminal_runs_without_a_usage_status

    violations = terminal_runs_without_a_usage_status(db_session)
    assert any(v.subject_id == planted_terminal_unknown_run.id for v in violations)


@pytest.fixture
def oneshot_recorder_raises(
    chat_owner_run_ready: _ChatUsageFixture, monkeypatch
) -> tuple[_ChatUsageFixture, list[str]]:
    """Oneshot turn whose usage recorder raises; the turn must still settle."""
    from contextlib import nullcontext
    from unittest.mock import MagicMock

    from loregarden.agents.cli_invocation import CliInvocation
    from loregarden.services import agent_turn_runner, cli_agent_runner
    from loregarden.services.agent_turn_runner import AgentTurnRequest, _run_oneshot
    from loregarden.services.cli_agent_runner import CliAgentProfile

    fixture = chat_owner_run_ready
    warnings: list[str] = []

    class _Proc:
        returncode = 0
        stdin = None
        stderr = None
        stdout = None

        def communicate(self, timeout=None):
            return (_CLAUDE_MEASURED_ENVELOPE.encode(), b"")

        def kill(self) -> None:
            return None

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
    monkeypatch.delenv(profile.stub_env, raising=False)
    monkeypatch.setattr(agent_turn_runner, "lease_renewal", lambda _id: nullcontext())
    monkeypatch.setattr(
        cli_agent_runner,
        "build_triage_invocation",
        lambda **kwargs: CliInvocation(
            argv=["claude"],
            adapter="claude",
            model="claude-opus-5",
            cwd=fixture.workspace.repo_path,
        ),
    )
    monkeypatch.setattr(cli_agent_runner.subprocess, "Popen", lambda *a, **k: _Proc())
    monkeypatch.setattr(cli_agent_runner, "get_agent", lambda _id: {"mcp_tools": []})
    monkeypatch.setattr(cli_agent_runner, "resolve_agent_timeout", lambda *_a, **_k: 30)
    monkeypatch.setattr(cli_agent_runner, "extract_triage_reply", lambda _out: "ok")

    import logging

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if record.levelno >= logging.WARNING:
                warnings.append(record.getMessage())

    handler = _Capture()
    logging.getLogger("loregarden.services.agent_turn_runner").addHandler(handler)

    monkeypatch.setattr(
        "loregarden.agents.usage_record.parse_run_usage",
        MagicMock(side_effect=RuntimeError("recorder boom")),
    )

    try:
        _run_oneshot(
            AgentTurnRequest(
                session=fixture.session,
                workspace=fixture.workspace,
                prompt="say ok",
                profile=profile,
                agent={"mcp_tools": []},
                intent="execute",
                adapter="claude",
                stage_key="triage",
                agent_id="triage",
                run_id=fixture.run.id,
                manage_run=True,
            ),
            read_only=False,
            adapter="claude",
        )
    finally:
        logging.getLogger("loregarden.services.agent_turn_runner").removeHandler(handler)

    fixture.session.refresh(fixture.run)
    return fixture, warnings


def test_chat_usage_recorder_exception_does_not_become_the_turn_outcome(
    oneshot_recorder_raises: tuple[_ChatUsageFixture, list[str]],
) -> None:
    """AC3: parse_run_usage raising logs warning and leaves the turn's real status."""
    fixture, warnings = oneshot_recorder_raises
    assert fixture.run.status is RunStatus.SUCCEEDED
    assert any("boom" in w or "usage" in w.lower() for w in warnings)


# ---- lg-workflow-integrity-3251 ------------------------------------------


class _ParkedRow(NamedTuple):
    session: Session
    worktree: Worktree
    parked: Path


@pytest.fixture
def ticket_tree_moved_aside_by_a_failed_release(db_session: Session, tmp_path: Path) -> _ParkedRow:
    """An ACTIVE row whose checkout is gone and whose parked copy is still there.

    The shape a release leaves when its delete failed and could not be undone:
    `worktree_path` absent, `parked_at` naming the bytes.
    """
    ws = Workspace(slug="parked", name="parked", repo_path=str(tmp_path))
    db_session.add(ws)
    db_session.commit()
    ticket = Ticket(external_id="P-1", workspace_id=ws.id, title="P-1")
    db_session.add(ticket)
    db_session.commit()
    run = AgentRun(
        run_code="run-P-1",
        ticket_id=ticket.id,
        workspace_id=ws.id,
        agent_id="backend_implementer",
        status=RunStatus.RUNNING,
    )
    db_session.add(run)
    db_session.commit()
    parked = tmp_path / ".parked" / "ticket-p-1"
    parked.mkdir(parents=True)
    row = Worktree(
        workspace_id=ws.id,
        agent_run_id=run.id,
        ticket_id=ticket.id,
        worktree_path=str(tmp_path / "gone" / "ticket-p-1"),
        parked_at=str(parked),
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return _ParkedRow(db_session, row, parked)


@pytest.mark.xfail(
    strict=True,
    reason="lg-workflow-integrity-3251 — open: _retire_missing settles a row whose "
    "parked copy is live, which reconcile_worktrees refuses (PARKED_CHECKOUT)",
)
def test_reusing_a_ticket_tree_keeps_a_row_whose_parked_copy_is_live(
    ticket_tree_moved_aside_by_a_failed_release: _ParkedRow,
) -> None:
    fixture = ticket_tree_moved_aside_by_a_failed_release
    service = WorktreeService.__new__(WorktreeService)
    service.session = fixture.session
    service.repo_path = fixture.parked.parent.parent
    pruned = subprocess.CompletedProcess(["prune"], 0, "", "")

    with patch("loregarden.services.worktree_service.run_git", return_value=pruned):
        service._retire_missing(fixture.worktree)

    fixture.session.refresh(fixture.worktree)
    assert fixture.parked.is_dir()
    assert fixture.worktree.state is WorktreeState.ACTIVE


class _FinishedExternalRun(NamedTuple):
    session: Session
    run_id: str


@pytest.fixture
def external_run_that_committed_work(db_session: Session, tmp_path: Path) -> _FinishedExternalRun:
    """A claude_code run on a cut tree holding one commit of its own, finished
    without `changed_paths`: the shape of 25 of 25 such runs since 2026-12-15."""
    from loregarden.models.domain import AgentRun, ExternalHarness, Workspace
    from loregarden.services.external_harness import (
        begin_external_stage,
        finish_external_stage,
        start_external_orchestration,
    )
    from tests.worktree_helpers import cut_ticket_worktree, make_agent_stage_ticket, make_repo

    repo = make_repo(tmp_path / "harness", name="project")
    workspace = Workspace(slug="harness-paths", name="Harness", repo_path=str(repo))
    db_session.add(workspace)
    db_session.commit()
    ticket = make_agent_stage_ticket(
        db_session, workspace, external_id="lg-harness-3410", stage_key="work"
    )
    cut_ticket_worktree(db_session, workspace, ticket, repo)
    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CLAUDE_CODE)
    run = begin_external_stage(db_session, orch_run).runs[0]
    finish_external_stage(
        db_session,
        db_session.get(AgentRun, run.agent_run_id),
        transcript='<<<LOREGARDEN_STAGE_REPORT>>>\n{"status": "pass"}\n<<<END_STAGE_REPORT>>>',
    )
    assert db_session.get(AgentRun, run.agent_run_id).status.value == "succeeded"
    return _FinishedExternalRun(db_session, run.agent_run_id)


@pytest.mark.xfail(
    strict=True,
    reason="lg-workflow-integrity-3410 — open: an external run records changed paths "
    "only when the harness sends them",
)
@pytest.mark.slow(
    reason="the run has to have committed work in a tree the control plane actually cut, so "
    "the fixture builds a real repo and calls cut_ticket_worktree; a git checkout is the "
    "floor. The defect is that the recorded paths are empty, which a fixture that skipped "
    "the worktree could not tell apart from having nothing to record.",
)
def test_an_external_run_that_committed_work_records_what_it_changed(
    external_run_that_committed_work: _FinishedExternalRun,
) -> None:
    from loregarden.models.domain import AgentRun

    fixture = external_run_that_committed_work
    run = fixture.session.get(AgentRun, fixture.run_id)
    assert run is not None
    assert run.changed_paths_recorded_at is not None
    assert json.loads(run.changed_paths_json or "[]")


class _TreeToLand(NamedTuple):
    session: Session
    workspace: Workspace
    root: Ticket
    child: Ticket


@pytest.fixture
def tree_with_a_child_to_land(db_session: Session, tmp_path: Path, monkeypatch):
    """A milestone pushing to a bare origin, its child's commit not yet landed."""
    from loregarden.services.git import git_automation
    from tests.tree_publish_helpers import (
        clear_process_state,
        fake_gh,
        make_workspace,
        repo_with_remote,
        tree_with_child_branch,
    )

    clear_process_state()
    monkeypatch.setattr(git_automation, "_gh", fake_gh())
    repo = repo_with_remote(tmp_path)
    workspace = make_workspace(db_session, repo, "tree-to-land")
    root, child, _ = tree_with_child_branch(db_session, workspace, repo)
    yield _TreeToLand(db_session, workspace, root, child)
    clear_process_state()


@pytest.fixture
def tree_whose_landing_died_before_its_publish(tree_with_a_child_to_land: _TreeToLand):
    """`land_before_done`'s first pass, killed after the ref moved: landed, nothing scheduled."""
    from loregarden.services.land_ticket import land_ticket

    fixture = tree_with_a_child_to_land
    assert land_ticket(fixture.session, fixture.child, fixture.workspace).ok
    return fixture


def _tree_is_owned(fixture: _TreeToLand) -> None:
    """`tree_delivery`'s rule: after a landing, something is taking the tree to the base."""
    from loregarden.services.tree_delivery import OWNED
    from loregarden.services.unpublished_trees import tree_state

    fixture.session.expire_all()
    root = fixture.session.get(Ticket, fixture.root.id)
    assert tree_state(fixture.session, fixture.workspace, root) in OWNED


@pytest.mark.xfail(
    strict=True,
    reason="lg-milestone-that-3436 — open: loregarden_land_ticket lands a child on its "
    "integration branch and never starts the tree's publish (tree_delivery: landed)",
)
@pytest.mark.slow(
    reason="drives a real landing against a real git repo and bare origin. The repo/remote "
    "pair already comes from the per-process template (tests/repo_templates.py), and that "
    "copy alone measures ~0.46s; the rest is git's own merge and push to origin. Faking git "
    "would void the repro, whose point is that the real writer leaves the tree unowned.",
)
def test_a_child_landed_by_the_land_tool_starts_its_tree_publish(
    tree_with_a_child_to_land: _TreeToLand,
) -> None:
    from types import SimpleNamespace

    from loregarden.mcp.ticket_ops_tools import _land_ticket

    fixture = tree_with_a_child_to_land
    svc = SimpleNamespace(resolve_ticket=lambda ticket_id: fixture.child)
    payload = json.loads(_land_ticket(fixture.session, svc, {"ticket_id": fixture.child.id}))
    assert payload["ok"] and not payload["skipped"], payload
    _tree_is_owned(fixture)


@pytest.mark.xfail(
    strict=True,
    reason="lg-milestone-that-3437 — open: a re-landing that finds its work already on the "
    "integration branch (ALREADY_LANDED) never starts the tree's publish",
)
@pytest.mark.slow(
    reason="lands twice against a real git repo and bare origin: its fixture performs the "
    "first landing so the re-landing can meet ALREADY_LANDED. Same floor as the repro above "
    "— a ~0.46s template copy plus git's own merge and push, twice over.",
)
def test_a_relanding_that_finds_its_work_contained_starts_its_tree_publish(
    tree_whose_landing_died_before_its_publish: _TreeToLand,
) -> None:
    from unittest import mock

    from loregarden.services.landing import land_before_done

    fixture = tree_whose_landing_died_before_its_publish
    assert land_before_done(fixture.session, fixture.child, mock.Mock(), [], stage_key="done")
    _tree_is_owned(fixture)


class _DelegatedToChild(NamedTuple):
    parent: Ticket
    child: Ticket
    criterion: str


@pytest.fixture
def done_parent_delegated_to_an_open_child(db_session: Session) -> _DelegatedToChild:
    """lmkr-execution-leaves-16: done, one criterion split onto -131, whose spec ran after."""
    from loregarden.services.criterion_ledger import delegation_gaps, record_delegation
    from loregarden.services.seed import seed_database
    from tests.factories import make_workspace_ticket

    seed_database(db_session)
    criterion = "Exceeding the cap appends one visible marker line"
    parent = make_workspace_ticket(db_session, "dr-parent", acceptance_criteria=[criterion])
    child = make_workspace_ticket(db_session, "dr-child", acceptance_criteria=[criterion])
    record_delegation(
        db_session,
        parent,
        criterion,
        target=child,
        settled_by="control_plane",
        reason="split",
        by_split=True,
    )
    parent.state = TicketState.DONE
    db_session.add(parent)
    db_session.commit()
    assert delegation_gaps(db_session, parent) == []
    return _DelegatedToChild(parent, child, criterion)


@pytest.mark.xfail(
    strict=True,
    reason="lg-monitor-escalations-3500 — open: an edit to a delegate's criteria drops the text a done "
    "parent delegated to it, and delegation_gaps reports the parent unanswered",
)
def test_rewording_a_delegated_criterion_keeps_the_done_parent_answered(
    db_session: Session, done_parent_delegated_to_an_open_child: _DelegatedToChild
) -> None:
    from loregarden.models.domain import UpdateTicketRequest
    from loregarden.services.criterion_ledger import delegation_gaps
    from loregarden.services.orchestration import OrchestrationService

    fixture = done_parent_delegated_to_an_open_child
    reworded = f"{fixture.criterion}, and the task is not failed by it"
    try:
        OrchestrationService(db_session).update_ticket_manual(
            fixture.child, UpdateTicketRequest(acceptance_criteria=[reworded])
        )
    except ValueError:
        return
    db_session.expire_all()
    parent = db_session.get(Ticket, fixture.parent.id)
    assert delegation_gaps(db_session, parent) == []


class _QuietWorkspaceBug(NamedTuple):
    rows: object
    invariant: object
    loud: Ticket
    bug_id: str
    resolved_at: object


@pytest.fixture
def sweep_closed_bug_in_a_quiet_workspace(db_session: Session) -> _QuietWorkspaceBug:
    """blob-monitor-escalations-208: blobert's finding stale, its bug closed by the sweep."""
    from loregarden.services.escalation_lifecycle import SWEEP_ACTOR
    from loregarden.services.invariants import run_invariant
    from sqlmodel import col, select
    from tests.factories import make_ticket, make_workspace, make_workspace_ticket
    from tests.test_escalation_lifecycle import _report_only
    from tests.test_invariants import _Rows, _violation

    loud = make_workspace_ticket(db_session, "lg-probe-loud-1")
    quiet_ws = make_workspace(db_session, slug="quiet-probe")
    quiet = make_ticket(db_session, workspace_id=quiet_ws.id, external_id="qp-probe-1")
    rows = _Rows([_violation(quiet, days_after_since=3)])
    invariant = _report_only(rows)
    run_invariant(db_session, invariant)
    rows.violations = []
    run_invariant(db_session, invariant)
    [bug] = db_session.exec(
        select(Ticket).where(
            Ticket.workspace_id == quiet_ws.id,
            col(Ticket.legacy_external_id).startswith("monitor-escalation:"),
        )
    ).all()
    assert bug.state is TicketState.DONE and bug.last_updated_by == SWEEP_ACTOR
    return _QuietWorkspaceBug(rows, invariant, loud, bug.id, bug.resolved_at)


@pytest.mark.xfail(
    strict=True,
    reason="lg-monitor-escalations-3501 — open: a violation in one workspace reopens and re-closes the "
    "sweep-closed escalation bug of every workspace holding a stale finding of that title",
)
def test_a_violation_elsewhere_leaves_a_quiet_workspaces_closed_bug_alone(
    db_session: Session, sweep_closed_bug_in_a_quiet_workspace: _QuietWorkspaceBug
) -> None:
    from loregarden.services.escalation_lifecycle import RULE_REOPENED
    from loregarden.services.invariants import run_invariant
    from tests.test_escalation_lifecycle import _sweep_events
    from tests.test_invariants import _violation

    fixture = sweep_closed_bug_in_a_quiet_workspace
    fixture.rows.violations = [_violation(fixture.loud, days_after_since=3)]
    run_invariant(db_session, fixture.invariant)

    db_session.expire_all()
    bug = db_session.get(Ticket, fixture.bug_id)
    rules = [event["rule"] for event in _sweep_events(db_session, bug)]
    assert RULE_REOPENED not in rules, rules
    assert bug.resolved_at == fixture.resolved_at


@pytest.fixture
def landing_renamed_on_its_branch(db_session: Session, tmp_path: Path):
    """lor-shared-groundwork-137: 488a276 promoted its file to a new path on the branch."""
    from tests.tree_publish_helpers import (
        clear_process_state,
        landed_tree,
        make_workspace,
        repo_with_remote,
    )
    from tests.worktree_helpers import git

    clear_process_state()
    repo = repo_with_remote(tmp_path)
    workspace = make_workspace(db_session, repo, "renamed-landing")
    _root, child, branch = landed_tree(db_session, workspace, repo)
    child.state = TicketState.DONE
    db_session.add(child)
    db_session.commit()
    tree = tmp_path / "rename-tree"
    git(repo, "worktree", "add", "-q", str(tree), branch)
    git(tree, "mv", "c1.txt", "c1_promoted.txt")
    git(tree, "commit", "-q", "-m", "promote c1.txt")
    git(repo, "worktree", "remove", "--force", str(tree))
    yield child
    clear_process_state()


@pytest.mark.xfail(
    strict=True,
    reason="lg-monitor-escalations-3502 — open: landings_survive_their_branch reports a landed file its "
    "integration branch renamed as deleted; the doctor audit clears renames, the detector not",
)
@pytest.mark.slow(
    reason="the rename has to be a real git rename on the landed branch, so the fixture adds "
    "a worktree, moves the file and commits before the detector reads it; the detector then "
    "walks the branch's history with git. A ~0.46s template copy is the floor before any of "
    "that, and a hand-written row would not reach the rename-detection path at all.",
)
def test_a_landed_file_renamed_on_its_branch_is_not_reported_lost(
    db_session: Session, landing_renamed_on_its_branch: Ticket
) -> None:
    from loregarden.services.landing_survival_checks import landings_lost_from_their_branch

    lost = landings_lost_from_their_branch(db_session)
    assert [v.detail for v in lost if v.subject_id == landing_renamed_on_its_branch.id] == []


# --- break pass: mutants the three repros above would not have killed ----------
# Each repro above asserts an absence (no gap, no reopen, nothing reported lost).
# An absence is satisfied by a fix that reports nothing at all, so each needs a
# companion pinning the report the fix must keep. Two of the three mutants die in
# suites that already exist, and are recorded in the test-design artifact rather
# than duplicated here:
#   * "landings_lost_from_their_branch returns nothing" dies on
#     test_landing_survival.py::test_the_invariant_reports_a_landing_whose_files_its_branch_deleted
#   * "the sweep never reopens any bug" dies on
#     test_escalation_lifecycle.py::test_a_report_only_bug_closes_when_clean_and_reopens_the_same_bug
# The three below have no such owner.


def test_a_done_parents_delegate_closed_wont_do_is_still_a_gap(
    db_session: Session, done_parent_delegated_to_an_open_child: _DelegatedToChild
) -> None:
    """Kills the lg-monitor-escalations-3500 fix that silences gaps on a done parent.

    Every existing delegation_gaps test runs against an open parent
    (test_criterion_ledger.py's `ticket` fixture), so "return [] when the parent
    is DONE" passes the repro above and the whole ledger suite.
    """
    from loregarden.services.criterion_ledger import GapKind, delegation_gaps

    fixture = done_parent_delegated_to_an_open_child
    fixture.child.state = TicketState.WONT_DO
    db_session.add(fixture.child)
    db_session.commit()
    db_session.expire_all()

    parent = db_session.get(Ticket, fixture.parent.id)
    assert [gap.kind for gap in delegation_gaps(db_session, parent)] == [GapKind.DELEGATE_DROPPED]


def test_a_delegate_that_drops_the_criterion_outright_is_still_a_gap(
    db_session: Session, done_parent_delegated_to_an_open_child: _DelegatedToChild
) -> None:
    """Kills the 3500 fix that re-points the delegation row at whatever the child now carries.

    The repro above rewords the criterion through the real writer, so a writer
    that rewrites the row on *any* criteria edit passes it. This drives the same
    writer with criteria that answer nothing, where the gap must survive. The
    existing ledger test writes acceptance_criteria_json by hand and so never
    reaches update_ticket_manual at all.
    """
    from loregarden.models.domain import UpdateTicketRequest
    from loregarden.services.criterion_ledger import GapKind, delegation_gaps
    from loregarden.services.orchestration import OrchestrationService

    fixture = done_parent_delegated_to_an_open_child
    OrchestrationService(db_session).update_ticket_manual(
        fixture.child, UpdateTicketRequest(acceptance_criteria=["Something else entirely"])
    )
    db_session.expire_all()

    parent = db_session.get(Ticket, fixture.parent.id)
    assert [gap.kind for gap in delegation_gaps(db_session, parent)] == [GapKind.DELEGATE_LOST_IT]


def test_the_newly_violating_workspace_gets_its_own_open_bug(
    db_session: Session, sweep_closed_bug_in_a_quiet_workspace: _QuietWorkspaceBug
) -> None:
    """Kills the lg-monitor-escalations-3501 fix that scopes the reopen to the wrong workspace.

    The repro above only asserts the quiet workspace's bug is left alone, which a
    fix that stops opening bugs for the workspace that *is* violating also
    satisfies. test_escalation_lifecycle covers reopening a workspace's own bug,
    never opening a second workspace's first one.
    """
    from loregarden.services.invariants import run_invariant
    from sqlmodel import col, select
    from tests.test_invariants import _violation

    fixture = sweep_closed_bug_in_a_quiet_workspace
    fixture.rows.violations = [_violation(fixture.loud, days_after_since=3)]
    run_invariant(db_session, fixture.invariant)

    db_session.expire_all()
    [bug] = db_session.exec(
        select(Ticket).where(
            Ticket.workspace_id == fixture.loud.workspace_id,
            col(Ticket.legacy_external_id).startswith("monitor-escalation:"),
        )
    ).all()
    assert bug.state is TicketState.BACKLOG
