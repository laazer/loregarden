"""A merged result must keep every line the target contributed (lg-milestone-that-1513).

Real commits throughout: the check reads git, so a fake would test the fake.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from loregarden.services.merge_preservation import DroppedLine, target_preserved
from tests.worktree_helpers import git


def _runner(repo: Path, index: Path):
    """`git` in ``repo`` against a scratch ``index``, returning its stripped stdout."""
    env = {"GIT_INDEX_FILE": str(index), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    env |= {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }

    def run(*args: str, stdin: str | None = None) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=repo,
            env=env,
            input=stdin,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    return run


def _commit(repo: Path, parents: list[str], files: dict[str, str], message: str) -> str:
    """A commit holding exactly ``files`` on top of ``parents``, made without a checkout."""
    index = repo / ".git" / f"index-{message}"
    run = _runner(repo, index)
    for path, content in files.items():
        blob = run("hash-object", "-w", "--stdin", stdin=content)
        run("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
    tree = run("write-tree")
    index.unlink()
    flags = [arg for parent in parents for arg in ("-p", parent)]
    return run("commit-tree", tree, *flags, "-m", message)


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    return repo


@pytest.fixture(name="history")
def history_fixture(repo):
    """base → target (main added lines) and base → source (the branch's work)."""
    base = _commit(repo, [], {"a.txt": "one\ntwo\n", "b.txt": "keep\n"}, "base")
    target = _commit(
        repo, [base], {"a.txt": "one\ntwo\nmain-a\n", "b.txt": "keep\nmain-b\nmain-b\n"}, "target"
    )
    source = _commit(
        repo, [base], {"a.txt": "one\ntwo\n", "b.txt": "keep\n", "c.txt": "w\n"}, "src"
    )
    return base, target, source


def test_a_result_holding_every_target_line_is_preserved(repo, history):
    _, target, source = history
    result = _commit(
        repo,
        [target],
        {"a.txt": "one\ntwo\nmain-a\n", "b.txt": "keep\nmain-b\nmain-b\n", "c.txt": "w\n"},
        "ok",
    )

    report = target_preserved(repo, target_sha=target, source_sha=source, result_sha=result)

    assert report.ok, report.detail


def test_a_line_dropped_from_a_file_that_merged_cleanly_is_lost(repo, history):
    """The prior art looks only at conflicted files; b.txt never conflicted."""
    _, target, source = history
    result = _commit(
        repo, [target], {"a.txt": "one\ntwo\nmain-a\n", "b.txt": "keep\nmain-b\n"}, "dropped"
    )

    report = target_preserved(repo, target_sha=target, source_sha=source, result_sha=result)

    assert not report.ok
    assert [(lost.file, lost.line, lost.missing) for lost in report.lost] == [
        ("b.txt", "main-b", 1)
    ], "the target added main-b twice; once is a loss"


def test_a_line_the_source_deleted_is_its_change_not_a_loss(repo):
    base = _commit(repo, [], {"a.txt": "old\nshared\n"}, "base")
    target = _commit(repo, [base], {"a.txt": "old\nshared\nshared\n"}, "target")
    source = _commit(repo, [base], {"a.txt": "old\n"}, "source")
    result = _commit(repo, [target], {"a.txt": "old\nshared\n"}, "result")

    report = target_preserved(repo, target_sha=target, source_sha=source, result_sha=result)

    assert report.ok, report.detail


def test_only_a_declared_drop_is_waived(repo, history):
    _, target, source = history
    result = _commit(repo, [target], {"a.txt": "one\ntwo\n", "b.txt": "keep\n"}, "dropped")
    declared = [DroppedLine(file="a.txt", line="main-a", reason="superseded by c.txt")]

    report = target_preserved(
        repo, target_sha=target, source_sha=source, result_sha=result, declared=declared
    )

    assert {lost.file for lost in report.lost} == {"b.txt"}


def test_structural_failures_come_first(repo, history):
    _, target, source = history
    wrong_parent = _commit(
        repo,
        [source],
        {"a.txt": "one\ntwo\nmain-a\n", "b.txt": "keep\nmain-b\nmain-b\n"},
        "wrong-parent",
    )
    marker = _commit(
        repo,
        [target],
        {"a.txt": "one\n<<<<<<< ours\ntwo\nmain-a\n", "b.txt": "keep\nmain-b\nmain-b\n"},
        "marker",
    )

    parent_report = target_preserved(
        repo, target_sha=target, source_sha=source, result_sha=wrong_parent
    )
    marker_report = target_preserved(repo, target_sha=target, source_sha=source, result_sha=marker)

    assert not parent_report.ok and parent_report.structural
    assert not marker_report.ok and any("a.txt" in s for s in marker_report.structural)


def test_git_that_cannot_answer_raises_rather_than_passing(repo, history):
    _, target, source = history
    with pytest.raises(RuntimeError):
        target_preserved(repo, target_sha=target, source_sha=source, result_sha="f" * 40)


def _commit_with_binary(repo: Path, parent: str, text_files: dict[str, str], path: str) -> str:
    """``parent``'s tree plus a real binary blob at ``path`` (a PNG's first bytes)."""
    index = repo / ".git" / "index-binary"
    run = _runner(repo, index)
    for name, content in text_files.items():
        blob = run("hash-object", "-w", "--stdin", stdin=content)
        run("update-index", "--add", "--cacheinfo", f"100644,{blob},{name}")
    raw = repo / "blob.bin"
    raw.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(range(256)))
    blob = run("hash-object", "-w", str(raw))
    raw.unlink()
    run("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
    tree = run("write-tree")
    index.unlink()
    return run("commit-tree", tree, "-p", parent, "-m", "binary")


def _commit_with_text_looking_bytes(repo: Path, parent: str, text_files: dict[str, str]) -> str:
    """``parent``'s tree plus a file git diffs as text whose bytes are not UTF-8.

    A PDF header: `%PDF-1.7` then `%\x81\x81\x81\x81`, and no NUL anywhere, so
    git's binary heuristic (a NUL in the first 8000 bytes) calls it text and
    writes those bytes into the diff itself.
    """
    index = repo / ".git" / "index-textish"
    run = _runner(repo, index)
    for name, content in text_files.items():
        blob = run("hash-object", "-w", "--stdin", stdin=content)
        run("update-index", "--add", "--cacheinfo", f"100644,{blob},{name}")
    raw = repo / "blob.pdf"
    raw.write_bytes(b"%PDF-1.7\n%\x81\x81\x81\x81\n1 0 obj\n")
    blob = run("hash-object", "-w", str(raw))
    raw.unlink()
    run("update-index", "--add", "--cacheinfo", f"100644,{blob},docs/sheet.pdf")
    tree = run("write-tree")
    index.unlink()
    return run("commit-tree", tree, "-p", parent, "-m", "pdf")


def test_a_diff_of_undecodable_bytes_does_not_raise_out_of_the_check(repo, history):
    """The *diff* carries the bytes, not only the blob.

    `_file_lines` reads a blob leniently, but the lines a target contributed are
    read from `git diff -U0`, whose output holds the raw bytes of any file git
    diffs as text. A tinkercg render spike added PDFs with `%\x81\x81\x81\x81`
    in their header and no NUL: the diff was undecodable and the whole
    merge-queue cycle died on it (lg-carry-product-3311).
    """
    base, _, _ = history
    target = _commit_with_text_looking_bytes(
        repo, base, {"a.txt": "one\ntwo\nmain-a\n", "b.txt": "keep\n"}
    )
    source = _commit(repo, [base], {"a.txt": "one\ntwo\nsrc\n", "b.txt": "keep\n"}, "src")
    result = _commit_with_text_looking_bytes(
        repo, target, {"a.txt": "one\ntwo\nmain-a\nsrc\n", "b.txt": "keep\n"}
    )

    report = target_preserved(repo, target_sha=target, source_sha=source, result_sha=result)

    assert report.ok, report
    assert not report.structural


def test_a_binary_file_in_the_result_does_not_raise_out_of_the_check(repo, history):
    """A merged tree carrying a PNG is read, not decoded: the cycle must not die on it."""
    _, target, source = history
    result = _commit_with_binary(
        repo,
        target,
        {"a.txt": "one\ntwo\nmain-a\n", "b.txt": "keep\nmain-b\nmain-b\n"},
        "art/sprite.png",
    )

    report = target_preserved(repo, target_sha=target, source_sha=source, result_sha=result)

    assert report.ok, report
    assert not report.structural
