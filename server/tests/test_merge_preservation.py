"""A merged result must keep every line the target contributed (lg-milestone-that-1513).

Real commits throughout: the check reads git, so a fake would test the fake.
"""

from __future__ import annotations

import ast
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


#: A PDF's header and a run of high bytes: not valid UTF-8, and with no NUL in
#: the first 8000 bytes, so git diffs it as text and its raw bytes reach the
#: diff output a caller decodes (lg-carry-product-3311).
_UNDECODABLE_NO_NUL = b"%PDF-1.7\n%" + b"\x81\x81\x81\x81" + b"\nstream\n" + b"\xc3\x28" * 64


def _commit_with_undecodable_text(
    repo: Path, parents: list[str], text_files: dict[str, str], path: str, message: str
) -> str:
    """``text_files`` plus a NUL-free blob at ``path`` that is not valid UTF-8."""
    index = repo / ".git" / f"index-{message}"
    run = _runner(repo, index)
    for name, content in text_files.items():
        blob = run("hash-object", "-w", "--stdin", stdin=content)
        run("update-index", "--add", "--cacheinfo", f"100644,{blob},{name}")
    raw = repo / "undecodable.bin"
    raw.write_bytes(_UNDECODABLE_NO_NUL)
    blob = run("hash-object", "-w", str(raw))
    raw.unlink()
    run("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
    tree = run("write-tree")
    index.unlink()
    flags = [arg for parent in parents for arg in ("-p", parent)]
    return run("commit-tree", tree, *flags, "-m", message)


def test_a_diff_carrying_undecodable_bytes_does_not_raise_and_still_reports_losses(repo):
    """git diffs a NUL-free PDF as text; decoding that strictly killed the cycle.

    The target adds both the PDF and a text line, so the PDF's raw bytes are in
    `git diff -U0`'s output for the very call that must still find the lost line.
    """
    base = _commit(repo, [], {"a.txt": "one\n"}, "base")
    target = _commit_with_undecodable_text(
        repo, [base], {"a.txt": "one\nmain-a\n"}, "spikes/results/out.pdf", "target"
    )
    source = _commit(repo, [base], {"a.txt": "one\n", "c.txt": "w\n"}, "source")
    result = _commit_with_undecodable_text(
        repo, [target], {"a.txt": "one\n", "c.txt": "w\n"}, "spikes/results/out.pdf", "result"
    )

    report = target_preserved(repo, target_sha=target, source_sha=source, result_sha=result)

    assert not report.ok
    assert [(lost.file, lost.line) for lost in report.lost] == [("a.txt", "main-a")]


def test_a_landing_whose_diff_holds_undecodable_bytes_still_passes(repo):
    """The same diff, with nothing lost: the queue must advance rather than stop."""
    base = _commit(repo, [], {"a.txt": "one\n"}, "base")
    target = _commit_with_undecodable_text(
        repo, [base], {"a.txt": "one\nmain-a\n"}, "spikes/results/out.pdf", "target"
    )
    source = _commit(repo, [base], {"a.txt": "one\n", "c.txt": "w\n"}, "source")
    result = _commit_with_undecodable_text(
        repo,
        [target],
        {"a.txt": "one\nmain-a\n", "c.txt": "w\n"},
        "spikes/results/out.pdf",
        "result",
    )

    report = target_preserved(repo, target_sha=target, source_sha=source, result_sha=result)

    assert report.ok, report.detail


def test_no_git_call_in_the_module_decodes_strictly():
    """Prevention: a strict decode here is the species that bit twice (#1352, 3311).

    git hands this module whole diffs and whole blobs, either of which may hold
    bytes that are not UTF-8, so every call reads bytes and decodes through
    `_text`. A new `text=True` would reintroduce the crash on a file nobody
    tested with, so the keyword is read off the call itself rather than grepped
    for -- the prose above says it too.
    """
    source = (
        Path(__file__).resolve().parents[1] / "loregarden" / "services" / "merge_preservation.py"
    ).read_text()

    decoding_calls = [
        keyword.arg
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "run_git"
        for keyword in node.keywords
        if keyword.arg in {"text", "encoding", "universal_newlines"}
    ]

    assert not decoding_calls, f"read bytes and decode through _text instead: {decoding_calls}"
