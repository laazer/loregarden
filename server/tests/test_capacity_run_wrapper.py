"""`.lefthook/scripts/capacity-run.sh`: what a push does when the ledger cannot be used.

Run against a stand-in CLI (`LOREGARDEN_CAPACITY_CLI`) that fails a set number
of times before behaving like `capacity run`. The policy under test:

- a ledger failure is retried with backoff, and the command runs once it clears;
- the command failing is NOT a ledger failure — it is never retried;
- with no terminal, retries stop at the hard cap and the push fails; the cap
  counts from the first failure, never time spent queued before it;
- a line that stopped moving (exit 75) is not a ledger failure: it is not
  retried, and the message says the push was still queued, not that the ledger
  broke — with a terminal or without one;
- at a terminal, the person chooses: proceed unreserved, retry, or stop;
- a tty on stdin alone is not a person: an agent's push, whose output is a pipe,
  must fail rather than block on a prompt nobody can read.
"""

from __future__ import annotations

import os
import pty
import subprocess
from pathlib import Path

import pytest
from loregarden.services.git.git_subprocess import run_git
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.worktree_helpers import commit_on, git, make_repo

WRAPPER = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "capacity-run.sh"

#: Fails while its counter is below FAKE_FAILURES; then touches the started file
#: and runs the command after `--`, as `loregarden capacity run` does.
#: FAKE_STALLS makes its first calls exit 75 (the line stopped moving) instead;
#: FAKE_QUEUED_SECONDS makes each failing call wait that long first, as a call
#: that queued and then lost the ledger does. Its arguments go to `args`.
FAKE_CLI = """#!/usr/bin/env bash
count_file="$FAKE_STATE/calls"
calls=$(( $(cat "$count_file" 2>/dev/null || echo 0) + 1 ))
echo "$calls" > "$count_file"
echo "$*" >> "$FAKE_STATE/args"
if [ -n "${FAKE_USAGE:-}" ]; then
  echo "no workspace with slug 'nope'" >&2
  exit 2
fi
if [ "$calls" -le "${FAKE_STALLS:-0}" ]; then
  echo "capacity: still queued for host capacity — 3 ahead, about 1800s" >&2
  exit 75
fi
if [ "$calls" -le "${FAKE_FAILURES:-0}" ]; then
  sleep "${FAKE_QUEUED_SECONDS:-0}"
  echo "OperationalError: database is locked" >&2
  exit 1
fi
started=""
while [ $# -gt 0 ] && [ "$1" != "--" ]; do
  [ "$1" = "--started-file" ] && started="$2"
  [ "$1" = "--label" ] && printf '%s' "$2" > "$FAKE_STATE/label"
  shift
done
shift
touch "$started"
"$@"
"""


@pytest.fixture(name="fake_cli")
def fake_cli_fixture(tmp_path) -> Path:
    cli = tmp_path / "fake-cli.sh"
    cli.write_text(FAKE_CLI)
    cli.chmod(0o755)
    return cli


def _env(tmp_path: Path, fake_cli: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("LOREGARDEN_")}
    env.update(
        {
            "LOREGARDEN_CAPACITY_CLI": str(fake_cli),
            "FAKE_STATE": str(tmp_path),
            "TMPDIR": str(tmp_path),
        }
    )
    env.update(extra)
    return env


def _calls(tmp_path: Path) -> int:
    counter = tmp_path / "calls"
    return int(counter.read_text()) if counter.exists() else 0


def _wrap(*command: str) -> list[str]:
    return ["bash", str(WRAPPER), "pre-push test", "--footprint", "heavy", "--", *command]


def test_a_ledger_failure_is_retried_and_the_command_runs_once_it_clears(
    tmp_path, fake_cli
) -> None:
    result = subprocess.run(
        _wrap("sh", "-c", "exit 3"),
        env=_env(tmp_path, fake_cli, FAKE_FAILURES="2"),
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        # A hang backstop, not the property: ~5s alone at load 55, over 60s inside a
        # pre-push suite on the same box (lg-build-verification-1066).
        timeout=300,
    )

    assert result.returncode == 3
    assert _calls(tmp_path) == 3


def test_a_failing_command_is_not_mistaken_for_a_ledger_failure(tmp_path, fake_cli) -> None:
    result = subprocess.run(
        _wrap("sh", "-c", "exit 1"),
        env=_env(tmp_path, fake_cli),
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 1
    assert _calls(tmp_path) == 1


def test_without_a_terminal_retries_stop_at_the_hard_cap(tmp_path, fake_cli) -> None:
    ran = tmp_path / "ran"
    result = subprocess.run(
        _wrap("touch", str(ran)),
        env=_env(
            tmp_path,
            fake_cli,
            FAKE_FAILURES="99",
            LOREGARDEN_CAPACITY_HARD_CAP_SECONDS="2",
        ),
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 1
    assert not ran.exists()
    assert _calls(tmp_path) >= 2
    assert "gave up after" in result.stderr


def test_off_runs_the_command_without_the_ledger(tmp_path, fake_cli) -> None:
    result = subprocess.run(
        _wrap("sh", "-c", "exit 0"),
        env=_env(tmp_path, fake_cli, LOREGARDEN_CAPACITY="off"),
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0
    assert _calls(tmp_path) == 0
    assert "WITHOUT reserving" in result.stderr


def _without_terminal(tmp_path: Path, fake_cli: Path, *command: str, **extra: str):
    return subprocess.run(
        _wrap(*command),
        env=_env(tmp_path, fake_cli, **extra),
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_a_stalled_line_fails_without_a_terminal_saying_it_was_still_queued(
    tmp_path, fake_cli
) -> None:
    ran = tmp_path / "ran"

    result = _without_terminal(tmp_path, fake_cli, "touch", str(ran), FAKE_STALLS="1")

    assert result.returncode == 75
    assert not ran.exists()
    assert _calls(tmp_path) == 1  # not retried: retrying rejoins at the back
    assert "still queued" in result.stderr
    assert "could not reserve" not in result.stderr
    assert "ledger error" not in result.stderr


def test_the_stall_timeout_is_passed_to_the_cli(tmp_path, fake_cli) -> None:
    result = _without_terminal(tmp_path, fake_cli, "true", LOREGARDEN_CAPACITY_STALL_SECONDS="1234")

    assert result.returncode == 0
    assert "--stall-timeout 1234 " in (tmp_path / "args").read_text()


def test_time_spent_queued_does_not_count_against_the_hard_cap(tmp_path, fake_cli) -> None:
    """Queued 3s, then the ledger failed once: a 2s cap on failures still retries."""
    ran = tmp_path / "ran"

    result = _without_terminal(
        tmp_path,
        fake_cli,
        "touch",
        str(ran),
        FAKE_FAILURES="1",
        FAKE_QUEUED_SECONDS="3",
        LOREGARDEN_CAPACITY_HARD_CAP_SECONDS="2",
    )

    assert result.returncode == 0
    assert ran.exists()
    assert _calls(tmp_path) == 2


def _at_terminal(tmp_path: Path, fake_cli: Path, answer: str, *command: str, **extra: str) -> int:
    """Run the wrapper with a pty on stdin, answering its prompt with `answer`."""
    controller, terminal = pty.openpty()
    process = subprocess.Popen(
        _wrap(*command),
        env=_env(
            tmp_path,
            fake_cli,
            **({"FAKE_FAILURES": "1", "LOREGARDEN_CAPACITY_RETRIES": "1"} | extra),
        ),
        cwd=tmp_path,
        stdin=terminal,
        stdout=subprocess.DEVNULL,
        # The prompt goes to stderr: a person who can answer it can also read it.
        stderr=terminal,
    )
    os.close(terminal)
    try:
        os.write(controller, f"{answer}\n".encode())
        return process.wait(timeout=60)
    finally:
        os.close(controller)


@pytest.mark.parametrize(
    ("answer", "expected_code", "expected_calls", "ran"),
    [
        ("p", 0, 1, True),  # proceed without reserving: the CLI is not asked again
        ("r", 0, 2, True),  # retry: the second attempt succeeds and runs it
        ("x", 1, 1, False),  # anything else stops the push
    ],
)
def test_at_a_terminal_the_person_chooses(
    tmp_path, fake_cli, answer, expected_code, expected_calls, ran
) -> None:
    marker = tmp_path / "ran"

    code = _at_terminal(tmp_path, fake_cli, answer, "touch", str(marker))

    assert code == expected_code
    assert _calls(tmp_path) == expected_calls
    assert marker.exists() is ran


@pytest.mark.parametrize(
    ("answer", "expected_code", "expected_calls", "ran"),
    [
        ("p", 0, 1, True),  # proceed without reserving
        ("r", 0, 2, True),  # queue again: the second attempt is granted and runs it
        ("x", 75, 1, False),  # anything else stops, still saying it was queued
    ],
)
def test_at_a_terminal_a_stalled_line_lets_the_person_choose(
    tmp_path, fake_cli, answer, expected_code, expected_calls, ran
) -> None:
    marker = tmp_path / "ran"

    code = _at_terminal(
        tmp_path, fake_cli, answer, "touch", str(marker), FAKE_FAILURES="0", FAKE_STALLS="1"
    )

    assert code == expected_code
    assert _calls(tmp_path) == expected_calls
    assert marker.exists() is ran


def test_a_tty_on_stdin_alone_is_not_a_person_and_never_blocks(tmp_path, fake_cli) -> None:
    """An agent's push: git hands the hook /dev/tty, but its output is a pipe.

    Checking stdin alone made the wrapper print a prompt into that pipe and wait
    on `read` forever; the push hung until it was killed.
    """
    controller, terminal = pty.openpty()
    marker = tmp_path / "ran"
    try:
        process = subprocess.Popen(
            _wrap("touch", str(marker)),
            env=_env(tmp_path, fake_cli, FAKE_STALLS="1"),
            cwd=tmp_path,
            stdin=terminal,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        os.close(terminal)
        _, stderr = process.communicate(timeout=60)
    finally:
        os.close(controller)

    assert process.returncode == 75
    assert not marker.exists()
    assert "still queued" in stderr
    assert "[p] proceed without reserving" not in stderr


def _drain(fd: int) -> str:
    """Read a pty controller dry. Non-blocking, because the terminal side is still
    open: macOS discards a pty's queued output the moment its last terminal fd
    closes, so the child's stderr has to be read before that close, not after."""
    os.set_blocking(fd, False)
    chunks: list[bytes] = []
    while True:
        try:
            data = os.read(fd, 4096)
        except (BlockingIOError, OSError):
            break
        if not data:
            break
        chunks.append(data)
    return b"".join(chunks).decode(errors="replace")


def test_a_tty_on_stderr_alone_is_not_a_person_either(tmp_path, fake_cli) -> None:
    """The other half of `[ -t 0 ] && [ -t 2 ]`: a readable prompt nobody can answer.

    Mutation check (test-design): cut the predicate down to `[ -t 2 ]` alone and
    every other test in this file still passes, because none of them pairs a
    piped stdin with a terminal stderr. A cron job, or `git push < /dev/null`
    from a terminal, is exactly that pair — the prompt is legible and the answer
    can never arrive, so `read` takes EOF for "stop" and the wrapper reports a
    choice the person never made. Exit 75 is the same either way; the tell is
    whether it asked at all.
    """
    controller, terminal = pty.openpty()
    marker = tmp_path / "ran"
    try:
        process = subprocess.Popen(
            _wrap("touch", str(marker)),
            env=_env(tmp_path, fake_cli, FAKE_STALLS="1"),
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=terminal,
        )
        process.wait(timeout=60)
        stderr = _drain(controller)
    finally:
        os.close(terminal)
        os.close(controller)

    assert process.returncode == 75
    assert not marker.exists()
    assert "still queued" in stderr
    assert "[p] proceed without reserving" not in stderr
    assert "Push again to rejoin the line" in stderr


@pytest.mark.parametrize(
    ("worktree", "branch", "place"),
    [
        # A worktree named after its branch: the branch alone, said once.
        ("lg-x-e33a13", "claude/lg-x-e33a13", "claude/lg-x-e33a13"),
        # A worktree that says something the branch does not keeps both.
        (
            "hungry-solomon-46dbeb",
            "claude/adapter-21cc50",
            "hungry-solomon-46dbeb@claude/adapter-21cc50",
        ),
    ],
)
def test_the_label_names_the_branch_once(tmp_path, fake_cli, worktree, branch, place) -> None:
    repo = tmp_path / worktree
    repo.mkdir()
    run_git(["init", "-q", "-b", branch], cwd=repo, check=True)

    result = subprocess.run(
        _wrap("true"),
        env=_env(tmp_path, fake_cli),
        cwd=repo,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "label").read_text() == f"pre-push test · {place}"


def test_a_command_under_a_held_parent_reserves_as_a_child_or_not_at_all(
    tmp_path, fake_cli
) -> None:
    """lg-machine-resource-1923 R8c. A command run inside a held lease nests.

    `loregarden capacity run` defaults `--parent-lease` to
    `$LOREGARDEN_CAPACITY_LEASE_ID`, which is how a gate command — whose
    environment `capacity_environment.child_environment` has stamped with the
    gate child's lease id — reserves as a grandchild rather than queueing behind
    its own top-level claim. That only works if this wrapper passes the variable
    through, and it strips or rewrites several `LOREGARDEN_*` names on the way.

    This pins the hang seen on lg-external-harness-1026: with the parent held by
    the same thread, a top-level claim from inside it waits for room that only
    its own completion frees. A child never waits, so the nesting is not an
    optimisation — it is what stops the deadlock.
    """
    env = _env(tmp_path, fake_cli, LOREGARDEN_CAPACITY_LEASE_ID="lease-parent-1")
    reader = tmp_path / "seen-lease"

    result = subprocess.run(
        _wrap("sh", "-c", f'printf "%s" "$LOREGARDEN_CAPACITY_LEASE_ID" > {reader}'),
        env=env,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert reader.read_text() == "lease-parent-1", (
        "the wrapper dropped the held lease; the CLI inside it would then take a "
        "top-level claim and wait behind the very lease that is holding it"
    )


def test_a_sweep_is_keyed_by_the_repository_every_worktree_shares(tmp_path, fake_cli) -> None:
    """`--class sweep` passes the git common directory, so two worktrees share one slot."""
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(["init", "-q", "-b", "main"], cwd=repo, check=True)
    # CI runners have no global identity; a commit without one exits 128.
    run_git(["config", "user.email", "test@example.com"], cwd=repo, check=True)
    run_git(["config", "user.name", "Test"], cwd=repo, check=True)
    run_git(["commit", "-q", "--allow-empty", "-m", "root"], cwd=repo, check=True)
    worktree = tmp_path / "wt"
    run_git(["worktree", "add", "-q", "-b", "claude/sweep", str(worktree)], cwd=repo, check=True)
    seen = []
    for place in (repo, worktree):
        (tmp_path / "args").unlink(missing_ok=True)
        result = subprocess.run(
            ["bash", str(WRAPPER), "mutation sweep", "--class", "sweep", "--", "true"],
            env=_env(tmp_path, fake_cli),
            cwd=place,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        seen.append((tmp_path / "args").read_text())

    common = str((repo / ".git").resolve())
    assert all(f"--class sweep --repo {common} " in args for args in seen), seen


def test_ordinary_work_names_no_repository(tmp_path, fake_cli) -> None:
    result = _without_terminal(tmp_path, fake_cli, "true")

    assert result.returncode == 0, result.stderr
    assert "--repo" not in (tmp_path / "args").read_text()


# ---- --priority ------------------------------------------------------------


def _wrap_priority(tmp_path: Path, fake_cli: Path, *priority: str, **extra: str):
    return subprocess.run(
        ["bash", str(WRAPPER), "fix push", "--footprint", "heavy", *priority, "--", "true"],
        env=_env(tmp_path, fake_cli, **extra),
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_a_priority_reason_is_passed_to_the_cli(tmp_path, fake_cli) -> None:
    result = _wrap_priority(tmp_path, fake_cli, "--priority", "unblocks the queue")

    assert result.returncode == 0, result.stderr
    assert "--priority unblocks the queue " in (tmp_path / "args").read_text()


@pytest.mark.parametrize(
    "priority",
    [pytest.param(("--priority", "  "), id="blank"), pytest.param(("--priority",), id="missing")],
)
def test_a_priority_with_no_reason_stops_before_the_ledger(tmp_path, fake_cli, priority) -> None:
    """Refused here: a CLI refusal would be retried for an hour as a broken ledger."""
    result = _wrap_priority(tmp_path, fake_cli, *priority)

    assert result.returncode == 2
    assert "--priority needs a reason" in result.stderr
    assert _calls(tmp_path) == 0


def test_arguments_the_cli_refuses_are_not_retried_as_a_broken_ledger(tmp_path, fake_cli) -> None:
    """An unknown workspace cannot be fixed by waiting; an hour of retries would hide it."""
    result = subprocess.run(
        _wrap("true"),
        env=_env(tmp_path, fake_cli, FAKE_USAGE="1"),
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 2
    assert _calls(tmp_path) == 1
    assert "refused its arguments" in result.stderr


def _old_primary(tmp_path: Path, fake_cli: Path, cli_source: str) -> Path:
    """A primary checkout whose capacity CLI has only `cli_source`; its wrapper's path."""
    tree = tmp_path / "old-checkout"
    scripts = tree / ".lefthook" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("capacity-run.sh", "hook-noninteractive.sh"):
        (scripts / name).write_text((WRAPPER.parent / name).read_text())
    lib = tree / "scripts" / "lib"
    lib.mkdir(parents=True)
    (lib / "primary-checkout.sh").write_text(
        (OWN_CHECKOUT_ROOT / "scripts" / "lib" / "primary-checkout.sh").read_text()
    )
    (tree / "scripts" / "loregarden-cli.sh").write_text(fake_cli.read_text())
    (tree / "scripts" / "loregarden-cli.sh").chmod(0o755)
    cli_module = tree / "server" / "loregarden" / "cli" / "capacity.py"
    cli_module.parent.mkdir(parents=True)
    cli_module.write_text(cli_source)
    return scripts / "capacity-run.sh"


def test_an_old_primary_reserves_heavy_for_a_push_command_and_runs_without_a_timeout(
    tmp_path, fake_cli
) -> None:
    """A workspace hook installed from a newer checkout, run against an older primary:
    the push still queues (at the fallback size) instead of failing on a flag."""
    wrapper = _old_primary(
        tmp_path, fake_cli, 'run.add_argument("--stall-timeout")\nrun.add_argument("--priority")\n'
    )
    env = _env(tmp_path, fake_cli)
    del env["LOREGARDEN_CAPACITY_CLI"]

    result = subprocess.run(
        [
            "bash",
            str(wrapper),
            "pre-push py-tests",
            "--workspace",
            "blobert",
            "--push-command",
            "py-tests",
            "--run-timeout",
            "600",
            "--",
            "true",
        ],
        env=env,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert "predates --push-command" in result.stderr
    assert "predates --run-timeout" in result.stderr
    args = (tmp_path / "args").read_text()
    assert "--push-command" not in args and "--run-timeout" not in args
    assert "--workspace blobert" in args and "--footprint heavy" in args


def test_an_old_primary_queues_normally_and_says_the_priority_was_dropped(
    tmp_path, fake_cli
) -> None:
    """A primary checkout whose CLI predates --priority would refuse the flag, and
    the refusal would be retried as a broken ledger. The wrapper drops it instead."""
    tree = tmp_path / "old-checkout"
    scripts = tree / ".lefthook" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("capacity-run.sh", "hook-noninteractive.sh"):
        (scripts / name).write_text((WRAPPER.parent / name).read_text())
    lib = tree / "scripts" / "lib"
    lib.mkdir(parents=True)
    (lib / "primary-checkout.sh").write_text(
        (OWN_CHECKOUT_ROOT / "scripts" / "lib" / "primary-checkout.sh").read_text()
    )
    (tree / "scripts" / "loregarden-cli.sh").write_text(fake_cli.read_text())
    (tree / "scripts" / "loregarden-cli.sh").chmod(0o755)
    cli_module = tree / "server" / "loregarden" / "cli" / "capacity.py"
    cli_module.parent.mkdir(parents=True)
    cli_module.write_text('run.add_argument("--stall-timeout")\n')
    env = _env(tmp_path, fake_cli)
    del env["LOREGARDEN_CAPACITY_CLI"]

    result = subprocess.run(
        [
            "bash",
            str(scripts / "capacity-run.sh"),
            "fix",
            "--footprint",
            "heavy",
            "--priority",
            "urgent",
            "--",
            "true",
        ],
        env=env,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert "predates --priority" in result.stderr
    args = (tmp_path / "args").read_text()
    assert "--priority" not in args and "--footprint heavy" in args


@pytest.fixture(name="workspace")
def workspace_fixture(tmp_path) -> Path:
    """Another workspace's clone, with origin/main fetched and no loregarden scripts."""
    repo = make_repo(tmp_path)
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "-u", "origin", "main")
    return repo


def _push_command(workspace: Path, tmp_path: Path, fake_cli: Path, staged: str):
    ran = tmp_path / "ran"
    env = {k: v for k, v in _env(tmp_path, fake_cli).items() if not k.startswith("GIT_")}
    env |= {"LOREGARDEN_PUSH_STAGED": staged, "LOREGARDEN_PUSH_STAGED_BASE": "main"}
    result = subprocess.run(
        [
            "bash",
            str(WRAPPER),
            "pre-push py-tests",
            "--workspace",
            "blobert",
            "--push-command",
            "py-tests",
            "--",
            "touch",
            str(ran),
        ],
        env=env,
        cwd=workspace,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result, ran.exists()


def test_a_staging_push_skips_another_workspaces_push_command(
    workspace, tmp_path, fake_cli
) -> None:
    """blobert#117: the queue's push ran blobert's suites on its dirty checkout and failed."""
    git(workspace, "branch", "pr", "main")
    staged = commit_on(workspace, "pr", "work.txt", "work\n")

    result, ran = _push_command(workspace, tmp_path, fake_cli, staged)

    assert result.returncode == 0, result.stderr
    assert not ran
    assert _calls(tmp_path) == 0, "a skipped command must not queue for capacity"
    assert "py-tests skipped: merge-queue staging push" in result.stdout


def test_an_ordinary_commit_naming_itself_staged_still_runs_the_command(
    workspace, tmp_path, fake_cli
) -> None:
    tip = git(workspace, "rev-parse", "origin/main").stdout.strip()

    result, ran = _push_command(workspace, tmp_path, fake_cli, tip)

    assert result.returncode == 0, result.stderr
    assert ran
    assert _calls(tmp_path) == 1
