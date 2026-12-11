"""A fix-capable gate leaves a file `.gitattributes` marks byte-exact alone.

The boundary is declared once, as git's `text` attribute unset (`-text`, or
`binary`), and both fixer paths read it: the gate autofix puts every such file
back after its commands run, and the pre-commit fixer passes them to no fixer.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.models.domain import Ticket, Workspace
from loregarden.services import verbatim_files
from loregarden.services.gates.gate_runner import run_gate_autofix
from loregarden.services.orchestration_profile import GatesConfig, OrchestrationProfile
from loregarden.services.verbatim_files import (
    VerbatimSnapshot,
    VerbatimUnreadable,
    restore,
    verbatim_paths,
)
from sqlmodel import Session
from tests.repo_paths import REPO_ROOT

#: CRLF and no final newline: what an end-of-file or line-ending fixer "fixes".
FIXTURE = b'{"recorded": true}\r\n{"second": 2}'
#: Rewrites every .json and .py in place the way a careless fixer would.
FIXER = (
    'python3 -c "import pathlib,sys\n'
    "for p in pathlib.Path(sys.argv[1]).rglob('*'):\n"
    "    if p.suffix in ('.json', '.py', '.snap') and '.git' not in p.parts:\n"
    "        p.write_bytes(p.read_bytes().replace(b'\\\\r\\\\n', b'\\\\n') + b'\\\\n')\" "
    "{workspace_root}"
)


def _git(repo: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        env=env,
    )


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    repo = tmp_path / "ws"
    (repo / "fixtures").mkdir(parents=True)
    (repo / ".gitattributes").write_text("fixtures/** -text\n*.snap binary\n")
    (repo / "fixtures" / "recorded.json").write_bytes(FIXTURE)
    (repo / "golden.snap").write_bytes(FIXTURE)
    (repo / "plain.json").write_bytes(FIXTURE)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed")
    # Untracked, and still declared byte-exact by the attribute.
    (repo / "fixtures" / "new.json").write_bytes(FIXTURE)
    return repo


def test_the_declaration_names_tracked_and_untracked_files_and_binary_ones(repo: Path) -> None:
    assert sorted(verbatim_paths(repo)) == [
        "fixtures/new.json",
        "fixtures/recorded.json",
        "golden.snap",
    ]


def test_outside_a_repository_nothing_is_declared(tmp_path: Path) -> None:
    assert verbatim_paths(tmp_path) == []


def test_a_repository_with_no_files_declares_nothing(tmp_path: Path) -> None:
    empty = tmp_path / "empty"  # tmp_path itself holds the test database
    empty.mkdir()
    _git(empty, "init", "-q", "-b", "main")
    assert verbatim_paths(empty) == []


def _done(returncode: int, stdout: bytes = b"", stderr: bytes = b"") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


@pytest.mark.parametrize(
    "replies",
    [
        [_done(128, stderr=b"fatal: index file corrupt")],
        [_done(0, stdout=b"fixtures/a.json\0"), _done(1, stderr=b"fatal: check-attr broke")],
    ],
    ids=["ls-files", "check-attr"],
)
def test_a_git_failure_is_unreadable_not_an_empty_declaration(tmp_path: Path, replies) -> None:
    with (
        mock.patch.object(verbatim_files, "run_git", side_effect=replies),
        pytest.raises(VerbatimUnreadable),
    ):
        verbatim_paths(tmp_path)


def test_a_gate_fixer_leaves_byte_exact_files_identical_and_says_it_put_them_back(
    repo: Path, isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "docker_capacity_enabled", False)
    profile = OrchestrationProfile(
        slug="demo", gates=GatesConfig(enabled=True, autofix_commands=[FIXER])
    )
    with Session(isolated_db) as session:
        result = run_gate_autofix(
            session,
            profile,
            Workspace(slug="demo", name="Demo", repo_path=str(repo)),
            Ticket(id="tid", external_id="lg-x-1", workspace_id="ws", title="t"),
            from_stage="implement",
            to_stage="review",
        )

    assert result.ran
    for rel in ("fixtures/recorded.json", "fixtures/new.json", "golden.snap"):
        assert (repo / rel).read_bytes() == FIXTURE, rel
    assert (repo / "plain.json").read_bytes() == b'{"recorded": true}\n{"second": 2}\n'
    assert "Restored byte-exact files" in result.output and "golden.snap" in result.output


def test_format_staged_passes_a_byte_exact_file_to_no_fixer(repo: Path) -> None:
    """The pre-commit fixer: ruff would reformat both files; only the unmarked one changes."""
    unformatted = b"x=( 1,2 )\r\n"
    (repo / "server").mkdir()
    (repo / "server" / "loose.py").write_bytes(unformatted)
    (repo / "server" / "kept.py").write_bytes(unformatted)
    (repo / ".gitattributes").write_text("server/kept.py -text\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    result = subprocess.run(
        [
            "bash",
            str(REPO_ROOT / ".lefthook" / "scripts" / "format-staged.sh"),
            "server/loose.py",
            "server/kept.py",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert (repo / "server" / "kept.py").read_bytes() == unformatted
    assert (repo / "server" / "loose.py").read_bytes() != unformatted
    assert "server/kept.py is byte-exact" in result.stdout


def test_restore_puts_back_changed_and_removed_files_and_names_only_those(
    tmp_path: Path,
) -> None:
    (tmp_path / "same.bin").write_bytes(b"\x00same")
    (tmp_path / "changed.bin").write_bytes(b"\x00fixed")
    taken = VerbatimSnapshot(
        root=tmp_path,
        contents={
            "same.bin": b"\x00same",
            "changed.bin": b"\x00original",
            "gone/deep/removed.bin": b"\x00removed",
        },
    )

    assert sorted(restore(taken)) == ["changed.bin", "gone/deep/removed.bin"]
    assert (tmp_path / "changed.bin").read_bytes() == b"\x00original"
    assert (tmp_path / "gone" / "deep" / "removed.bin").read_bytes() == b"\x00removed"
