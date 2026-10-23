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

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest
from fastapi.testclient import TestClient
from loregarden.main import app
from loregarden.models.domain import BlockKind, Workspace
from loregarden.services.block_classification import classify_block_message
from loregarden.services.gate_runner import _run_command
from sqlmodel import Session

_SCRIPTS = Path(__file__).resolve().parents[2] / ".lefthook" / "scripts"
PY_ORGANIZATION_GATE = [sys.executable, str(_SCRIPTS / "py_organization_check.py")]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=_scrubbed())


def _scrubbed() -> dict:
    import os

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


# ---------------------------------------------------------------------------
# lg-external-harness-1452 — the checkout self-repair force-removes a linked
# worktree holding the branch.
# ---------------------------------------------------------------------------


class _LockedCheckout(NamedTuple):
    """The reproduction's world: a dispatch root, a tree holding the branch, and
    the two files `worktree remove --force` takes without a word."""

    execution_root: Path
    holder: Path
    ticket: object
    files: dict[Path, str]


@pytest.fixture
def a_linked_worktree_holding_the_branch(tmp_path: Path) -> _LockedCheckout:
    """`git init`, a branch, a linked worktree on it, an untracked file and an
    uncommitted edit — and no `worktrees` row for any of it.

    Built in a fixture, not in the test body: `xfail` absorbs failures in the
    call phase, so a repro whose setup broke would report XFAIL and prove
    nothing. A fixture error is an ERROR, which `xfail` does not swallow.
    """
    from loregarden.models.domain import Ticket, WorkItemType

    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _git(main, "config", "user.email", "t@example.com")
    _git(main, "config", "user.name", "Test")
    (main / "f").write_text("tracked\n")
    _git(main, "add", "-A")
    _git(main, "commit", "-q", "-m", "init")

    branch = "loregarden/lg-1452"
    holder = tmp_path / "agent"
    _git(main, "worktree", "add", "-q", "-b", branch, str(holder))
    untracked = holder / "draft.txt"
    untracked.write_text("an agent was mid-stage here\n")
    tracked = holder / "f"
    tracked.write_text("tracked\nedited, never committed\n")

    # The dispatch runs from the ticket's own worktree, left on another branch,
    # which is where it meets the lock (779).
    execution_root = tmp_path / "ticket-worktree"
    _git(main, "worktree", "add", "-q", "-b", "other", str(execution_root))

    return _LockedCheckout(
        execution_root=execution_root,
        holder=holder,
        ticket=Ticket(
            external_id="lg-1452",
            branch=branch,
            work_item_type=WorkItemType.TASK,
            title="Holder",
            workspace_id="w",
        ),
        files={untracked: untracked.read_text(), tracked: tracked.read_text()},
    )


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason=(
        "lg-external-harness-1452 - open: `git_branch._try_free_worktree_lock` runs "
        "`git worktree remove --force <locked_at>` on any path git calls a linked "
        "worktree, gated on nothing but that shape - no receipt, no claim, no dirtiness "
        "probe and no `worktrees` row. The checkout, its untracked files and its "
        "uncommitted edits are destroyed, and the row (where there is one) is left "
        "ACTIVE. The fix routes the decision through `checkout_release.release_checkout`, "
        "the one receipt gate, which REFUSES a path the `worktrees` table does not know."
    ),
)
def test_a_checkout_the_gate_has_no_receipt_for_survives_the_self_repair(
    a_linked_worktree_holding_the_branch: _LockedCheckout, isolated_db
) -> None:
    """The correct behaviour: nothing is removed, and the work is still there.

    Verified by hand on 2026-10-21 against the live code: `git -C main worktree
    remove --force ../agent` exits 0 and the directory, the untracked file and
    the tracked edit are all gone.

    `session` is passed only when the signature has grown it, so this test
    fails on its own assertion in both worlds rather than on a TypeError from
    its own scaffolding. Before the fix the self-repair succeeds and the files
    are gone; after it, `ensure_ticket_branch` refuses and raises, which is
    not what this test is measuring - the surviving bytes are.
    """
    import contextlib
    import inspect

    from loregarden.services.git_branch import ensure_ticket_branch

    world = a_linked_worktree_holding_the_branch
    with Session(isolated_db) as session:
        extra = (
            {"session": session}
            if "session" in inspect.signature(ensure_ticket_branch).parameters
            else {}
        )
        # The refusal raises; the removal does not. Neither is the subject.
        with contextlib.suppress(ValueError):
            ensure_ticket_branch(world.execution_root, world.ticket, **extra)

    missing = [str(path) for path in world.files if not path.exists()]
    assert world.holder.is_dir(), (
        f"the self-repair removed {world.holder}, a checkout no receipt spoke for"
    )
    assert missing == [], f"the self-repair destroyed work nothing can regenerate: {missing}"
    for path, content in world.files.items():
        assert path.read_text() == content, f"{path} did not survive byte-identical"
