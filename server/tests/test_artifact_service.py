import inspect
import json
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import Artifact, ArtifactKind, Workspace, Worktree, WorktreeState
from loregarden.services import artifact_service
from loregarden.services.artifact_service import (
    capture_git_diff,
    ensure_diff_artifact,
    parse_test_output,
    refresh_execution_artifacts,
)
from loregarden.services.worktree_service import WorktreeService
from sqlmodel import Session, select
from tests.worktree_helpers import git, make_repo, make_run, make_ticket


def test_parse_pytest_output():
    text = """
============================= test session starts ==============================
tests/test_foo.py::test_ok PASSED
tests/test_foo.py::test_bad FAILED - AssertionError: boom
========================= 1 passed, 1 failed in 0.42s =========================
"""
    result = parse_test_output(text, cmd="uv run pytest -q")
    assert result is not None
    assert "1 passed" in result["summary"]
    assert "1 failed" in result["summary"]
    assert len(result["rows"]) == 2
    assert result["rows"][0]["status"] == "pass"
    assert result["rows"][1]["status"] == "fail"
    assert "boom" in result["rows"][1]["msg"]


def test_parse_test_output_empty():
    assert parse_test_output("") is None


def test_capture_git_diff_from_repo():
    from loregarden.models.domain import Workspace

    ws = Workspace(slug="loregarden", name="Loregarden", repo_path=".")
    diff = capture_git_diff(ws)
    assert diff is None or "sections" in diff


def test_parse_unified_diff_lines():
    from loregarden.services.artifact_service import _parse_unified_diff

    patch = """diff --git a/foo.py b/foo.py
--- a/foo.py
+++ b/foo.py
@@ -1,2 +1,3 @@
 context
-old
+new
diff --git a/bar.ts b/bar.ts
--- a/bar.ts
+++ b/bar.ts
@@ -1 +1,2 @@
 keep
+added
"""
    sections = _parse_unified_diff(patch)
    assert len(sections) == 2
    assert sections[0]["path"] == "foo.py"
    assert sections[1]["path"] == "bar.ts"
    assert sections[0]["add"] == 1
    assert sections[0]["del"] == 1
    assert sections[1]["add"] == 1
    types = [line["type"] for line in sections[0]["lines"]]
    assert "h" in types
    assert "a" in types
    assert "d" in types


def test_extract_pytest_from_stream_json():
    from loregarden.models.domain import AgentRun
    from loregarden.services.artifact_service import (
        extract_pytest_sections_from_stream_json,
        extract_test_source_from_run,
    )

    assistant = json.dumps(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_bash1",
                        "name": "Bash",
                        "input": {"command": "python -m pytest -x 2>&1 | tail -50"},
                    }
                ]
            },
        }
    )
    result = json.dumps(
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_bash1",
                        "content": (
                            "tests/test_foo.py::test_ok PASSED\n"
                            "======================= 122 passed, 1 warning in 21.71s ========================"
                        ),
                    }
                ]
            },
        }
    )
    sections = extract_pytest_sections_from_stream_json(f"{assistant}\n{result}")
    assert len(sections) == 1
    assert "pytest" in sections[0][0]
    run = AgentRun(
        run_code="run_x",
        ticket_id="t1",
        workspace_id="w1",
        agent_id="static_qa",
        stage_key="testing",
        stdout=f"{assistant}\n{result}",
    )
    text, cmd = extract_test_source_from_run(run)
    parsed = __import__(
        "loregarden.services.artifact_service", fromlist=["parse_test_output"]
    ).parse_test_output(text, cmd=cmd)
    assert parsed is not None
    assert parsed["summary"] == "122 passed · 0 failed · 0 skipped"
    assert parsed["cmd"] == "python -m pytest -x 2>&1 | tail -50"
    assert parsed["rows"][0]["name"] == "tests/test_foo.py::test_ok"


def test_rejects_json_garbage_rows():
    garbage = '{"type":"user","message":{"content":"npm FAILED"}}\n'
    assert parse_test_output(garbage, cmd="claude --output-format stream-json") is None


# ---------------------------------------------------------------------------
# R6 / R7 — composer skip vs still-capture (no against=)
# ---------------------------------------------------------------------------

_FAKE_SHA = "a" * 40
_CAPTURED = {
    "file": "ticket.py",
    "add": "+1",
    "del": "−0",
    "files": "1 file changed",
    "range": "main",
    "sections": [{"path": "ticket.py", "add": 1, "del": 0, "lines": []}],
}
_PYTEST_STDOUT = (
    "tests/test_foo.py::test_ok PASSED\n"
    "======================= 1 passed, 0 warning in 0.01s ========================\n"
)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="proj", name="proj", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="ticket")
def ticket_fixture(session, workspace):
    return make_ticket(session, workspace)


def _active_tree(session, workspace, ticket, repo, *, parent_branch: str = "main"):
    if parent_branch and parent_branch != "main":
        git(repo, "branch", parent_branch, "main")
    run = make_run(session, workspace, ticket, "r1")
    service = WorktreeService(session, repo_path=str(repo))
    row = service.get_or_create_for_ticket(ticket, run.id, parent_branch=parent_branch)
    assert row is not None
    assert Path(row.worktree_path).is_dir()
    return run, row


def _no_diff_row(session, ticket) -> None:
    existing = session.exec(
        select(Artifact).where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.DIFF)
    ).all()
    assert existing == [], "skip tests must have no stored valid diff or they pass vacuously"


def test_both_composers_call_the_private_capture_helper():
    """AC-R6.1 One helper, not a duplicated if in each composer."""
    helper = inspect.getsource(artifact_service._capture_ticket_diff)
    ensure = inspect.getsource(ensure_diff_artifact)
    refresh = inspect.getsource(refresh_execution_artifacts)
    assert "_capture_ticket_diff(" in ensure
    assert "_capture_ticket_diff(" in refresh
    assert "live_diff_base" in helper
    assert "capture_git_diff(" in helper
    assert "live_diff_base" not in ensure
    assert "live_diff_base" not in refresh
    assert "capture_git_diff(" not in ensure
    assert "capture_git_diff(" not in refresh


def test_capture_git_diff_signature_has_no_against_parameter():
    """AC-R7.3 Do not add capture_git_diff(against=)."""
    assert list(inspect.signature(capture_git_diff).parameters) == ["workspace", "repo_root"]


def test_ensure_diff_artifact_skips_capture_when_live_diff_base_is_none(
    session, workspace, ticket, repo
):
    """AC-R6.2 parent_branch set + live_diff_base None → None, capture not called."""
    _active_tree(session, workspace, ticket, repo, parent_branch="integration/lg-root-1")
    _no_diff_row(session, ticket)
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=None) as live,
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        result = ensure_diff_artifact(session, ticket=ticket, workspace=workspace)
    assert result is None
    live.assert_called_once()
    capture.assert_not_called()
    _no_diff_row(session, ticket)


def test_refresh_execution_artifacts_skips_diff_capture_but_still_upserts_tests(
    session, workspace, ticket, repo
):
    """AC-R6.3 Same skip around diff capture only; test-artifact upsert still runs."""
    run, _row = _active_tree(
        session, workspace, ticket, repo, parent_branch="integration/lg-root-1"
    )
    run.agent_id = "test_designer"
    run.stage_key = "test-design"
    run.stdout = _PYTEST_STDOUT
    session.add(run)
    session.commit()
    _no_diff_row(session, ticket)
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=None) as live,
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        refresh_execution_artifacts(session, ticket=ticket, run=run, workspace=workspace)
    live.assert_called_once()
    capture.assert_not_called()
    _no_diff_row(session, ticket)
    tests = session.exec(
        select(Artifact).where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.TEST)
    ).all()
    assert tests, "test-artifact upsert still runs when diff capture is skipped"


def test_orm_default_main_parent_is_set_and_takes_the_live_base_path(
    session, workspace, ticket, repo
):
    """R5/R6: ORM default 'main' is set — fail-closed skip, not treated as unset."""
    _active_tree(session, workspace, ticket, repo, parent_branch="main")
    _no_diff_row(session, ticket)
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=None),
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        result = ensure_diff_artifact(session, ticket=ticket, workspace=workspace)
    assert result is None
    capture.assert_not_called()


def test_no_worktree_still_captures_vs_main(session, workspace, ticket, repo):
    """AC-R7.1 no worktree / parent_branch '' → capture_git_diff as today."""
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=_FAKE_SHA) as live,
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        result = ensure_diff_artifact(session, ticket=ticket, workspace=workspace)
    live.assert_not_called()
    capture.assert_called_once()
    args, kwargs = capture.call_args
    assert args == (workspace, repo)
    assert "against" not in kwargs
    assert result == _CAPTURED


def test_empty_parent_branch_on_a_directory_worktree_still_captures(
    session, workspace, ticket, repo
):
    """AC-R7.1 Empty parent_branch means unset; omit the live-base path."""
    _run, row = _active_tree(session, workspace, ticket, repo, parent_branch="main")
    row.parent_branch = ""
    session.add(row)
    session.commit()
    _no_diff_row(session, ticket)
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=_FAKE_SHA) as live,
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        result = ensure_diff_artifact(session, ticket=ticket, workspace=workspace)
    live.assert_not_called()
    capture.assert_called_once()
    args, kwargs = capture.call_args
    assert args == (workspace, Path(row.worktree_path))
    assert "against" not in kwargs
    assert result == _CAPTURED


def test_a_resolved_live_base_sha_is_discarded_and_capture_stays_vs_main(
    session, workspace, ticket, repo
):
    """AC-R7.2 parent_branch set AND live_diff_base returns a SHA → still vs-main."""
    _run, row = _active_tree(
        session, workspace, ticket, repo, parent_branch="integration/lg-root-1"
    )
    _no_diff_row(session, ticket)
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=_FAKE_SHA) as live,
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        result = ensure_diff_artifact(session, ticket=ticket, workspace=workspace)
    live.assert_called_once()
    assert live.call_args.args == (Path(row.worktree_path), "integration/lg-root-1")
    capture.assert_called_once()
    args, kwargs = capture.call_args
    assert args == (workspace, Path(row.worktree_path))
    assert "against" not in kwargs
    assert _FAKE_SHA not in args
    assert result == _CAPTURED


def test_missing_dir_captures_vs_main_and_does_not_call_live_diff_base(
    session, workspace, ticket, repo
):
    """AC-R7.4 Missing-dir checkout → capture is called; live_diff_base is not."""
    run = make_run(session, workspace, ticket, "r1")
    gone = repo.parent / "gone-worktree"
    session.add(
        Worktree(
            workspace_id=workspace.id,
            agent_run_id=run.id,
            ticket_id=ticket.id,
            parent_branch="integration/lg-root-1",
            worktree_path=str(gone),
            branch=ticket.branch,
            state=WorktreeState.ACTIVE,
        )
    )
    session.commit()
    _no_diff_row(session, ticket)
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=None) as live,
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        result = ensure_diff_artifact(session, ticket=ticket, workspace=workspace)
    live.assert_not_called()
    capture.assert_called_once()
    args, kwargs = capture.call_args
    assert args == (workspace, repo)
    assert "against" not in kwargs
    assert result == _CAPTURED


def test_fail_closed_does_not_refuse_a_stored_valid_vs_main_row(session, workspace, ticket, repo):
    """R7: stored sections-nonempty reuse stays; skip does not recapture it."""
    _active_tree(session, workspace, ticket, repo, parent_branch="integration/lg-root-1")
    stored = {
        "file": "old.py",
        "range": "main",
        "sections": [{"path": "old.py", "add": 1, "del": 0, "lines": []}],
    }
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.DIFF,
            title="old.py",
            content_json=json.dumps(stored),
        )
    )
    session.commit()
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=None) as live,
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        result = ensure_diff_artifact(session, ticket=ticket, workspace=workspace)
    live.assert_not_called()
    capture.assert_not_called()
    assert result == stored


# ---------------------------------------------------------------------------
# test-break — skip/capture mutations the design suite still lets through
# ---------------------------------------------------------------------------


def test_fail_closed_skip_asks_live_diff_base_on_the_worktree_not_the_shared_checkout(
    session, workspace, ticket, repo
):
    """R6: skip path must name the worktree. A shared-checkout probe is the missing-dir bug."""
    _run, row = _active_tree(
        session, workspace, ticket, repo, parent_branch="integration/lg-root-1"
    )
    _no_diff_row(session, ticket)
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=None) as live,
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        result = ensure_diff_artifact(session, ticket=ticket, workspace=workspace)
    assert result is None
    live.assert_called_once_with(Path(row.worktree_path), "integration/lg-root-1")
    assert live.call_args.args[0] != Path(workspace.repo_path)
    capture.assert_not_called()


def test_fail_closed_skip_ignores_a_stored_worktree_merge_base_column(
    session, workspace, ticket, repo
):
    """R8: never read Worktree.merge_base. A frozen cut SHA must not unblock skip. # CHECKPOINT"""
    _run, row = _active_tree(
        session, workspace, ticket, repo, parent_branch="integration/lg-root-1"
    )
    row.merge_base = _FAKE_SHA
    session.add(row)
    session.commit()
    _no_diff_row(session, ticket)
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=None),
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        result = ensure_diff_artifact(session, ticket=ticket, workspace=workspace)
    assert result is None
    capture.assert_not_called()
    _no_diff_row(session, ticket)


def test_a_stored_merge_base_column_is_not_passed_as_against(session, workspace, ticket, repo):
    """R7+R8: success path still two-arg vs-main; column SHA is not against=."""
    _run, row = _active_tree(
        session, workspace, ticket, repo, parent_branch="integration/lg-root-1"
    )
    frozen = "c" * 40
    row.merge_base = frozen
    session.add(row)
    session.commit()
    _no_diff_row(session, ticket)
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=_FAKE_SHA),
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        result = ensure_diff_artifact(session, ticket=ticket, workspace=workspace)
    capture.assert_called_once()
    args, kwargs = capture.call_args
    assert args == (workspace, Path(row.worktree_path))
    assert "against" not in kwargs
    assert frozen not in args
    assert _FAKE_SHA not in args
    assert result == _CAPTURED


def test_invalid_stored_diff_does_not_bypass_fail_closed_skip(session, workspace, ticket, repo):
    """R6+R7: empty sections are not valid reuse; skip still applies. # CHECKPOINT"""
    _active_tree(session, workspace, ticket, repo, parent_branch="integration/lg-root-1")
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.DIFF,
            title="old.py",
            content_json=json.dumps({"file": "old.py", "sections": []}),
        )
    )
    session.commit()
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=None),
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        result = ensure_diff_artifact(session, ticket=ticket, workspace=workspace)
    assert result is None
    capture.assert_not_called()


def test_refresh_discards_a_resolved_sha_and_still_upserts_tests(session, workspace, ticket, repo):
    """R6+R7: refresh success path is the same two-arg capture; tests still run."""
    run, row = _active_tree(session, workspace, ticket, repo, parent_branch="integration/lg-root-1")
    run.agent_id = "test_designer"
    run.stage_key = "test-design"
    run.stdout = _PYTEST_STDOUT
    session.add(run)
    session.commit()
    _no_diff_row(session, ticket)
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=_FAKE_SHA) as live,
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        refresh_execution_artifacts(session, ticket=ticket, run=run, workspace=workspace)
    live.assert_called_once_with(Path(row.worktree_path), "integration/lg-root-1")
    capture.assert_called_once()
    args, kwargs = capture.call_args
    assert args == (workspace, Path(row.worktree_path))
    assert "against" not in kwargs
    tests = session.exec(
        select(Artifact).where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.TEST)
    ).all()
    assert tests, "test-artifact upsert still runs when a live SHA is discarded"


def test_a_file_at_worktree_path_captures_vs_main_and_does_not_call_live_diff_base(
    session, workspace, ticket, repo
):
    """R5+R7: file is not a directory; composer must not merge-base the shared checkout. # CHECKPOINT"""
    run = make_run(session, workspace, ticket, "r1")
    not_a_tree = repo.parent / "not-a-tree"
    not_a_tree.write_text("a file, not a directory\n")
    session.add(
        Worktree(
            workspace_id=workspace.id,
            agent_run_id=run.id,
            ticket_id=ticket.id,
            parent_branch="integration/lg-root-1",
            worktree_path=str(not_a_tree),
            branch=ticket.branch,
            state=WorktreeState.ACTIVE,
        )
    )
    session.commit()
    _no_diff_row(session, ticket)
    with (
        mock.patch.object(artifact_service, "live_diff_base", return_value=None) as live,
        mock.patch.object(artifact_service, "capture_git_diff", return_value=_CAPTURED) as capture,
    ):
        result = ensure_diff_artifact(session, ticket=ticket, workspace=workspace)
    live.assert_not_called()
    capture.assert_called_once()
    args, kwargs = capture.call_args
    assert args == (workspace, repo)
    assert "against" not in kwargs
    assert result == _CAPTURED


def test_capture_helper_does_not_pass_against_or_a_branch_name_or_preferred_base():
    """R6+R7+R8: helper is skip-or-today's-capture, not a third git base."""
    helper = inspect.getsource(artifact_service._capture_ticket_diff)
    assert "against" not in helper
    assert "comparison_ref" not in helper
    assert ".merge_base" not in helper
    assert "_PREFERRED_BASE" not in helper
    assert "working tree" not in helper


def test_capture_git_diff_body_stays_vs_main_and_gains_no_against():
    """R8 leave-alone: capture_git_diff body is not the parent-SHA seam."""
    src = inspect.getsource(capture_git_diff)
    assert "live_diff_base" not in src
    assert "parent_comparison_ref" not in src
    assert "against=" not in src
    assert "_PREFERRED_BASE" in src


def test_git_base_ref_is_left_alone():
    """R8: git_base_ref is not rewritten onto parent_comparison_ref."""
    src = inspect.getsource(artifact_service.git_base_ref)
    assert "_PREFERRED_BASE" in src
    assert "origin/main" in src
    assert "parent_comparison_ref" not in src
    assert "live_diff_base" not in src


def test_complete_run_does_not_swallow_a_live_diff_base_failure():
    """R6: complete_run_tail has no try/except around refresh (run_completion.py:449-454)."""
    from loregarden.services.run_completion import complete_run_tail

    src = inspect.getsource(complete_run_tail)
    idx = src.index("refresh_execution_artifacts(")
    window = src[max(0, idx - 160) : idx + 280]
    assert "try:" not in window
    assert "except" not in window
