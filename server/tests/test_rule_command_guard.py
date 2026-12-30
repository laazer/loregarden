"""The commands an operator's check refuses, and the throwaway repositories it leaves alone."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from loregarden.agents.rule_command_guard import (
    RULE_CHECKS_ENV,
    Walk,
    broken_pattern,
    denial,
    nothing_on_disk,
    pattern_problem,
)
from tests.worktree_helpers import git, make_repo

GUARD = Path(__file__).parents[1] / "loregarden" / "agents" / "rule_command_guard.py"
REPO = "/Users/someone/project"


def broken(command: str, *patterns: str, cwd: str = REPO) -> str:
    return broken_pattern(Walk(REPO, nothing_on_disk), list(patterns), command, cwd)


@pytest.mark.parametrize(
    ("pattern", "command"),
    [
        ("git push", "git push"),
        ("git push", "git -C /Users/someone/project -c a.b=c push -u origin x"),
        ("git push", "cd client && npm test; git push origin x 2>&1 | tail -3"),
        ("git push", "timeout 60 git push"),
        ("git push", "sh -c 'git push'"),
        ("git push", "if true; then git push; fi"),
        ("git push", "X=1 /usr/bin/git push"),
        ("git push --force", "git push origin x --force"),
        ("git push --force", "git push --force=yes origin x"),
        ("rm -rf", "rm -fr build"),
        ("rm -rf", "rm -r -f build"),
        ("npm run deploy*", "npm run deploy:prod"),
        ("npm publish", "cd /tmp/x && npm publish"),
        ("pkill", "pkill -f server"),
        ("gh release create", "gh -R owner/repo release create v5"),
        ("gh release create", "gh release -R owner/repo create v5"),
        ("npm publish", "npm --prefix client publish"),
        ("docker compose up", "docker compose -f x.yml up -d"),
        ("./scripts/deploy.sh", "./scripts/deploy.sh"),
        ("./scripts/deploy.sh --now", "cd scripts && ./deploy.sh --now"),
    ],
)
def test_a_command_matches_its_line(pattern, command):
    assert broken(command, pattern) == pattern


@pytest.mark.parametrize(
    ("pattern", "command"),
    [
        ("git push", 'git commit -m "git push"'),
        ("git push", "echo git push"),
        ("git push", "git stash push -q"),
        ("git push", "git log --grep push"),
        ("git push", "cat <<'EOF'\ngit push\nEOF"),
        ("git push --force", "git push origin x"),
        ("git push --force", "git push --force-with-lease origin x"),
        ("rm -rf", "rm -r build"),
        ("npm run deploy", "npm run build"),
        ("gh release create", "gh release view v5 --json create"),
        ("gh release create", "gh -R owner/repo release view create"),
        ("./scripts/deploy.sh", "./scripts/build.sh deploy.sh"),
    ],
)
def test_text_that_only_looks_like_it_does_not(pattern, command):
    assert broken(command, pattern) == ""


@pytest.mark.parametrize(
    "command",
    [
        # As runs run_232c81, run_f375f6, run_53bee7 and run_d42fe5 wrote them.
        "cd /tmp && rm -rf r && mkdir r && cd r && git init -q -b main . && git init --bare -q "
        'origin.git && git remote add origin "$(pwd)/origin.git" && git push -q -u origin main',
        "cd /tmp && mkdir l && cd l && git init -q --bare remote.git && git init -q work && cd "
        "work && git remote add origin ../remote.git && git push -q origin HEAD:refs/heads/p/x",
        'T=$(mktemp -d /tmp/mbXXXX); cd "$T"\ngit init -q -b main .; git push origin main',
        "(cd /tmp/x && git init && git push)",
        "git init -q /tmp/x; git -C /tmp/x push",
        "git init /tmp/x && cd /tmp/x && sh -c 'git push'",
    ],
)
def test_a_push_in_a_repository_the_run_made_to_try_something_is_let_through(command):
    assert broken(command, "git push") == ""


@pytest.mark.parametrize(
    "command",
    [
        "git init /tmp/x; git push",
        "(cd /tmp/x && git init); git push",
        "D=$(cd /tmp/x && git init && pwd); git push",
        "cd /tmp/never-made && git push",
        "cd /tmp/x && git init && git remote add origin git@github.com:a/b.git && git push",
        "cd /tmp/x && git init && git push https://github.com/a/b.git main",
        "cd /tmp/x && git init && git push /Users/someone/project main",
        "git clone git@github.com:a/b.git /tmp/x && cd /tmp/x && git push",
        "git worktree add /tmp/x main && cd /tmp/x && git push",
        "cd /tmp/x && git init && GIT_DIR=/Users/someone/project/.git git push",
        "cd /tmp/x && git init && git --git-dir=/Users/someone/project/.git push",
        "cd /tmp/x && git init && cd - && git push",
        "cd $SOMEWHERE && git init && git push",
        "mktemp -d; cd `cat where`; git push",
    ],
)
def test_a_real_repository_is_never_taken_for_a_throwaway_one(command):
    assert broken(command, "git push") == "git push"


def test_a_repository_made_by_an_earlier_command_is_still_one_the_run_made():
    walk = Walk(REPO, nothing_on_disk)
    assert broken_pattern(walk, ["git push"], "git init /tmp/x", REPO) == ""
    assert broken_pattern(walk, ["git push"], "cd /tmp/x && git push", REPO) == ""


def _config(repo: Path, on_break: str = "refuse") -> str:
    check = {"rule": "Leave pushing to the queue", "patterns": ["git push"], "on_break": on_break}
    return json.dumps({"repo": str(repo), "checks": [check]})


@pytest.fixture(name="scratch")
def scratch_fixture(tmp_path, monkeypatch):
    """A temp folder the guard knows, with a repository standing in it."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    git(scratch, "init", "-q")
    return scratch


def test_a_standing_throwaway_repository_is_read_from_disk(scratch, tmp_path):
    configured = _config(tmp_path / "own")
    assert denial("git push", str(scratch), configured) == ""
    git(scratch, "remote", "add", "origin", "git@github.com:a/b.git")
    assert "git push" in denial("git push", str(scratch), configured)


def test_the_runs_own_repository_is_real_even_under_a_temp_folder(scratch):
    assert denial("git push", str(scratch), _config(scratch))


def test_a_worktree_of_a_real_repository_is_real_wherever_it_stands(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(
        "loregarden.agents.rule_command_guard._temp_roots", lambda: (os.path.realpath(temp),)
    )
    repo = make_repo(tmp_path)
    git(repo, "worktree", "add", "-q", "--detach", str(temp / "copy"))
    assert denial("git push", str(temp / "copy"), _config(tmp_path / "own"))


def test_a_check_that_only_records_lets_the_command_run(tmp_path):
    assert denial("git push", str(tmp_path), _config(tmp_path, "record")) == ""


@pytest.mark.parametrize("configured", ["{", '{"repo": ""}', '{"repo": "", "checks": [{}]}'])
def test_checks_that_cannot_be_read_refuse_and_say_so(configured, tmp_path):
    assert "could not be read" in denial("ls", str(tmp_path), configured)


def test_no_checks_means_no_answer(tmp_path):
    assert denial("git push", str(tmp_path), "") == ""


@pytest.mark.parametrize("flags", [[], ["--cursor"]])
def test_the_hook_refuses_under_the_system_python_and_names_the_rule(flags, tmp_path):
    payload = {"tool_input": {"command": "git push"}, "cwd": str(tmp_path)}
    done = subprocess.run(
        ["/usr/bin/env", "python3", str(GUARD), *flags],
        input=json.dumps(payload),
        env={**os.environ, RULE_CHECKS_ENV: _config(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
    )
    answer = json.loads(done.stdout)
    said = (
        answer["agent_message"]
        if flags
        else answer["hookSpecificOutput"]["permissionDecisionReason"]
    )
    assert "Leave pushing to the queue" in said
    assert "deny" in done.stdout


@pytest.mark.parametrize(
    ("line", "says"),
    [
        ("git push && npm publish", "more than one command"),
        ('git commit -m "x', "quote"),
        ("--force", "does not start with a command"),
        ("X=1 git push", "does not start with a command"),
        ("", "Name a command"),
    ],
)
def test_a_line_that_could_never_match_is_refused_when_it_is_written(line, says):
    assert says in pattern_problem(line)
