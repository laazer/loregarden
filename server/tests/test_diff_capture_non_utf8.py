"""A run's diff capture survives bytes that are not UTF-8.

Git diffs a file as text when it holds no NUL byte, so a committed PDF puts raw
bytes such as 0x81 in the patch. A strict decode raised out of run completion
and blocked a run whose agent had already finished.
"""

from pathlib import Path

import pytest
from loregarden.models.domain import Workspace
from loregarden.services.artifact_service import capture_git_diff
from tests.worktree_helpers import git

# Starts like a PDF, carries bytes no UTF-8 decoder accepts, and holds no NUL,
# so git treats it as text and prints it in the patch.
_PDF_LIKE = b"%PDF-1.4\n%\x81\xe2\xe3\xcf\xd3\nstream \x81\x9d\xff payload\nendstream\n"


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("base\n")
    git(repo, "add", "README.md")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "spike")
    results = repo / "spikes" / "results"
    results.mkdir(parents=True)
    (results / "render.pdf").write_bytes(_PDF_LIKE)
    git(repo, "add", "spikes")
    git(repo, "commit", "-q", "-m", "spike output")
    # The fixture's own premise: git must print this file as text, or the test
    # would pass without reaching the decode.
    numstat = git(repo, "diff", "--numstat", "main").stdout
    assert numstat.startswith(("1\t", "2\t", "3\t", "4\t", "5\t")), numstat
    return repo


def test_a_patch_with_non_utf8_bytes_is_captured_not_raised(repo: Path) -> None:
    ws = Workspace(slug="tin", name="tin", repo_path=str(repo))

    diff = capture_git_diff(ws, repo, against="main")

    assert diff is not None
    assert diff["file"] == "spikes/results/render.pdf"
    sections = {section["path"]: section for section in diff["sections"]}
    assert "spikes/results/render.pdf" in sections
    assert "�" in repr(sections["spikes/results/render.pdf"])
