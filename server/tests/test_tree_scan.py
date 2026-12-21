"""Which shell searches count as reading the whole tree, and what a run stores about them.

The commands are shapes taken from live transcripts (2026-12-14 to 12-21): an
alternation written `\\|`, a `cd` left over from an earlier call, a worktree
path held in a variable.
"""

from __future__ import annotations

import json
import subprocess

import pytest
from loregarden.agents.executors.run_evidence import record_run_evidence
from loregarden.agents.executors.tree_scan import (
    TrackedTree,
    extract_tree_scans,
    record_tree_scans,
    scans_in_command,
)
from loregarden.models.domain import AgentRun
from loregarden.services.git.git_subprocess import run_git
from tests.retrieval_fixtures import (  # noqa: F401 - fixtures by name
    make_run_fixture,
    session_fixture,
)

ROOT = "/repo"
#: server/ is 6 of 10 files, server/app/ 3, client/ 3, docs/ 1.
TREE = TrackedTree.of(
    ROOT,
    [
        *(f"server/app/m{n}.py" for n in range(3)),
        *(f"server/tests/t{n}.py" for n in range(3)),
        *(f"client/src/c{n}.ts" for n in range(3)),
        "docs/guide.md",
    ],
)


def scopes(command: str, cwd: str = "") -> list[str]:
    return [scan.scope for scan in scans_in_command(command, TREE, cwd)[0]]


@pytest.mark.parametrize(
    ("command", "scope"),
    [
        ("grep -rn foo .", "."),
        ("grep -rn foo", "."),
        ("grep -rln 'a\\|b' --include=*.py server/", "server"),
        ('grep -rn "a\\|b" . | grep -v test | head -5', "."),
        ("grep -rn -A 25 foo server", "server"),
        ("grep -rnA3 foo server", "server"),
        ("grep -r -e foo -e bar .", "."),
        ("grep -rn foo server/app server/tests client", "client server/app server/tests"),
        ("grep -rn foo /repo/server 2>/dev/null", "server"),
        ("grep -rn foo /repo", "."),
        ("cd server && grep -rn foo .", "server"),
        ("W=/repo\ngrep -rn foo $W/server", "server"),
        ("rg foo", "."),
        ("rg -t py foo server", "server"),
        ("git grep -n foo", "."),
        ("git grep -n foo origin/main -- server", "server"),
        ("git -C /repo/server grep foo", "server"),
        ("git grep foo -- '*.py'", "."),
        ("timeout 60 grep -rn foo .", "."),
        ("for x in 1; do grep -rn foo .; done", "."),
        ("if grep -rq foo .; then echo y; fi", "."),
    ],
)
def test_a_search_of_most_of_the_tree_is_a_scan(command, scope):
    assert scopes(command) == [scope]


@pytest.mark.parametrize(
    "command",
    [
        "grep -n foo server/app/m1.py",
        "grep -rn foo server/app",
        "grep -rn foo client/src/",
        # A pipe feeds these: they read their input, not the tree.
        "cat server/app/m1.py | rg foo",
        "git ls-files | grep server",
        "rg --files",
        # Text about a search, not a search.
        "echo 'grep -rn foo .'",
        "cat <<'EOF'\ngrep -rn foo .\nEOF",
        "# grep -rn foo .\nls",
        # Scopes nothing here can resolve are left out, not guessed at.
        "grep -rn foo $(cat list)",
        "grep -rn foo $UNSET/server",
        "grep -rn foo /elsewhere",
        "find . -name '*.py'",
        "git log --grep foo",
        # The parser stops at an unbalanced quote instead of raising.
        'echo "unterminated\ngrep -rn foo .',
    ],
)
def test_a_scoped_search_or_no_search_is_not_a_scan(command):
    assert scopes(command) == []


def test_a_scan_carries_its_cost():
    (scan,), _ = scans_in_command("grep -rn foo server", TREE)
    assert (scan.files, scan.tree_files) == (6, 10)
    assert scan.command == "grep -rn foo server"


def test_overlapping_scopes_are_counted_once():
    (scan,), _ = scans_in_command("grep -rn foo server server/app", TREE)
    assert scan.files == 6


def _claude(*blocks: tuple[str, dict]) -> str:
    return "\n".join(
        json.dumps(
            {
                "type": "assistant",
                "message": {"content": [{"type": "tool_use", "name": name, "input": args}]},
            }
        )
        for name, args in blocks
    )


def _codex(command: str) -> str:
    return json.dumps(
        {
            "type": "item.started",
            "item": {"id": "1", "type": "command_execution", "command": command},
        }
    )


def test_claudes_working_directory_carries_to_the_next_call():
    stdout = _claude(("Bash", {"command": "cd server"}), ("Bash", {"command": "grep -rn foo ."}))
    assert [scan.scope for scan in extract_tree_scans(stdout, TREE)] == ["server"]


def test_codex_starts_each_command_at_the_root():
    stdout = "\n".join([_codex("cd client"), _codex('/bin/zsh -lc "grep -rn foo ."')])
    assert [scan.scope for scan in extract_tree_scans(stdout, TREE)] == ["."]


def test_the_search_tools_are_judged_like_the_shell():
    claude = _claude(("Grep", {"pattern": "foo"}), ("Grep", {"pattern": "foo", "path": "docs"}))
    cursor = json.dumps(
        {
            "type": "tool_call",
            "subtype": "started",
            "tool_call": {"grepToolCall": {"args": {"pattern": "foo", "path": "/repo/server"}}},
        }
    )
    found = extract_tree_scans(f"{claude}\n{cursor}\nnot json", TREE)
    assert [scan.scope for scan in found] == [".", "server"]


@pytest.fixture
def checkout(tmp_path):
    for path in ("a/one.py", "a/two.py", "b.py"):
        target = tmp_path / path
        target.parent.mkdir(exist_ok=True)
        target.write_text("x = 1\n")
    for args in (["init", "-q"], ["add", "-A"]):
        run_git(args, cwd=tmp_path, check=True, capture_output=True)
    return tmp_path


def test_a_finished_run_records_its_scans(session, make_run, checkout, monkeypatch):
    """Through `record_run_evidence`, the call every finished dispatch makes."""
    run = make_run()
    monkeypatch.setattr(
        "loregarden.agents.executors.run_evidence.record_changed_paths", lambda *_a: None
    )
    monkeypatch.setattr(
        "loregarden.agents.executors.run_evidence.record_usage", lambda *_a, **_k: None
    )
    record_run_evidence(
        session,
        run,
        repo_root=checkout,
        paths_before=set(),
        stdout=_claude(("Bash", {"command": "grep -rn foo ."})),
        invocation=None,
    )
    stored = session.get(AgentRun, run.id)
    assert json.loads(stored.tree_scans_json) == [
        {"command": "grep -rn foo .", "scope": ".", "files": 3, "tree_files": 3}
    ]
    assert stored.tree_scans_recorded_at is not None


def test_a_run_that_scanned_nothing_differs_from_one_nobody_looked_at(
    session, make_run, checkout, monkeypatch, caplog
):
    looked, unread = make_run(), make_run()
    record_tree_scans(session, looked, "", checkout)

    def refuse(*_args, **_kwargs):
        raise subprocess.CalledProcessError(128, "git")

    monkeypatch.setattr("loregarden.agents.executors.tree_scan.run_git", refuse)
    record_tree_scans(session, unread, _claude(("Bash", {"command": "rg foo"})), checkout)

    assert (looked.tree_scans_json, unread.tree_scans_json) == ("[]", "[]")
    assert looked.tree_scans_recorded_at is not None
    assert unread.tree_scans_recorded_at is None
    assert "could not list the tracked files" in caplog.text


def test_a_run_that_never_searched_starts_no_git_process(session, make_run, checkout, monkeypatch):
    """Every stage pays for this, and most of what it would list is never asked about."""
    calls = []
    monkeypatch.setattr(
        "loregarden.agents.executors.tree_scan.run_git", lambda *args, **_kw: calls.append(args)
    )
    run = make_run()
    record_tree_scans(session, run, _claude(("Bash", {"command": "ls server"})), checkout)
    assert calls == []
    assert run.tree_scans_recorded_at is not None
