"""The code_signals package's error contract, over metadata git emits with exit 0.

Ticket lg-code-knowledge-299, AC12. Split out of `test_code_signals.py` when
that module reached the 2500-line organization cap; the ticket's "all in
test_code_signals.py" is a placement note from the spec and the cap is a hard
gate, so the error-contract tests — which are one cohesive subject — moved
rather than being trimmed to fit.

Every repository here is built by a fixture from git PLUMBING. None of these
objects can be produced by `git commit`: it refuses the timestamp, normalises
the author email (measured: `bad\\udcff@x.com` came back re-encoded as
`bad\\xc3\\xbf@x.com`), and the non-UTF-8 path cannot be checked out on macOS at
all. A broken plumbing step inside a test body would fail in the call phase
and read as the parser raising, which is precisely the assertion under test.

Scaffolding and the shared fixtures are imported from `test_code_signals`
following this suite's existing pattern for fixtures used by name.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import pytest
from loregarden.services.code_signals import (
    GitSignalsParseError,
    GitSignalsReadError,
    SignalConfig,
    compute_git_signals,
    git_history,
    refresh_workspace_signals,
)
from loregarden.services.code_signals.git_history import parse_log_stream
from loregarden.services.git_subprocess import run_git
from tests.test_code_signals import (  # noqa: F401 - fixtures are used by name
    ALICE,
    _commit,
    _git,
    _init,
    _lines,
    _signal_rows,
    _when,
    _write,
    authored_repo_fixture,
    captured_stream_fixture,
    config_fixture,
    session_fixture,
    workspace_fixture,
)

# ==========================================================================
# AC12: the error contract is closed over commit metadata git emits with
# exit 0
#
# Both objects below are unreachable through `git commit`, so both repos are
# built with plumbing in a fixture (R11). A broken plumbing step inside a test
# body would fail in the call phase and read as the parser raising, which is
# precisely the assertion under test.
# ==========================================================================


#: 31 digits: larger than any `time_t`, and larger than `datetime`'s own range.
#: Which of OverflowError / OSError / ValueError the conversion raises is
#: platform-dependent, which is the whole reason the guard cannot name only one.
OVERFLOWING_TIMESTAMP = "9" * 31

#: A lone 0xFF byte: legal in a git path, not valid UTF-8, and not encodable by
#: SQLite's driver once `surrogateescape` has turned it into a lone surrogate.
NON_UTF8_PATH_BYTES = b"bad\xff.py"


def _git_bytes(root: Path, *args: str, stdin: bytes = b"") -> bytes:
    """One git plumbing command in *root*, stdin and stdout both raw bytes.

    `_git` is text-mode, and neither object here survives a decode: the commit
    carries a timestamp git itself will not re-emit through `%ct` unless it is
    written `--literally`, and the tree carries a path that is not UTF-8 at
    all.
    """
    result = run_git(args, cwd=root, input=stdin, check=True, capture_output=True)
    return result.stdout


@pytest.fixture(name="overflow_timestamp_repo")
def overflow_timestamp_repo_fixture(tmp_path: Path) -> Path:
    """A repo whose tip carries a committer timestamp no platform clock holds.

    `git commit` refuses the date, so the commit object is hand-written and
    hashed with `--literally`. git re-emits the 31 digits verbatim through
    `%ct` and exits 0, which is what makes this the package's problem: the read
    succeeded, so `GitSignalsReadError` never fires, and the conversion in
    `_parse_record` is the only thing standing between the stream and the
    caller.
    """
    root = _init(tmp_path / "overflow")
    _write(root, "src/base.py", _lines(3, "base"))
    _commit(root, "feat: base", author=ALICE, days_ago=30)

    tree = _git(root, "rev-parse", "HEAD^{tree}").stdout.strip()
    parent = _git(root, "rev-parse", "HEAD").stdout.strip()
    obj = (
        f"tree {tree}\n"
        f"parent {parent}\n"
        f"author {ALICE} <{ALICE}> 1700000000 +0000\n"
        f"committer {ALICE} <{ALICE}> {OVERFLOWING_TIMESTAMP} +0000\n"
        "\n"
        "fix: a timestamp beyond the end of time\n"
    ).encode()
    sha = _git_bytes(root, "hash-object", "-t", "commit", "-w", "--stdin", "--literally", stdin=obj)
    _git(root, "update-ref", "refs/heads/main", sha.decode().strip())
    return root


@pytest.fixture(name="non_utf8_path_repo")
def non_utf8_path_repo_fixture(tmp_path: Path) -> Path:
    """A repo holding a path whose bytes are not valid UTF-8.

    Written with `git mktree`, because the path cannot be checked out on macOS
    at all and so cannot be produced by `git add`. Under `-z` git emits the raw
    bytes with no quoting, so the parser meets `b"bad\\xff.py"` directly.
    """
    root = _init(tmp_path / "non_utf8")
    _write(root, "src/base.py", _lines(3, "base"))
    _commit(root, "feat: base", author=ALICE, days_ago=30)

    blob = _git_bytes(root, "hash-object", "-w", "--stdin", stdin=b"x\n").strip()
    entry = b"100644 blob " + blob + b"\t" + NON_UTF8_PATH_BYTES + b"\n"
    tree = _git_bytes(root, "mktree", stdin=entry).decode().strip()
    commit = _git(
        root,
        "commit-tree",
        tree,
        "-p",
        _git(root, "rev-parse", "HEAD").stdout.strip(),
        "-m",
        "fix: a path no decoder accepts",
        when=_when(20),
        author=ALICE,
    ).stdout.strip()
    _git(root, "update-ref", "refs/heads/main", commit)
    return root


def test_an_unconvertible_committer_timestamp_raises_parse_error_naming_it(
    overflow_timestamp_repo, config
):
    """AC12(a). The conversion raises OverflowError on this platform and OSError
    on others; `except ValueError` catches neither, so the package leaks a
    third exception class out of a documented two-class contract."""
    with pytest.raises(GitSignalsParseError) as caught:
        compute_git_signals(overflow_timestamp_repo, config)

    assert OVERFLOWING_TIMESTAMP in str(caught.value)


@pytest.mark.parametrize("error", [OverflowError, OSError, ValueError])
def test_every_way_the_clock_can_refuse_a_timestamp_is_the_same_failure(error, captured_stream):
    """The guard must be written against the family, not against the one
    exception this machine happens to raise. Patching the conversion is the
    only way to reach the other two deterministically: which one fires depends
    on the platform's `time_t`, so a repo fixture can only ever prove one."""
    clock = mock.Mock()
    clock.fromtimestamp.side_effect = error("clock refused")

    with (
        mock.patch.object(git_history, "datetime", clock),
        pytest.raises(GitSignalsParseError),
    ):
        parse_log_stream(captured_stream)


def test_a_path_that_is_not_utf8_raises_parse_error_naming_the_row(non_utf8_path_repo, config):
    """AC12(b). Not a lone-surrogate string: SQLite's driver cannot encode one,
    so storing it moves the failure into `session.commit()` inside the writer,
    where AC9's 'a failed read deletes no rows' no longer holds."""
    with pytest.raises(GitSignalsParseError) as caught:
        compute_git_signals(non_utf8_path_repo, config)

    message = str(caught.value)
    assert "bad" in message
    assert r"\xff" in message


def test_a_path_that_is_not_utf8_is_not_silently_dropped(non_utf8_path_repo, config):
    """The other wrong answer. Dropping the row would let the computation
    succeed and report the path's bugfix count as zero rather than unknown,
    which is the failure mode this whole milestone exists to prevent."""
    with pytest.raises(GitSignalsParseError):
        compute_git_signals(non_utf8_path_repo, config)


def test_a_non_utf8_path_raises_at_parse_with_no_git_process(captured_stream):
    """The same contract at the unit boundary: the row shape is rejected by
    `_parse_file_row`, not by something downstream that happens to choke on the
    surrogate later."""
    poisoned = captured_stream.replace(b"plain.py", NON_UTF8_PATH_BYTES)
    assert poisoned != captured_stream

    with pytest.raises(GitSignalsParseError):
        parse_log_stream(poisoned)


def test_a_non_utf8_path_leaves_the_workspaces_existing_rows_intact(
    session, workspace, authored_repo, non_utf8_path_repo, config
):
    """A failed read deletes no rows (AC9). That property only survives if the
    failure happens at parse: a lone surrogate reaching the writer fails at
    flush, after the delete."""
    refresh_workspace_signals(session, workspace.id, authored_repo, config)
    before = {row.file_path: row.churn_commits for row in _signal_rows(session, workspace.id)}
    assert before

    with pytest.raises(GitSignalsParseError):
        refresh_workspace_signals(session, workspace.id, non_utf8_path_repo, config)

    session.rollback()
    after = {row.file_path: row.churn_commits for row in _signal_rows(session, workspace.id)}
    assert after == before


@pytest.mark.parametrize("repo", ["overflow_timestamp_repo", "non_utf8_path_repo"])
def test_neither_hostile_object_escapes_the_two_error_contract(repo, config, request):
    """AC12(c). The contract is that a consumer catching the two named errors
    catches everything the package can throw. Asserting the specific class per
    fixture above does not check that, because a third class would simply make
    those tests fail for the wrong reason; this one states the closure."""
    root = request.getfixturevalue(repo)

    try:
        compute_git_signals(root, config)
    except (GitSignalsReadError, GitSignalsParseError):
        pass
    except Exception as error:  # noqa: BLE001 - the class of what escapes IS the assertion
        pytest.fail(f"{type(error).__name__} escapes the package's two-error contract: {error}")
    else:
        # Without this the closure would be satisfied by the package quietly
        # succeeding, which is the other wrong answer (a) and (b) rule out.
        pytest.fail(f"{repo} was accepted rather than rejected")


# ==========================================================================
# AC12, adversarial: the clauses the criterion names are two instances of one
# defect, and the closure sentence is about the family
#
# AC12's headline is that a consumer catching the two named errors catches
# EVERYTHING the package can throw over commit metadata git emits with exit 0.
# Clauses (a) and (b) name the committer timestamp and the path. They are not
# the only two fields the parser decodes, and the reason (b) must raise —
# `surrogateescape` produces a lone surrogate that SQLite's driver cannot
# encode, so the failure lands inside the writer after the delete — applies
# verbatim to the AUTHOR EMAIL, which is persisted as `top_author`.
#
# Measured on a real repository before these tests were written: a commit
# object carrying `bad\xff@x.com` is emitted through `%aE` with exit 0 and no
# quoting, `compute_git_signals` returns `top_author='bad\udcff@x.com'`, and
# `sqlite3` then refuses it with UnicodeEncodeError.
# ==========================================================================


#: A lone 0xFF inside an email address. Legal in a commit object, re-emitted
#: raw under `-z`, and not encodable once `surrogateescape` has had it.
NON_UTF8_AUTHOR_BYTES = b"bad\xff@example.com"

#: A latin-1 commit subject. Unlike the two above this one is HARMLESS: the
#: subject is read by `is_fix_subject` and never persisted, so nothing
#: downstream has to encode it. It is here to pin that the fix for (b) rejects
#: what cannot be stored and not merely what cannot be decoded.
LATIN1_SUBJECT_BYTES = b"fix: caf\xe9 in the decoder"


def _raw_commit(root: Path, *, blob_body: bytes, header: bytes, message: bytes) -> str:
    """Write a commit object by hand, under `src/base.py`, on top of HEAD.

    `git commit` normalises both fields these fixtures are about: it re-encodes
    an invalid-UTF-8 author email into valid UTF-8 (measured: `bad\\udcff@x.com`
    came back as `bad\\xc3\\xbf@x.com`), and it warns about but keeps a
    non-UTF-8 message. Only `hash-object --literally` puts the exact bytes into
    the object, so the tree is built with `mktree` and the commit by hand.

    *header* carries the author and committer lines verbatim, because they are
    the bytes under test.
    """
    blob = _git_bytes(root, "hash-object", "-w", "--stdin", stdin=blob_body).decode().strip()
    inner = _git_bytes(root, "mktree", stdin=b"100644 blob " + blob.encode() + b"\tbase.py\n")
    tree = _git_bytes(root, "mktree", stdin=b"040000 tree " + inner.strip() + b"\tsrc\n")
    parent = _git(root, "rev-parse", "HEAD").stdout.strip()
    obj = (
        b"tree "
        + tree.strip()
        + b"\nparent "
        + parent.encode()
        + b"\n"
        + header
        + b"\n\n"
        + message
        + b"\n"
    )
    sha = _git_bytes(root, "hash-object", "-t", "commit", "-w", "--stdin", "--literally", stdin=obj)
    _git(root, "update-ref", "refs/heads/main", sha.decode().strip())
    return sha.decode().strip()


def _unix(days_ago: float) -> int:
    return int((datetime.now(UTC) - timedelta(days=days_ago)).timestamp())


@pytest.fixture(name="hostile_author_repo")
def hostile_author_repo_fixture(tmp_path: Path) -> Path:
    """A repo whose newest commit has an author email that is not UTF-8.

    The commit ADDS lines to a SOURCE path, so the hostile email is not merely
    present in the stream: it wins `top_author` and is written to
    `file_git_signals.top_author` by the only writer in the package.
    """
    root = _init(tmp_path / "hostile_author")
    _write(root, "src/base.py", _lines(2, "base"))
    _commit(root, "feat: base", author=ALICE, days_ago=30)

    stamp = str(_unix(10)).encode()
    header = (
        b"author Bad <" + NON_UTF8_AUTHOR_BYTES + b"> " + stamp + b" +0000\n"
        b"committer Bad <" + NON_UTF8_AUTHOR_BYTES + b"> " + stamp + b" +0000"
    )
    _raw_commit(
        root,
        blob_body=_lines(6, "base").encode(),
        header=header,
        message=b"fix: an author no decoder accepts",
    )
    return root


@pytest.fixture(name="latin1_subject_repo")
def latin1_subject_repo_fixture(tmp_path: Path) -> Path:
    """A repo with a latin-1 commit subject and nothing else wrong with it.

    Commit messages in a legacy encoding are ordinary in real history — git
    itself only warns — so the package must keep reading this repository.
    """
    root = _init(tmp_path / "latin1_subject")
    _write(root, "src/base.py", _lines(2, "base"))
    _commit(root, "feat: base", author=ALICE, days_ago=30)

    stamp = str(_unix(5)).encode()
    header = (
        b"author Alice <" + ALICE.encode() + b"> " + stamp + b" +0000\n"
        b"committer Alice <" + ALICE.encode() + b"> " + stamp + b" +0000"
    )
    _raw_commit(
        root,
        blob_body=_lines(5, "base").encode(),
        header=header,
        message=LATIN1_SUBJECT_BYTES,
    )
    return root


def test_the_author_email_is_a_field_the_package_persists_and_must_decode(hostile_author_repo):
    """The premise, measured rather than assumed: git hands this stream out
    with exit 0 and no quoting, so `GitSignalsReadError` never fires and the
    bytes are the parser's problem exactly as the path's are."""
    result = run_git(
        git_history.log_args(SignalConfig()),
        cwd=hostile_author_repo,
        check=False,
        capture_output=True,
    )

    assert result.returncode == 0
    assert NON_UTF8_AUTHOR_BYTES in result.stdout


def test_a_non_utf8_author_email_raises_parse_error_naming_the_record(hostile_author_repo, config):
    """AC12(b) is a clause about one field; its reason is about the family.

    `surrogateescape` turns `bad\\xff@…` into `bad\\udcff@…`, the computation
    returns it as `top_author`, and SQLite's driver refuses to encode a lone
    surrogate — measured directly against `sqlite3`. That is the same three
    steps the criterion spells out for the path, so it has the same answer:
    reject at parse, where AC9's 'a failed read deletes no rows' still holds.
    Storing it fails inside the writer after the delete; dropping the record
    silently reassigns the file's owner to somebody who did not write it.
    """
    with pytest.raises(GitSignalsParseError) as caught:
        compute_git_signals(hostile_author_repo, config)

    assert r"\xff" in str(caught.value)


def test_a_non_utf8_author_email_never_reaches_a_stored_row(
    session, workspace, authored_repo, hostile_author_repo, config
):
    """The closure AC12(c) states, at the boundary where it actually matters.

    Nothing here asserts a parse error: it asserts that the refresh raises
    only what the contract names, and that the workspace's good rows are
    exactly where they were. A lone surrogate reaching `session.commit()`
    fails this on both counts, because the delete has already run.
    """
    refresh_workspace_signals(session, workspace.id, authored_repo, config)
    before = {row.file_path: row.churn_commits for row in _signal_rows(session, workspace.id)}
    assert before

    try:
        refresh_workspace_signals(session, workspace.id, hostile_author_repo, config)
    except (GitSignalsReadError, GitSignalsParseError):
        pass
    except Exception as error:  # noqa: BLE001 - the class of what escapes IS the assertion
        pytest.fail(f"{type(error).__name__} escapes the package's two-error contract: {error}")
    else:
        pytest.fail("a lone-surrogate author email was accepted rather than rejected")

    session.rollback()
    after = {row.file_path: row.churn_commits for row in _signal_rows(session, workspace.id)}
    assert after == before


def test_a_latin1_commit_subject_is_still_read_rather_than_rejected(latin1_subject_repo, config):
    """The over-correction this pair of tests exists to prevent.

    The cheapest way to satisfy AC12(b) and the test above is to decode every
    field strictly, which would make the package refuse any repository holding
    a commit message in a legacy encoding — common, harmless, and nowhere near
    a column. A subject is never persisted, so it must stay readable, and the
    fix it declares must still be attributed to the source path it touched.
    """
    signals = compute_git_signals(latin1_subject_repo, config)

    assert signals.commits_read == 2
    assert signals.files["src/base.py"].bugfix_commits == 1
    assert "caf" in signals.records[0].subject


# ==========================================================================
# AC4 / AC9, adversarial: a knob whose value git silently cannot honour
#
# `window_days` goes straight into `--since=<n> days ago`. Measured on a
# fixture repository: 20000 reads every commit, 25000 reads NONE, because the
# date lands before the Unix epoch and git's parser gives up. A WIDER window
# therefore returns FEWER commits, and the package reports that as
# `EmptyBasis.NO_COMMITS_IN_WINDOW` — a confident wrong answer with no error
# anywhere, which is exactly the collapse AC9 forbids. Non-positive values are
# the same shape: `--since=0 days ago` and `--since=-1 days ago` read a window
# that has not happened yet.
# ==========================================================================


@pytest.mark.parametrize("window_days", [0, -1, -180, 25_000, 100_000])
def test_a_window_the_config_cannot_honour_is_refused_rather_than_read_as_empty(window_days):
    """A knob that accepts a value it will silently mis-answer is not a knob.

    The refusal belongs at construction, where the caller can see it, rather
    than at `empty_basis`, where it is indistinguishable from a quiet repo.
    """
    with pytest.raises(ValueError):
        SignalConfig(window_days=window_days)


@pytest.mark.parametrize("window_days", [11, 180, 3_650])
def test_a_legitimate_window_is_still_accepted_end_to_end(authored_repo, window_days):
    """The other half of the bound: a ten-year window is an ordinary request
    for 'effectively all of this history', and must not be collateral.

    The narrowest value here is 11 days rather than 1 only because
    `authored_repo`'s newest commit is 10 days old; the floor itself is pinned
    by the test below, which needs no repository.
    """
    signals = compute_git_signals(authored_repo, SignalConfig(window_days=window_days))

    assert signals.empty_basis is None
    assert signals.commits_read > 0


@pytest.mark.parametrize("window_days", [1, 7, 20_000])
def test_the_bound_does_not_reach_into_windows_git_can_express(window_days):
    """A one-day window is a legitimate 'what moved today', and 20000 days was
    measured reading every commit of a fixture repository. Whatever shape the
    refusal above takes, it must not swallow either end."""
    assert SignalConfig(window_days=window_days).window_days == window_days
