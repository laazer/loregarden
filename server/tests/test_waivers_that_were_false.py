"""Suppressions whose `silent-ok:` reason did not hold, each now said out loud.

An audit of every Python waiver checked each reason against the code. These
are the handlers where the claim was false: the "next pass" never retried, the
"other guard" never ran, or "failed" and "nothing" came back as one value.
Each test pins that the failure is now visible (a refusal, a raise, or a
warning), and that the ordinary, legitimately quiet case stays quiet.
"""

import fcntl
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from loregarden.agents import unleased_suite_guard
from loregarden.models.domain import WorkItemType, WorktreeState
from loregarden.services import (
    conflict_detector,
    monitor_escalation,
    review_launcher,
    sandbox_snapshot,
    tool_call_line,
    usage_service,
    worktree_service,
)
from loregarden.services.git import git_merge_noco
from loregarden.services.reference_survey import licence
from loregarden.services.tickets import ticket_template_file
from loregarden.services.tree_root import TargetBranchError


def _completed(returncode: int, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout="", stderr=stderr)


def test_a_suite_command_nested_too_deeply_to_read_is_refused() -> None:
    """The waiver said the stash guard refuses it; that guard only reads
    commands naming `stash`, so a deep pytest passed every guard."""
    nested = "$(" * 5000 + "pytest -n 8" + ")" * 5000
    assert "nested too deeply" in unleased_suite_guard.denial(nested)


def test_a_vanished_review_log_is_warned_about(tmp_path: Path) -> None:
    with mock.patch.object(review_launcher.logger, "warning") as warn:
        assert review_launcher._tail(tmp_path / "gone.log") == []
    warn.assert_called_once()


def test_a_malformed_tool_use_block_is_warned_about_and_a_text_block_is_not() -> None:
    with mock.patch.object(tool_call_line.logger, "warning") as warn:
        lines = tool_call_line.tool_call_lines(
            [{"type": "text", "text": 3}, "plain", {"type": "tool_use", "name": "Read", "input": 7}]
        )
    assert lines == []
    assert warn.call_count == 1


def test_a_finding_that_is_not_a_json_object_is_warned_about() -> None:
    corrupt = SimpleNamespace(id="a1", content_json="{not json")
    listed = SimpleNamespace(id="a2", content_json="[1, 2]")
    empty = SimpleNamespace(id="a3", content_json=None)
    with mock.patch.object(monitor_escalation.logger, "warning") as warn:
        assert monitor_escalation._parse_payload(corrupt) is None
        assert monitor_escalation._parse_payload(listed) is None
        assert monitor_escalation._parse_payload(empty) is None
    assert warn.call_count == 2
    assert monitor_escalation._parse_payload(
        SimpleNamespace(id="a4", content_json=json.dumps({"summary": "s"}))
    ) == {"summary": "s"}


def test_an_unreadable_last_seen_is_warned_about_and_an_absent_one_is_not() -> None:
    artifact = SimpleNamespace(id="a1")
    with mock.patch.object(monitor_escalation.logger, "warning") as warn:
        assert monitor_escalation._parse_last_seen(artifact, None) is None
        assert monitor_escalation._parse_last_seen(artifact, "   ") is None
        assert warn.call_count == 0
        assert monitor_escalation._parse_last_seen(artifact, 12) is None
        assert monitor_escalation._parse_last_seen(artifact, "yesterday") is None
        assert warn.call_count == 2
    parsed = monitor_escalation._parse_last_seen(artifact, "2026-12-10T01:02:03Z")
    assert parsed is not None and parsed.tzinfo is not None


def test_an_abort_that_leaves_the_probe_merge_behind_fails_the_check(tmp_path: Path) -> None:
    with mock.patch.object(
        conflict_detector, "run_git", side_effect=[_completed(128, "boom"), _completed(0)]
    ):
        with pytest.raises(RuntimeError, match="left the probe's merge in progress"):
            conflict_detector._abort_probe_merge(tmp_path)


def test_an_abort_with_no_merge_to_undo_is_fine(tmp_path: Path) -> None:
    with mock.patch.object(
        conflict_detector, "run_git", side_effect=[_completed(128, "no merge"), _completed(1)]
    ):
        conflict_detector._abort_probe_merge(tmp_path)


def test_a_failed_worktree_prune_is_warned_about() -> None:
    service = worktree_service.WorktreeService.__new__(worktree_service.WorktreeService)
    service.session = mock.MagicMock()
    service.repo_path = Path("/nowhere")
    with (
        mock.patch.object(worktree_service, "run_git", return_value=_completed(1, "locked")),
        mock.patch.object(worktree_service.logger, "warning") as warn,
    ):
        service._retire_missing(
            SimpleNamespace(id="wt-1", ticket_id=None, state=WorktreeState.ACTIVE, cleaned_at=None)
        )
    warn.assert_called_once()


@pytest.mark.parametrize(
    ("kind", "warned"), [(WorkItemType.INITIATIVE, False), (WorkItemType.TASK, True)]
)
def test_only_a_non_initiative_with_no_tree_is_warned_about(kind, warned: bool) -> None:
    ticket = SimpleNamespace(work_item_type=kind, external_id="lg-x-1")
    with (
        mock.patch.object(
            ticket_template_file, "subtree_root", side_effect=TargetBranchError("no tree")
        ),
        mock.patch.object(ticket_template_file.logger, "warning") as warn,
    ):
        assert ticket_template_file._integration_branch(mock.MagicMock(), ticket) == ""
    assert warn.called is warned


def test_an_unreadable_lock_record_is_a_lock_failure_not_an_empty_note(tmp_path: Path) -> None:
    lock = tmp_path / "snapshot.lock"
    with (
        mock.patch.object(sandbox_snapshot.os, "pread", side_effect=OSError(5, "EIO")),
        pytest.raises(sandbox_snapshot.SandboxSnapshotError, match="reading the record in"),
    ):
        sandbox_snapshot._take_over_the_note(lock, 999)


def test_a_refusal_names_a_holder_whose_record_cannot_be_read(tmp_path: Path) -> None:
    lock = tmp_path / sandbox_snapshot.LOCK_FILE_NAME
    lock.write_text("")
    holder = os.open(lock, os.O_RDWR)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with (
            mock.patch.object(sandbox_snapshot.os, "pread", side_effect=OSError(5, "EIO")),
            pytest.raises(sandbox_snapshot.SandboxSnapshotError, match="could not be read"),
        ):
            sandbox_snapshot._claim_lock(tmp_path)
    finally:
        os.close(holder)


def test_an_undecided_ancestry_is_warned_about(tmp_path: Path) -> None:
    with (
        mock.patch.object(git_merge_noco, "_git", return_value=_completed(128)),
        mock.patch.object(git_merge_noco.logger, "warning") as warn,
    ):
        assert git_merge_noco.is_ancestor(tmp_path, "main", "feature") is False
    warn.assert_called_once()
    with (
        mock.patch.object(git_merge_noco, "_git", return_value=_completed(1)),
        mock.patch.object(git_merge_noco.logger, "warning") as quiet,
    ):
        assert git_merge_noco.is_ancestor(tmp_path, "main", "other") is False
    quiet.assert_not_called()


def test_a_corrupt_transcript_row_is_warned_about() -> None:
    with mock.patch.object(usage_service.logger, "warning") as warn:
        assert usage_service._transcript_row('{"usage": {') is None
    warn.assert_called_once()


def test_an_unparseable_manifest_is_warned_about(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text("{not json")
    with mock.patch.object(licence.logger, "warning") as warn:
        assert licence._manifest_claim(tmp_path, "package.json") == ""
    warn.assert_called_once()
