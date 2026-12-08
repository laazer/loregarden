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
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from loregarden.agents.registry import UI_DESIGN_AGENT_ID
from loregarden.config import settings
from loregarden.main import app
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tools import execute_tool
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
)
from loregarden.services import run_resupervise, sandbox_snapshot
from loregarden.services.artifact_service import list_ticket_artifacts
from loregarden.services.block_classification import classify_block_message
from loregarden.services.gate_runner import _run_command
from loregarden.services.process_identity import liveness, record_process_identity
from loregarden.services.run_output_files import paths_for
from loregarden.services.ticket_service import TicketService
from loregarden.services.ux_answers import (
    BuiltSurface,
    amend_with_built_surface,
    latest_ux_answers,
    missing_ux_answers,
)
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session
from tests.factories import make_ticket, make_workspace
from tests.repo_paths import REPO_ROOT

_SCRIPTS = REPO_ROOT / ".lefthook" / "scripts"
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


@pytest.fixture
def queue_workspace_id(client: TestClient, isolated_db) -> str:
    with Session(isolated_db) as session:
        workspace = Workspace(name="queue-repro", slug="queue-repro")
        session.add(workspace)
        session.commit()
        session.refresh(workspace)
        return workspace.id


@pytest.fixture
def lenient_client(client: TestClient) -> TestClient:
    """The same app (overrides and lifespan already set up by `client`), but a
    server error comes back as a 500 response instead of raising in the test."""
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.xfail(
    strict=True,
    reason="lg-queue-execution-846 — open: create takes operation_type as str, commits an "
    "unknown value, then 500s; the stored row breaks listing",
)
def test_an_unknown_queue_operation_type_is_rejected_before_it_is_written(
    lenient_client: TestClient, queue_workspace_id: str
) -> None:
    base = f"/api/parallel/workspace/{queue_workspace_id}/queue/operations"

    created = lenient_client.post(f"{base}/create", json={"operation_type": "reorder"})
    listing = lenient_client.get(base)

    assert (created.status_code, listing.status_code) == (422, 200)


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


class _CutUnderTest(NamedTuple):
    cut: Callable[[str], str]
    limit: int
    marker: str
    messages: list[tuple[str, str]]


@pytest.fixture
def unclosed_bracket_cut() -> _CutUnderTest:
    """`truncate_for_storage` and the two inputs measured on 2026-10-13.

    The import belongs here rather than at module scope so this repro does not
    take the module's other six down with it.

    Putting it in a *fixture* is not on its own enough, though. Measured on
    this pytest (9.1.1): `_pytest.skipping` evaluates the xfail marker for the
    **setup** report too, so a fixture error is absorbed as an XFAIL exactly
    like a call-phase one, and this module's docstring is wrong to say
    otherwise. `raises=AssertionError` on the marker is what closes it —
    anything that is not this repro's own assertion, such as the ImportError
    raised while `services/hold_line.py` does not exist yet, reports FAILED.
    """
    from loregarden.services.hold_line import (
        CUT_MARKER,
        ERROR_MESSAGE_LIMIT,
        truncate_for_storage,
    )

    return _CutUnderTest(
        truncate_for_storage,
        ERROR_MESSAGE_LIMIT,
        CUT_MARKER,
        [
            ("traceback", "Traceback: payload={'a': [1, 2" + ", more" * 400),
            ("hold line", "Child ticket waiting [unclosed " + "word " * 600),
        ],
    )


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason=(
        "unfiled — open: surfaced by lg-milestone-that-919's test-break stage, measured "
        "against a reference implementation of its R2 algorithm. `loregarden_create_ticket` "
        "is refused to orchestrated pipeline agents (a9-create-ticket-mcp-tool), so the "
        "finding lives here and in that stage's artifact until a person files it. R2 step 3 "
        "requires the cut index to satisfy `message[:i].count('[') == message[:i].count(']')`. "
        "An unclosed `[` inside the keep window makes every later index fail that test, so the "
        "cut falls back to the separator before the bracket opened and 2430 characters become "
        "31. A stray `]` is harmless; the asymmetry is in the equality. It is not an unmet "
        "919 criterion — R2-AC2 and R2-AC3 both hold — but `truncate_for_storage` is reached "
        "by every terminal orchestration message (919 risk K8), and tracebacks and gate "
        "output carry brackets."
    ),
)
def test_a_long_message_with_an_unclosed_bracket_keeps_most_of_itself(
    unclosed_bracket_cut: _CutUnderTest,
) -> None:
    """The correct behaviour: the bracket rule is a preference, so an input it
    cannot satisfy loses a clause, not the message. The invariants 919's R2
    established are asserted alongside it, so a fix cannot buy the length back
    by dropping the bound or the marker.
    """
    under_test = unclosed_bracket_cut

    for label, message in under_test.messages:
        assert len(message) > under_test.limit, label
        result = under_test.cut(message)

        assert len(result) <= under_test.limit, label
        assert result.endswith(under_test.marker), label
        assert message.startswith(result[: -len(under_test.marker)]), label
        assert len(result) > under_test.limit // 2, (
            f"{label}: the cut kept {len(result)} of {under_test.limit} characters"
        )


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
    from loregarden.agents.cli_adapters import CliInvocation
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

    from loregarden.agents.cli_adapters import CliInvocation
    from loregarden.agents.executors.permission_bridge import BridgeResult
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
    from loregarden.services.run_usage_invariant import TERMINAL_RUNS_HAVE_A_USAGE_STATUS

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
    from loregarden.services.run_usage_invariant import terminal_runs_without_a_usage_status

    violations = terminal_runs_without_a_usage_status(db_session)
    assert any(v.subject_id == planted_terminal_unknown_run.id for v in violations)


@pytest.fixture
def oneshot_recorder_raises(
    chat_owner_run_ready: _ChatUsageFixture, monkeypatch
) -> tuple[_ChatUsageFixture, list[str]]:
    """Oneshot turn whose usage recorder raises; the turn must still settle."""
    from contextlib import nullcontext
    from unittest.mock import MagicMock

    from loregarden.agents.cli_adapters import CliInvocation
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


# ---- lg-carry-product-3025: a re-recorded design output is shadowed by an amendment ----
#
# `latest_ux_answers` takes `max(revision, created_at)` (R9 of lg-carry-product-2709), and
# `revision` is raised only by `amend_with_built_surface`. `_record_ux_answers` cannot set it
# — `revision` is in neither `_ANSWER_FIELDS` nor `_SECTION_FIELDS` — so every design output is
# stored at 0 and loses to any existing amendment forever. The `ui-design` stage is then refused
# on an omission it has already corrected, with no tool that can raise its row's revision.


class _ShadowedRecord(NamedTuple):
    session: Session
    ticket: Ticket
    corrected_target: str


_A_DESIGN_OUTPUT = {
    "question": "Which tickets need me now, and why?",
    "action": "Open the ticket the row names",
    "real_data": "2286 open work items on the sandbox snapshot",
    "state_copy": [
        {"state": "loading", "copy": "a skeleton of three rows", "live_controls": ["Cancel"]},
        {
            "state": "empty",
            "copy": "Nothing needs you; land a ticket to see one",
            "live_controls": ["nothing is interactive in the empty state"],
        },
        {"state": "error", "copy": "Could not load work items", "live_controls": ["Retry"]},
        {"state": "in_flight", "copy": "Saving...", "live_controls": ["Cancel"]},
        {
            "state": "keyboard",
            "copy": "Tab reaches the filter, Escape leaves",
            "live_controls": ["filter"],
        },
    ],
    "error_state": {
        "draft_survives": True,
        "retry_offered": True,
        "dismissible": True,
        "recovery_destination": "the Work items page",
    },
    "mode": "read",
    "global_system_effect": "scoped_adaptation",
    "global_system_note": "Scoped to this page; approved by the operator at revision 3.",
}


@pytest.fixture
def shadowed_design_output(db_session: Session) -> _ShadowedRecord:
    """Record a design output, amend it, then re-record the design output corrected.

    Built here rather than in the test body: `xfail` absorbs call-phase failures, so a
    repro whose setup broke would report XFAIL and prove nothing (see this module's rules).
    """
    workspace = make_workspace(db_session, slug="shadowed-ux")
    ticket = make_ticket(db_session, workspace_id=workspace.id, external_id="lg-shadowed-ux-1")

    def record(arguments: dict) -> None:
        execute_tool(db_session, McpTool.RECORD_UX_ANSWERS.value, arguments)

    corrected = "client/src/pages/WorkItems.tsx"

    # 1. The design stage records, with a primary_target `missing_ux_answers` refuses.
    record({"ticket_id": ticket.external_id, **_A_DESIGN_OUTPUT, "primary_target": "/wrong.tsx"})
    # 2. The visual lane amends that record: revision 1.
    amend_with_built_surface(
        db_session,
        ticket,
        BuiltSurface.model_validate(
            {
                "recorded_from": corrected,
                "measured_values": [{"name": "content max width", "value": "90rem"}],
                "disposition": "ship",
            }
        ),
    )
    # 3. Rerouted to ui-design, the design stage re-records with the target corrected.
    record({"ticket_id": ticket.external_id, **_A_DESIGN_OUTPUT, "primary_target": corrected})
    return _ShadowedRecord(db_session, ticket, corrected)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "lg-carry-product-3025 — open: _record_ux_answers cannot set `revision`, so a design "
        "output re-recorded after an amendment is stored at 0 and never becomes latest"
    ),
)
def test_a_rerecorded_design_output_outranks_an_earlier_amendment(
    shadowed_design_output: _ShadowedRecord,
) -> None:
    """The design stage's newest output is what `latest_ux_answers` returns."""
    session, ticket, corrected = shadowed_design_output
    latest = latest_ux_answers(session, ticket)
    assert latest is not None
    assert latest.primary_target == corrected


@pytest.mark.xfail(
    strict=True,
    reason=(
        "lg-carry-product-3025 — open: the shadowed row keeps the refused primary_target, so "
        "missing_ux_answers refuses an omission the design stage has already corrected"
    ),
)
def test_missing_ux_answers_stops_refusing_a_corrected_design_output(
    shadowed_design_output: _ShadowedRecord,
) -> None:
    """A stage that did the right thing is not refused for the row it replaced."""
    session, ticket, _corrected = shadowed_design_output
    assert missing_ux_answers(session, ticket, agent_id=UI_DESIGN_AGENT_ID) == ""


# ---------------------------------------------------------------------------
# lg-carry-product-3071 — the snapshot lock's rename-back clobbers a third run's
# freshly published lock.
#
# lg-carry-product-2952 keyed the stale-lock reclaim to the `(st_dev, st_ino)`
# read with the record, which closes the two-racer ABA hole its AC5 was written
# for. But the shape AC5 mandates is `os.rename(lock, aside)`, an identity
# comparison, and on a MISMATCH `os.rename(aside, lock)` back — and between
# those two renames `snapshot.lock` has no name on disk at all. A third run's
# `_publish_lock` succeeds there, and the rename-back then overwrites it,
# because POSIX `rename` replaces its target silently. Two runs believe they
# hold the lock, and both copy into the same `--into`: the doubled 8.11 GB
# write the lock exists to prevent.
#
# Driven by patching the step BETWEEN the two renames (`_reclaim_stale`'s own
# `os.stat(aside)`), the way 2952's AC1 and AC5 tests patch the module-level
# reader — so this is deterministic, not a scheduler roll. 2952's implement
# stage declined to file a repro because its eight-racer measurement XPASSed at
# 4 of 180 rounds and would redden the suite at random; that is true of the
# probabilistic form and not of this one.
# ---------------------------------------------------------------------------


class _ThreeRacers(NamedTuple):
    #: Every run whose `_publish_lock` returned True, with the record it wrote.
    publishes: list[tuple[str, dict]]
    #: What `snapshot.lock` holds once every racer has stopped.
    lock_record: dict
    #: AC6's litter check, carried along so a clobber is not confused with debris.
    names_left: list[str]


def _a_reaped_pid() -> int:
    """A pid nothing can answer `os.kill(pid, 0)` for, so the lock reads stale."""
    reaped = subprocess.Popen([sys.executable, "-c", ""])  # noqa: S603
    assert reaped.wait() == 0
    return reaped.pid


@pytest.fixture
def three_racers_on_one_stale_lock(tmp_path: Path) -> _ThreeRacers:
    """Three runs starting together on one stale lock, interleaved deterministically.

    Built here rather than in the test body: `xfail` absorbs call-phase
    failures, so a repro whose setup broke would report XFAIL and prove nothing
    (see this module's rules). Every scaffolding expectation below is asserted
    in the fixture, where a failure is an ERROR instead.

    The interleaving, with A the run that reads the stale lock first:

    1. A reads the stale lock L0 and keeps its identity I0.
    2. B runs to completion inside A's read: it reclaims L0 and publishes its
       own live lock L1.
    3. A renames L1 aside. Its identity check correctly says mismatch.
    4. In that gap C publishes — `snapshot.lock` has no name — and believes it
       holds the lock.
    5. A's rename-back moves L1 back over C's lock.
    """
    into = tmp_path / "sb"
    into.mkdir(parents=True)
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    lock.write_text(json.dumps({"pid": _a_reaped_pid(), "started_at": "2026-12-07T10:11:12"}))
    # The stale inode stays allocated from outside `--into`, so a filesystem
    # handing the freed inode number back to B's lock cannot make A's identity
    # comparison match by accident (2952's `_stale_lock` keeps one for the same
    # reason).
    os.link(lock, tmp_path / "stale-inode-keeper")

    assert hasattr(sandbox_snapshot, "_lock_file"), (
        "seam missing: the lock read must stay a module-level `_lock_file(lock)`"
    )
    assert hasattr(sandbox_snapshot, "_reclaim_stale"), (
        "seam gone: the rename-aside/rename-back pair this repro drives lived in "
        "`_reclaim_stale`. If lg-carry-product-3071's fix retired it, the defect is closed by "
        "construction — move this test into tests/test_sandbox_snapshot.py and close the ticket"
    )
    real_reader = sandbox_snapshot._lock_file
    real_stat = os.stat
    publishes: list[tuple[str, dict]] = []
    armed: list[str] = []

    def reader(path: Path):
        read = real_reader(path)
        if read.file is not None and not armed:
            # A has its record and its identity. B now runs start to finish:
            # it reclaims the stale lock and publishes its own live one.
            armed.append("b")
            assert sandbox_snapshot._claim_lock(into) == lock, "B obtains the lock"
            publishes.append(("B", json.loads(lock.read_text())))
        return read

    def stat_in_the_gap(path, *args, **kwargs):
        # `_reclaim_stale` is the only caller that stats a `.stale.` sibling, and
        # it does so between its rename-aside and its rename-back. Nothing is at
        # `snapshot.lock` while this runs, which is the whole defect.
        if armed and len(publishes) == 1 and ".stale." in str(path):
            assert not Path(str(path)).with_name(sandbox_snapshot.LOCK_FILE_NAME).exists()
            if sandbox_snapshot._publish_lock(lock):
                publishes.append(("C", json.loads(lock.read_text())))
        return real_stat(path, *args, **kwargs)

    with (
        patch.object(sandbox_snapshot, "_lock_file", reader),
        patch.object(os, "stat", stat_in_the_gap),
    ):
        # A is refused in the end (B's lock is live), which is correct and not
        # what this repro is about.
        with pytest.raises(sandbox_snapshot.SandboxSnapshotError):
            sandbox_snapshot._claim_lock(into)

    assert [who for who, _ in publishes] == ["B", "C"], (
        f"the gap never opened: expected B's claim then C's publish into it, got {publishes}. "
        f"If the fix retired `_reclaim_stale` or its rename-back (an advisory lock held for the "
        f"duration does), this interleaving no longer exists and the repro is obsolete: move the "
        f"test into tests/test_sandbox_snapshot.py and close lg-carry-product-3071. Reported as "
        f"an ERROR rather than left to read as an XPASS, because a hook that quietly stops firing "
        f"looks exactly like a fix"
    )
    assert publishes[0][1] != publishes[1][1], (
        "the two racers wrote indistinguishable records, so a clobber would be invisible"
    )
    return _ThreeRacers(
        publishes=publishes,
        lock_record=json.loads(lock.read_text()),
        names_left=sorted(p.name for p in into.glob(f"{sandbox_snapshot.LOCK_FILE_NAME}*")),
    )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "lg-carry-product-3071 — open: `_reclaim_stale`'s mandated rename-back is a silent "
        "overwrite of `snapshot.lock`, so a third run that publishes into the gap between the "
        "two renames holds a lock the file no longer names, and two runs copy into one --into"
    ),
)
def test_only_the_run_whose_publish_won_holds_the_snapshot_lock(
    three_racers_on_one_stale_lock: _ThreeRacers,
) -> None:
    """Of any number of runs starting together on one stale lock, at most one
    obtains it, and `snapshot.lock` afterwards names that run.

    Wrong fixes this still kills, because it counts HOLDERS rather than the
    overwrite: narrowing the gap (re-reading the identity just before the
    rename-back) leaves C's publish inside it, and restoring without clobbering
    (`os.link` instead of `os.rename`) leaves C named by the lock while B is
    still copying under a lock that was moved out from under it. Only a
    primitive that makes C's publish fail for the whole of A's reclaim — an
    advisory lock held for the duration — turns this green.
    """
    racers = three_racers_on_one_stale_lock
    assert len(racers.publishes) == 1, (
        f"two runs both obtained the lock: {racers.publishes}; "
        f"snapshot.lock holds {racers.lock_record}"
    )
    assert racers.lock_record == racers.publishes[0][1], (
        "snapshot.lock names the run whose publish succeeded, not a record renamed back over it"
    )
    assert racers.names_left == [sandbox_snapshot.LOCK_FILE_NAME], racers.names_left
