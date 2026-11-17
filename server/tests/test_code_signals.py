"""Behavioral git signals: churn, co-change, authored-line ownership, bug-fix history.

Ticket lg-code-knowledge-299, spec requirements R1-R12. The package under test
is `loregarden.services.code_signals`; it does not exist until the implement
stage, so every test here is red until then. That is the point of the stage.

**Every repository used by a test is built by a fixture, never in a test body.**
A broken setup inside a test body fails in the call phase and is
indistinguishable from a healthy failure; a fixture that breaks is an ERROR,
which nothing absorbs. This repo has already shipped a module that proved
nothing while looking green for exactly that reason (CLAUDE.md, "A finding is a
claim until it is runnable"). The fixture shape follows
`tests/test_git_boundary.py`.

Fixture repos commit at explicit `GIT_COMMITTER_DATE` / `GIT_AUTHOR_DATE`
offsets from now, so the window tests sit far from the 180-day boundary and
cannot flake on it. `run_git` is used rather than bare `subprocess` so an
ambient `GIT_DIR` from a hook context cannot rebind a fixture repo to the
checkout it fired for.
"""

from __future__ import annotations

import ast
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from loregarden.config import settings
from loregarden.db.migrations import MIGRATIONS
from loregarden.db.versions import code_signals as code_signals_migration
from loregarden.models.domain import (
    EmptyBasis,
    FileCoChangePair,
    FileGitSignal,
    PathKind,
    SignalKind,
    Workspace,
)
from loregarden.services.code_signals import (
    GitSignalsParseError,
    GitSignalsReadError,
    SignalConfig,
    compute_git_signals,
    git_history,
    refresh_workspace_signals,
    signals_for_path,
    top_files_by,
)
from loregarden.services.code_signals import classify as classify_module
from loregarden.services.code_signals import compute as compute_module
from loregarden.services.code_signals import config as config_module
from loregarden.services.code_signals.classify import classify_path, is_fix_subject
from loregarden.services.code_signals.git_history import parse_log_stream
from loregarden.services.git_subprocess import run_git
from sqlalchemy import text
from sqlmodel import Session, SQLModel, create_engine, select

PACKAGE_ROOT = Path(git_history.__file__).parent

ALICE = "alice@example.com"
BOB = "bob@example.com"
ZOE = "zoe@example.com"


# --------------------------------------------------------------------------
# Repository scaffolding. Used only by fixtures.
# --------------------------------------------------------------------------


def _git(root: Path, *args: str, when: str | None = None, author: str | None = None):
    """One git command in *root*, with git's repo-binding env vars scrubbed."""
    env = dict(os.environ)
    if when is not None:
        env["GIT_COMMITTER_DATE"] = when
        env["GIT_AUTHOR_DATE"] = when
    if author is not None:
        env["GIT_AUTHOR_EMAIL"] = author
        env["GIT_COMMITTER_EMAIL"] = author
    return run_git(args, cwd=root, env=env, check=True, capture_output=True, text=True)


def _when(days_ago: float) -> str:
    """A git date string that many days before now, in UTC."""
    moment = datetime.now(UTC) - timedelta(days=days_ago)
    return f"@{int(moment.timestamp())} +0000"


def _init(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "Fixture")
    _git(root, "config", "user.email", "fixture@example.com")
    _git(root, "config", "commit.gpgsign", "false")
    return root


def _lines(count: int, tag: str, start: int = 0) -> str:
    return "".join(f"{tag}-{start + i}\n" for i in range(count))


def _write(root: Path, rel: str, text_body: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text_body, encoding="utf-8")


def _append(root: Path, rel: str, count: int, tag: str) -> None:
    target = root / rel
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    target.write_text(existing + _lines(count, tag, start=existing.count("\n")), encoding="utf-8")


def _commit(root: Path, message: str, *, author: str, days_ago: float) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message, when=_when(days_ago), author=author)


# --------------------------------------------------------------------------
# Fixtures: one repository shape per behaviour under test.
# --------------------------------------------------------------------------


@pytest.fixture(name="config")
def config_fixture() -> SignalConfig:
    return SignalConfig()


@pytest.fixture(name="authored_repo")
def authored_repo_fixture(tmp_path: Path) -> Path:
    """Eight in-window commits with a hand-computed signal table.

    The expected values are asserted in `EXPECTED_SIGNALS` below; keep the two
    in step. `src/tie.py` is the deliberate two-author tie AC1 names: bob adds
    three lines first, alice adds three later, so insertion order and
    last-writer order both point at bob and only the tie rule points at alice.
    """
    root = _init(tmp_path / "authored")

    _write(root, "src/core.py", _lines(5, "core"))
    _write(root, "README.md", _lines(2, "readme"))
    _commit(root, "feat: add core", author=ALICE, days_ago=60)

    _append(root, "src/core.py", 2, "core")
    _commit(root, "fix(core): off by one", author=BOB, days_ago=50)

    _write(root, "src/helper.py", _lines(4, "help"))
    _append(root, "src/core.py", 1, "core")
    _commit(root, "feat: helper", author=ZOE, days_ago=40)

    _append(root, "src/helper.py", 3, "help")
    _append(root, "src/core.py", 1, "core")
    _commit(root, "fix: handle empty", author=ALICE, days_ago=30)

    _append(root, "src/helper.py", 1, "help")
    _append(root, "src/core.py", 1, "core")
    _commit(root, "fix(helper): guard", author=BOB, days_ago=20)

    _append(root, "README.md", 1, "readme")
    _commit(root, "docs: readme", author=ALICE, days_ago=15)

    _write(root, "src/tie.py", _lines(3, "tie"))
    _commit(root, "feat: tie part one", author=BOB, days_ago=12)

    _append(root, "src/tie.py", 3, "tie")
    _commit(root, "feat: tie part two", author=ALICE, days_ago=10)

    return root


#: path -> (churn_commits, churn_added, churn_deleted, top_author, share,
#:          distinct_authors, bugfix_commits)
EXPECTED_SIGNALS = {
    "src/core.py": (5, 10, 0, ALICE, 0.6, 3, 3),
    "src/helper.py": (3, 8, 0, ZOE, 0.5, 3, 2),
    "README.md": (2, 3, 0, ALICE, 1.0, 1, 0),
    "src/tie.py": (2, 6, 0, ALICE, 0.5, 2, 0),
}


@pytest.fixture(name="commitless_repo")
def commitless_repo_fixture(tmp_path: Path) -> Path:
    return _init(tmp_path / "commitless")


@pytest.fixture(name="uncommitted_repo")
def uncommitted_repo_fixture(tmp_path: Path) -> Path:
    """History, plus one file added to the working copy and never committed."""
    root = _init(tmp_path / "uncommitted")
    _write(root, "src/committed.py", _lines(3, "c"))
    _commit(root, "feat: committed", author=ALICE, days_ago=5)
    _write(root, "src/never_committed.py", _lines(3, "n"))
    return root


@pytest.fixture(name="outside_window_repo")
def outside_window_repo_fixture(tmp_path: Path) -> Path:
    """One commit, dated well outside the default 180-day window."""
    root = _init(tmp_path / "outside")
    _write(root, "src/ancient.py", _lines(3, "a"))
    _commit(root, "feat: ancient", author=ALICE, days_ago=400)
    return root


@pytest.fixture(name="window_repo")
def window_repo_fixture(tmp_path: Path) -> Path:
    """One commit outside the default window and one inside it."""
    root = _init(tmp_path / "window")
    _write(root, "src/ancient.py", _lines(3, "a"))
    _commit(root, "feat: ancient", author=ALICE, days_ago=400)
    _write(root, "src/recent.py", _lines(2, "r"))
    _commit(root, "feat: recent", author=ALICE, days_ago=5)
    return root


@pytest.fixture(name="deletion_repo")
def deletion_repo_fixture(tmp_path: Path) -> Path:
    """A path whose only in-window history is a deletion: zero added lines."""
    root = _init(tmp_path / "deletion")
    _write(root, "src/doomed.py", _lines(4, "d"))
    _commit(root, "feat: doomed", author=ALICE, days_ago=400)
    (root / "src/doomed.py").unlink()
    _commit(root, "chore: drop doomed", author=BOB, days_ago=5)
    return root


@pytest.fixture(name="kindwise_fix_repo")
def kindwise_fix_repo_fixture(tmp_path: Path) -> Path:
    """Doc-only, test-only and config-only `fix:` commits, plus two controls.

    Mandatory rather than opportunistic: measured on this repository there are
    ZERO doc-only fix commits, so a test against real history would pass
    without exercising anything (spec R11).
    """
    root = _init(tmp_path / "kindwise")

    _write(root, "src/app.py", _lines(2, "app"))
    _write(root, "docs/guide.md", _lines(2, "doc"))
    _write(root, "server/tests/test_app.py", _lines(2, "t"))
    _write(root, "pyproject.toml", _lines(2, "cfg"))
    _commit(root, "feat: seed", author=ALICE, days_ago=60)

    _append(root, "docs/guide.md", 1, "doc")
    _commit(root, "fix(docs): typo", author=ALICE, days_ago=50)

    _append(root, "server/tests/test_app.py", 1, "t")
    _commit(root, "fix: flaky test", author=ALICE, days_ago=40)

    _append(root, "pyproject.toml", 1, "cfg")
    _commit(root, "fix(ci): bad key", author=ALICE, days_ago=30)

    _append(root, "src/app.py", 1, "app")
    _commit(root, "fix: real bug", author=ALICE, days_ago=20)

    _append(root, "src/app.py", 1, "app")
    _append(root, "docs/guide.md", 1, "doc")
    _commit(root, "fix(core): mixed source and doc", author=ALICE, days_ago=10)

    return root


@pytest.fixture(name="cochange_repo")
def cochange_repo_fixture(tmp_path: Path) -> Path:
    """Pairs at support 3 and 2, and one sweeping commit of six paths.

    (a, b) is seen three times, (c, d) twice, and s1..s6 share exactly one
    commit. That gives a boundary on both knobs: `min_support` separates (a, b)
    from (c, d), and `max_files_per_commit` at 5 vs 6 separates the sweep from
    everything else.
    """
    root = _init(tmp_path / "cochange")

    for index, days in enumerate((60, 50, 40)):
        _append(root, "a.py", 1, "a")
        _append(root, "b.py", 1, "b")
        _commit(root, f"feat: pair ab {index}", author=ALICE, days_ago=days)

    for index, days in enumerate((30, 20)):
        _append(root, "c.py", 1, "c")
        _append(root, "d.py", 1, "d")
        _commit(root, f"feat: pair cd {index}", author=ALICE, days_ago=days)

    for n in range(1, 7):
        _write(root, f"s{n}.py", _lines(1, f"s{n}"))
    _commit(root, "chore: sweep six files", author=ALICE, days_ago=10)

    return root


@pytest.fixture(name="hostile_path_repo")
def hostile_path_repo_fixture(tmp_path: Path) -> Path:
    """A space, a double quote, a non-ASCII character, and a binary file."""
    root = _init(tmp_path / "hostile")
    _write(root, 'dir with space/a "quoted" café.txt', _lines(2, "q"))
    _write(root, "plain.py", _lines(1, "p"))
    _commit(root, "feat: hostile paths", author=ALICE, days_ago=30)
    (root / "asset.bin").write_bytes(b"\x00\x01\x02\x03\x00\xff")
    _commit(root, "fix(assets): binary", author=BOB, days_ago=20)
    _git(root, "commit", "-q", "--allow-empty", "-m", "chore: nothing changed", when=_when(10))
    return root


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session: Session, authored_repo: Path) -> Workspace:
    ws = Workspace(slug="signals", name="signals", repo_path=str(authored_repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="other_workspace")
def other_workspace_fixture(session: Session) -> Workspace:
    ws = Workspace(slug="bystander", name="bystander", repo_path="")
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="migrated_engine")
def migrated_engine_fixture(tmp_path: Path):
    """A database with every table *except* the two this ticket adds.

    Built by creating the full metadata and dropping the pair back off, so the
    migration runs against a realistic schema (workspaces exists, so the
    foreign key resolves) and still has work to do.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'migrate.db'}")
    SQLModel.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS file_co_change_pairs"))
        conn.execute(text("DROP TABLE IF EXISTS file_git_signals"))
    return engine


# --------------------------------------------------------------------------
# Small readers over the results.
# --------------------------------------------------------------------------


def _pairs(signals) -> dict[tuple[str, str], int]:
    return {(p.file_path, p.partner_path): p.support for p in signals.pairs}


def _indexes(engine, table: str) -> set[str]:
    with engine.connect() as conn:
        return {row[1] for row in conn.execute(text(f"PRAGMA index_list({table})"))}


def _columns(engine, table: str) -> dict[str, str]:
    with engine.connect() as conn:
        return {row[1]: row[2] for row in conn.execute(text(f"PRAGMA table_info({table})"))}


def _package_modules() -> list[Path]:
    return sorted(PACKAGE_ROOT.glob("*.py"))


def _imported_names(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):  # py-org: allow-isinstance - ast node dispatch
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):  # py-org: allow-isinstance - ast node dispatch
            if node.module:
                names.add(node.module)
    return names


# ==========================================================================
# R1 / AC4 — SignalConfig
# ==========================================================================


def test_the_config_carries_exactly_three_knobs_at_their_measured_defaults():
    cfg = SignalConfig()
    assert cfg.window_days == 180
    assert cfg.min_support == 3
    assert cfg.max_files_per_commit == 50
    assert set(SignalConfig.model_fields) == {"window_days", "min_support", "max_files_per_commit"}


def test_the_config_is_frozen():
    cfg = SignalConfig()
    with pytest.raises(Exception):  # noqa: B017 - pydantic raises ValidationError on a frozen set
        cfg.window_days = 2
    assert SignalConfig(window_days=1).window_days == 1
    assert cfg.model_copy(update={"window_days": 1}).window_days == 1


@pytest.mark.parametrize("field", ["window_days", "min_support", "max_files_per_commit"])
def test_each_default_carries_its_measurement_in_a_comment(field):
    """AC4 asks for the measurement beside the default, not for particular words."""
    source = Path(config_module.__file__).read_text(encoding="utf-8").splitlines()
    declared = next(i for i, line in enumerate(source) if line.strip().startswith(f"{field}:"))
    preceding = [line.strip() for line in source[max(0, declared - 8) : declared]]
    assert any(line.startswith("#") for line in preceding), f"{field} has no comment above it"


# ==========================================================================
# R2 — PathKind classification
# ==========================================================================


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("server/tests/fixtures/data.json", PathKind.TEST),
        ("server/tests/test_app.py", PathKind.TEST),
        ("client/src/lib/__tests__/thing.test.ts", PathKind.TEST),
        ("client/src/lib/thing.spec.tsx", PathKind.TEST),
        ("docs/architecture.md", PathKind.DOC),
        ("AGENTS.md", PathKind.DOC),
        ("notes/readme.rst", PathKind.DOC),
        ("pyproject.toml", PathKind.CONFIG),
        (".github/workflows/ci.yml", PathKind.CONFIG),
        ("uv.lock", PathKind.CONFIG),
        ("Dockerfile", PathKind.CONFIG),
        ("server/loregarden/services/foo.py", PathKind.SOURCE),
        ("client/src/App.tsx", PathKind.SOURCE),
        ("tools/thing.zig", PathKind.SOURCE),
    ],
)
def test_path_kind_is_first_match_wins_in_the_normative_order(path, kind):
    assert classify_path(path) == kind


def test_an_unrecognised_extension_falls_through_to_source_rather_than_being_dropped():
    """SOURCE is the fallthrough. Treating unknown code as not-code would
    silently drop bug-fix signal for every language this list has not met."""
    assert classify_path("engine/renderer.wgsl") == PathKind.SOURCE


def test_a_fixture_under_tests_is_test_not_config():
    """The rule order is normative: TEST before CONFIG decides this one."""
    assert classify_path("server/tests/fixtures/x.json") == PathKind.TEST
    assert classify_path("config/x.json") == PathKind.CONFIG


# ==========================================================================
# R3 / AC3 — the fix-commit predicate
# ==========================================================================


@pytest.mark.parametrize(
    "subject",
    [
        "fix: thing",
        "fix(merge-queue): thing",
        "fix!: thing",
        "fix(api)!: thing",
        "FIX: thing",
        "Fix(core): thing",
        "bugfix: thing",
        "hotfix(db): thing",
        "patch: thing",
    ],
)
def test_a_conventional_fix_subject_matches(subject):
    assert is_fix_subject(subject) is True


@pytest.mark.parametrize(
    "subject",
    [
        "feat: this fixes the thing",
        "refactor: prefix the fixture",
        "chore: fix up later",
        "docs: fixing typos",
        "feat(fix): not a fix type",
        "prefix: thing",
        "",
    ],
)
def test_prose_containing_fix_does_not_match(subject):
    """The exact false positive `--grep='^fix'` produces: measured on this
    repository it returns 330 against 316 subjects that really start with fix."""
    assert is_fix_subject(subject) is False


def test_the_package_never_asks_git_to_grep():
    for module in _package_modules():
        source = module.read_text(encoding="utf-8")
        assert "--grep" not in source, f"{module.name} uses git log --grep"


# ==========================================================================
# R4 / AC12 — parsing, with no git process involved
# ==========================================================================

#: Captured from real git on 2026-11-17 with
#:   git log --no-merges --no-renames -z --numstat \
#:       --since='3650 days ago' --format='%x00LGCS%x00%H%x00%aE%x00%ct%x00%s'
#: against a repository built exactly like `hostile_path_repo`. Only the record
#: sentinel and the header field separator are parameterised, because the spec
#: leaves the sentinel to the implementer; every framing byte around them — the
#: NUL that `-z` puts after the header, the newline git emits before the numstat
#: block, the tabs, the per-path NUL terminator, the raw UTF-8 of the path — is
#: verbatim capture. `test_the_captured_framing_still_matches_real_git` re-reads
#: a live repository and fails if git ever changes that framing.
_CAPTURE_TEMPLATE = (
    b"@S@4505849e3eddef4c1ba7b5c25557f3dbd5b64c99@F@a@example.com@F@1767582245"
    b"@F@chore: nothing changed\x00"
    b"@S@41c56cd76dfccce9b9c1799f53b565147a9f06ad@F@b@example.com@F@1767495845"
    b"@F@fix(assets): binary\x00\n"
    b"-\t-\tasset.bin\x00"
    b"@S@c2452ff94443049904b3c6cfc2905e513e747837@F@a@example.com@F@1767409445"
    b"@F@feat: hostile paths\x00\n"
    b'2\t0\tdir with space/a "quoted" caf\xc3\xa9.txt\x00'
    b"1\t0\tplain.py\x00"
)

HOSTILE_PATH = 'dir with space/a "quoted" café.txt'


def _captured_stream() -> bytes:
    return _CAPTURE_TEMPLATE.replace(b"@S@", git_history.RECORD_SENTINEL).replace(
        b"@F@", git_history.FIELD_SEP
    )


@pytest.fixture(name="captured_stream")
def captured_stream_fixture() -> bytes:
    return _captured_stream()


def test_the_parser_reads_every_row_shape_without_a_git_process(captured_stream):
    records = parse_log_stream(captured_stream)

    assert [r.sha[:8] for r in records] == ["4505849e", "41c56cd7", "c2452ff9"]
    assert [r.author_email for r in records] == [
        "a@example.com",
        "b@example.com",
        "a@example.com",
    ]
    assert [r.subject for r in records] == [
        "chore: nothing changed",
        "fix(assets): binary",
        "feat: hostile paths",
    ]
    assert records[0].files == []
    assert records[1].files == [("asset.bin", 0, 0)]
    assert records[2].files == [(HOSTILE_PATH, 2, 0), ("plain.py", 1, 0)]


def test_a_binary_row_is_zero_added_zero_deleted_and_still_counts_as_a_touch(captured_stream):
    binary_commit = parse_log_stream(captured_stream)[1]
    assert binary_commit.files == [("asset.bin", 0, 0)]


def test_the_committer_timestamp_is_read_as_aware_utc(captured_stream):
    first = parse_log_stream(captured_stream)[0]
    assert first.committed_at == datetime.fromtimestamp(1767582245, tz=UTC)
    assert first.committed_at.tzinfo is not None


def test_an_unrecognised_row_raises_and_names_the_row(captured_stream):
    """Not skipped, and not mis-keyed as a path: a silent wrong path key is the
    failure this guard exists for."""
    corrupted = captured_stream.replace(b"1\t0\tplain.py\x00", b"not a numstat row\x00")

    with pytest.raises(GitSignalsParseError) as caught:
        parse_log_stream(corrupted)

    assert "not a numstat row" in str(caught.value)


def test_a_rename_shaped_row_is_not_silently_accepted(captured_stream):
    """`--no-renames` makes the rename shape structurally absent (plan D8).

    Under `-z` a rename is NOT `{old => new}`: git emits an EMPTY path field
    followed by the two paths as separate NUL-delimited chunks, captured here
    as `0\\t0\\t\\0old.py\\0new.py\\0`. A parser that split naively would key a
    row on the empty string and then on a bare `new.py` with no counts. If the
    flag is ever dropped this must shout rather than invent a path key.
    """
    corrupted = captured_stream.replace(b"1\t0\tplain.py\x00", b"0\t0\t\x00old.py\x00new.py\x00")

    with pytest.raises(GitSignalsParseError):
        parse_log_stream(corrupted)


def test_the_log_command_carries_the_flags_the_correctness_rests_on():
    args = git_history.log_args(SignalConfig())
    assert "--no-renames" in args
    assert "-z" in args
    assert "--numstat" in args
    assert "--no-merges" in args
    assert any(arg.startswith("--since=") and "180" in arg for arg in args)
    assert not any("--grep" in arg for arg in args)


def test_the_captured_framing_still_matches_real_git(hostile_path_repo, config):
    """The one test that pins the literal above to reality. If git changes how
    `-z --numstat --format` are framed, this fails and the capture is stale."""
    signals = compute_git_signals(hostile_path_repo, config)

    assert HOSTILE_PATH in signals.files
    assert signals.files["asset.bin"].churn_added == 0
    assert signals.files["asset.bin"].churn_commits == 1
    assert signals.commits_read == 3


# ==========================================================================
# R5 / AC9 — empty and failed must not collapse
# ==========================================================================


def test_a_commitless_repository_is_empty_with_a_basis_and_no_exception(commitless_repo, config):
    signals = compute_git_signals(commitless_repo, config)

    assert signals.empty_basis == EmptyBasis.NO_HISTORY
    assert signals.commits_read == 0
    assert signals.records == []
    assert signals.files == {}
    assert signals.head_sha == ""


def test_history_entirely_outside_the_window_is_a_different_basis(outside_window_repo, config):
    signals = compute_git_signals(outside_window_repo, config)

    assert signals.empty_basis == EmptyBasis.NO_COMMITS_IN_WINDOW
    assert signals.commits_read == 0
    assert signals.files == {}
    assert signals.head_sha != ""


def test_the_empty_basis_vocabulary_has_exactly_the_two_reachable_members():
    """`NO_SOURCE_FILES` was dropped in the spec stage: rows are written for
    every path in the window regardless of PathKind, so nothing can set it."""
    assert {member.value for member in EmptyBasis} == {
        EmptyBasis.NO_HISTORY.value,
        EmptyBasis.NO_COMMITS_IN_WINDOW.value,
    }


def test_a_populated_window_has_no_empty_basis(authored_repo, config):
    assert compute_git_signals(authored_repo, config).empty_basis is None


def test_a_path_that_is_not_a_repository_raises_and_carries_the_exit_code(tmp_path, config):
    with pytest.raises(GitSignalsReadError) as caught:
        compute_git_signals(tmp_path / "definitely-not-a-repo", config)

    assert caught.value.returncode != 0
    assert caught.value.stderr
    assert str(caught.value.returncode) in str(caught.value)


def test_an_existing_directory_that_is_not_a_repository_also_raises(tmp_path, config):
    """Exit 128 means both 'no commits yet' and 'not a git repository'.
    Classifying on the exit code alone would make a wrong path look empty."""
    plain = tmp_path / "plain"
    plain.mkdir()

    with pytest.raises(GitSignalsReadError):
        compute_git_signals(plain, config)


def test_a_file_never_committed_produces_no_row(uncommitted_repo, config):
    signals = compute_git_signals(uncommitted_repo, config)

    assert "src/committed.py" in signals.files
    assert "src/never_committed.py" not in signals.files


# ==========================================================================
# R6 / AC1 — the four reducers
# ==========================================================================


@pytest.mark.parametrize(("path", "expected"), sorted(EXPECTED_SIGNALS.items()))
def test_every_signal_group_matches_the_scripted_history(authored_repo, config, path, expected):
    commits, added, deleted, author, share, authors, bugfixes = expected
    row = compute_git_signals(authored_repo, config).files[path]

    assert row.file_path == path
    assert (row.churn_commits, row.churn_added, row.churn_deleted) == (commits, added, deleted)
    assert row.top_author == author
    assert row.top_author_added_share == pytest.approx(share)
    assert row.distinct_authors == authors
    assert row.bugfix_commits == bugfixes


def test_the_window_sees_every_commit_and_every_path(authored_repo, config):
    signals = compute_git_signals(authored_repo, config)
    assert signals.commits_read == 8
    assert set(signals.files) == set(EXPECTED_SIGNALS)


def test_last_commit_at_is_the_newest_touch_not_the_newest_commit(authored_repo, config):
    files = compute_git_signals(authored_repo, config).files

    assert files["src/core.py"].last_commit_at < files["src/tie.py"].last_commit_at
    assert files["README.md"].last_commit_at < files["src/tie.py"].last_commit_at
    assert files["src/core.py"].last_commit_at.tzinfo is not None


def test_last_bugfix_at_is_set_for_fixed_paths_and_null_for_the_rest(authored_repo, config):
    files = compute_git_signals(authored_repo, config).files

    assert files["src/core.py"].last_bugfix_at is not None
    assert files["src/core.py"].last_bugfix_at == files["src/helper.py"].last_bugfix_at
    assert files["README.md"].last_bugfix_at is None
    assert files["src/tie.py"].last_bugfix_at is None


def test_a_two_author_tie_breaks_to_the_lexicographically_smallest_email(authored_repo, config):
    """Both authors added three lines; bob got there first and committed last.
    Only the tie rule picks alice, so this fails if the rule is dropped."""
    row = compute_git_signals(authored_repo, config).files["src/tie.py"]

    assert row.top_author == ALICE
    assert row.top_author_added_share == pytest.approx(0.5)


def test_the_computation_is_identical_across_two_runs(authored_repo, config):
    first = compute_git_signals(authored_repo, config)
    second = compute_git_signals(authored_repo, config)

    assert first.files == second.files
    assert _pairs(first) == _pairs(second)
    assert first.commits_read == second.commits_read


def test_a_deletion_only_history_has_no_owner_rather_than_an_arbitrary_one(deletion_repo, config):
    row = compute_git_signals(deletion_repo, config).files["src/doomed.py"]

    assert row.churn_added == 0
    assert row.churn_deleted == 4
    assert row.churn_commits == 1
    assert row.top_author == ""
    assert row.top_author_added_share == 0.0
    assert row.distinct_authors == 1


def test_rows_exist_for_every_path_kind_not_only_source(authored_repo, config):
    """PathKind gates bug-fix attribution only. A doc with churn still gets a row."""
    files = compute_git_signals(authored_repo, config).files
    assert files["README.md"].churn_commits == 2
    assert files["README.md"].bugfix_commits == 0


# --- AC3: the three kind-scoped fix tests, each on its own fixture repo ----


def test_a_doc_only_fix_commit_raises_no_files_bugfix_count(kindwise_fix_repo, config):
    files = compute_git_signals(kindwise_fix_repo, config).files

    assert files["docs/guide.md"].bugfix_commits == 0
    assert files["docs/guide.md"].last_bugfix_at is None
    assert files["docs/guide.md"].churn_commits == 3


def test_a_test_only_fix_commit_raises_no_files_bugfix_count(kindwise_fix_repo, config):
    files = compute_git_signals(kindwise_fix_repo, config).files

    assert files["server/tests/test_app.py"].bugfix_commits == 0
    assert files["server/tests/test_app.py"].last_bugfix_at is None
    assert files["server/tests/test_app.py"].churn_commits == 2


def test_a_config_only_fix_commit_raises_no_files_bugfix_count(kindwise_fix_repo, config):
    files = compute_git_signals(kindwise_fix_repo, config).files

    assert files["pyproject.toml"].bugfix_commits == 0
    assert files["pyproject.toml"].last_bugfix_at is None
    assert files["pyproject.toml"].churn_commits == 2


def test_a_mixed_fix_commit_credits_its_source_path_and_not_its_doc(kindwise_fix_repo, config):
    """Spec S3: the exclusion is path-level, so the mixed commit is not wholly
    included nor wholly dropped."""
    files = compute_git_signals(kindwise_fix_repo, config).files

    assert files["src/app.py"].bugfix_commits == 2
    assert files["docs/guide.md"].bugfix_commits == 0


# --- AC4: each knob changes the output ------------------------------------


def test_co_change_pairs_are_emitted_in_both_directions(cochange_repo, config):
    pairs = _pairs(compute_git_signals(cochange_repo, config))

    assert pairs == {("a.py", "b.py"): 3, ("b.py", "a.py"): 3}


def test_a_pair_below_min_support_is_absent_and_at_min_support_is_present(cochange_repo):
    at_three = _pairs(compute_git_signals(cochange_repo, SignalConfig(min_support=3)))
    at_two = _pairs(compute_git_signals(cochange_repo, SignalConfig(min_support=2)))

    assert ("c.py", "d.py") not in at_three
    assert at_two[("c.py", "d.py")] == 2
    assert at_two[("d.py", "c.py")] == 2


def test_a_commit_above_the_file_cap_contributes_no_pairs(cochange_repo):
    cfg = SignalConfig(min_support=1, max_files_per_commit=5)
    pairs = _pairs(compute_git_signals(cochange_repo, cfg))

    assert not any(key[0].startswith("s") for key in pairs)
    assert pairs[("a.py", "b.py")] == 3


def test_the_same_commit_at_the_cap_contributes_its_pairs(cochange_repo):
    cfg = SignalConfig(min_support=1, max_files_per_commit=6)
    pairs = _pairs(compute_git_signals(cochange_repo, cfg))

    sweep = {key: value for key, value in pairs.items() if key[0].startswith("s")}
    assert len(sweep) == 30  # 15 unordered pairs, both directions
    assert all(value == 1 for value in sweep.values())


def test_a_single_file_commit_contributes_no_pair(cochange_repo):
    cfg = SignalConfig(min_support=1, max_files_per_commit=50)
    pairs = _pairs(compute_git_signals(cochange_repo, cfg))

    assert all(a != b for a, b in pairs)
    assert ("a.py", "a.py") not in pairs


def test_a_commit_outside_the_window_contributes_nothing(window_repo):
    narrow = compute_git_signals(window_repo, SignalConfig(window_days=180))
    wide = compute_git_signals(window_repo, SignalConfig(window_days=1000))

    assert set(narrow.files) == {"src/recent.py"}
    assert narrow.commits_read == 1
    assert set(wide.files) == {"src/recent.py", "src/ancient.py"}
    assert wide.commits_read == 2


# ==========================================================================
# R7 / AC5, AC7 — schema and migration
# ==========================================================================

EXPECTED_INDEXES = {
    "file_git_signals": {
        "uq_file_git_signals_path",
        "ix_file_git_signals_churn",
        "ix_file_git_signals_bugfix",
    },
    "file_co_change_pairs": {"uq_file_co_change", "ix_file_co_change_support"},
}


def test_the_migration_builds_both_tables_and_all_five_named_indexes(migrated_engine):
    with migrated_engine.begin() as conn:
        code_signals_migration.m_code_signals(conn)

    for table, names in EXPECTED_INDEXES.items():
        assert names <= _indexes(migrated_engine, table), table


def test_running_the_migration_twice_is_a_no_op(migrated_engine):
    with migrated_engine.begin() as conn:
        code_signals_migration.m_code_signals(conn)
    before = {t: _indexes(migrated_engine, t) for t in EXPECTED_INDEXES}

    with migrated_engine.begin() as conn:
        code_signals_migration.m_code_signals(conn)

    assert {t: _indexes(migrated_engine, t) for t in EXPECTED_INDEXES} == before


def test_a_partial_build_is_completed_rather_than_failed(migrated_engine):
    with migrated_engine.begin() as conn:
        code_signals_migration.m_code_signals(conn)
    with migrated_engine.begin() as conn:
        conn.execute(text("DROP INDEX ix_file_git_signals_bugfix"))

    with migrated_engine.begin() as conn:
        code_signals_migration.m_code_signals(conn)

    assert "ix_file_git_signals_bugfix" in _indexes(migrated_engine, "file_git_signals")


def test_the_migration_is_registered_in_the_chain():
    ids = [mid for mid, _ in MIGRATIONS]
    registered = [mid for mid in ids if "code_signal" in mid]
    assert len(registered) == 1, "exactly one code-signals migration id"


def test_every_signal_is_its_own_typed_scalar_column(migrated_engine):
    """AC5: no JSON column, no serialized list, no delimited signal set."""
    with migrated_engine.begin() as conn:
        code_signals_migration.m_code_signals(conn)

    for table in EXPECTED_INDEXES:
        columns = _columns(migrated_engine, table)
        assert columns, table
        assert not any(name.endswith("_json") for name in columns), table
        assert not any("JSON" in (kind or "").upper() for kind in columns.values()), table

    signals = _columns(migrated_engine, "file_git_signals")
    assert {
        "workspace_id",
        "file_path",
        "churn_commits",
        "churn_added",
        "churn_deleted",
        "last_commit_at",
        "top_author",
        "top_author_added_share",
        "distinct_authors",
        "bugfix_commits",
        "last_bugfix_at",
        "window_days",
        "head_sha",
        "computed_at",
    } <= set(signals)
    assert {"workspace_id", "file_path", "partner_path", "support", "computed_at"} <= set(
        _columns(migrated_engine, "file_co_change_pairs")
    )


def test_the_share_column_is_named_for_authored_lines_not_ownership():
    """Plan D1: the column must not read as surviving-line share to 301."""
    names = set(FileGitSignal.model_fields)
    assert "top_author_added_share" in names
    assert "ownership_pct" not in names


# ==========================================================================
# R8 / AC6, AC10 — the store seam
# ==========================================================================


def _signal_rows(session: Session, workspace_id: str) -> list[FileGitSignal]:
    return list(
        session.exec(select(FileGitSignal).where(FileGitSignal.workspace_id == workspace_id)).all()
    )


def _pair_rows(session: Session, workspace_id: str) -> list[FileCoChangePair]:
    return list(
        session.exec(
            select(FileCoChangePair).where(FileCoChangePair.workspace_id == workspace_id)
        ).all()
    )


def test_a_refresh_writes_one_row_per_path_and_two_per_pair(
    session, workspace, authored_repo, config
):
    report = refresh_workspace_signals(session, workspace.id, authored_repo, config)

    assert report.commits_read == 8
    assert report.files_seen == 4
    assert report.signal_rows == 4
    assert report.pair_rows == 2
    assert report.empty_basis is None
    assert report.head_sha == _git(authored_repo, "rev-parse", "HEAD").stdout.strip()
    assert report.elapsed_seconds >= 0
    assert report.elapsed_seconds < 22

    assert len(_signal_rows(session, workspace.id)) == 4
    assert {(p.file_path, p.partner_path) for p in _pair_rows(session, workspace.id)} == {
        ("src/core.py", "src/helper.py"),
        ("src/helper.py", "src/core.py"),
    }


def test_the_report_is_a_return_value_carrying_every_figure(
    session, workspace, authored_repo, config
):
    """AC10: a count nobody reads cannot tell a working computation from a
    silent no-op, so the measurement is returned rather than logged."""
    report = refresh_workspace_signals(session, workspace.id, authored_repo, config)

    for field in (
        "commits_read",
        "files_seen",
        "signal_rows",
        "pair_rows",
        "elapsed_seconds",
        "head_sha",
        "empty_basis",
    ):
        assert hasattr(report, field), field


def test_two_consecutive_refreshes_leave_identical_rows(session, workspace, authored_repo, config):
    refresh_workspace_signals(session, workspace.id, authored_repo, config)
    first = sorted(
        (r.file_path, r.churn_commits, r.top_author, r.bugfix_commits)
        for r in _signal_rows(session, workspace.id)
    )

    second_report = refresh_workspace_signals(session, workspace.id, authored_repo, config)
    second = sorted(
        (r.file_path, r.churn_commits, r.top_author, r.bugfix_commits)
        for r in _signal_rows(session, workspace.id)
    )

    assert first == second
    assert second_report.signal_rows == 4
    assert len(_pair_rows(session, workspace.id)) == 2


def test_a_refresh_over_a_commitless_repo_writes_zero_rows_and_does_not_raise(
    session, workspace, commitless_repo, config
):
    report = refresh_workspace_signals(session, workspace.id, commitless_repo, config)

    assert report.empty_basis == EmptyBasis.NO_HISTORY
    assert report.signal_rows == 0
    assert _signal_rows(session, workspace.id) == []


def test_an_empty_window_clears_previous_rows_because_it_is_a_true_answer(
    session, workspace, authored_repo, outside_window_repo, config
):
    refresh_workspace_signals(session, workspace.id, authored_repo, config)
    assert _signal_rows(session, workspace.id)

    report = refresh_workspace_signals(session, workspace.id, outside_window_repo, config)

    assert report.empty_basis == EmptyBasis.NO_COMMITS_IN_WINDOW
    assert _signal_rows(session, workspace.id) == []


def test_a_failed_read_raises_and_leaves_the_existing_rows_intact(
    session, workspace, authored_repo, tmp_path, config
):
    """The one way this writer can destroy data: deleting before reading."""
    refresh_workspace_signals(session, workspace.id, authored_repo, config)
    before = len(_signal_rows(session, workspace.id))
    assert before == 4

    with pytest.raises(GitSignalsReadError):
        refresh_workspace_signals(session, workspace.id, tmp_path / "gone", config)

    session.rollback()
    assert len(_signal_rows(session, workspace.id)) == before
    assert len(_pair_rows(session, workspace.id)) == 2


def test_a_refresh_does_not_touch_another_workspaces_rows(
    session, workspace, other_workspace, authored_repo, config
):
    session.add(
        FileGitSignal(
            workspace_id=other_workspace.id,
            file_path="src/core.py",
            churn_commits=99,
            churn_added=0,
            churn_deleted=0,
            last_commit_at=datetime.now(UTC).replace(tzinfo=None),
            top_author=ZOE,
            top_author_added_share=1.0,
            distinct_authors=1,
            bugfix_commits=0,
            window_days=180,
            head_sha="deadbeef",
        )
    )
    session.commit()

    refresh_workspace_signals(session, workspace.id, authored_repo, config)

    survivors = _signal_rows(session, other_workspace.id)
    assert [r.churn_commits for r in survivors] == [99]


def test_signals_for_path_reads_one_row_and_returns_none_for_an_unknown_path(
    session, workspace, authored_repo, config
):
    refresh_workspace_signals(session, workspace.id, authored_repo, config)

    found = signals_for_path(session, workspace.id, "src/core.py")
    assert found is not None
    assert found.churn_commits == 5
    assert found.top_author == ALICE
    assert found.top_author_added_share == pytest.approx(0.6)
    assert found.last_commit_at.tzinfo is not None

    assert signals_for_path(session, workspace.id, "src/nowhere.py") is None


def test_the_stored_row_round_trips_the_computed_value(session, workspace, authored_repo, config):
    computed = compute_git_signals(authored_repo, config).files["src/helper.py"]
    refresh_workspace_signals(session, workspace.id, authored_repo, config)

    assert signals_for_path(session, workspace.id, "src/helper.py") == computed


def test_top_files_by_churn_returns_the_highest_first(session, workspace, authored_repo, config):
    refresh_workspace_signals(session, workspace.id, authored_repo, config)

    top = top_files_by(session, workspace.id, SignalKind.CHURN_COMMITS, 3)

    assert [row.file_path for row in top] == ["src/core.py", "src/helper.py", "README.md"]
    assert [row.churn_commits for row in top] == [5, 3, 2]


def test_top_files_by_bugfix_returns_the_most_fixed_first(
    session, workspace, authored_repo, config
):
    refresh_workspace_signals(session, workspace.id, authored_repo, config)

    top = top_files_by(session, workspace.id, SignalKind.BUGFIX_COMMITS, 2)

    assert [row.file_path for row in top] == ["src/core.py", "src/helper.py"]
    assert [row.bugfix_commits for row in top] == [3, 2]


def test_top_files_by_is_scoped_to_the_workspace(
    session, workspace, other_workspace, authored_repo, config
):
    refresh_workspace_signals(session, workspace.id, authored_repo, config)

    assert top_files_by(session, other_workspace.id, SignalKind.CHURN_COMMITS, 5) == []


def test_the_signal_vocabulary_has_one_member_per_top_n_index():
    """An index with no caller is a guess; an enum member with no index is a
    silent table scan."""
    assert {member.value for member in SignalKind} == {
        SignalKind.CHURN_COMMITS.value,
        SignalKind.BUGFIX_COMMITS.value,
    }


# ==========================================================================
# R9 / AC2, AC12 — boundaries
# ==========================================================================

FORBIDDEN_IMPORTS = (
    "loregarden.agents",
    "loregarden.mcp",
    "loregarden.api",
    "loregarden.services.builtin_orchestrator",
    "loregarden.services.workflow_state",
    "loregarden.services.workflow_routing",
    "loregarden.services.orchestration",
)


@pytest.mark.parametrize("module", _package_modules(), ids=lambda p: p.name)
def test_no_module_in_the_package_can_reach_the_orchestrator(module):
    """A derived index must not be able to move a ticket. The consumers import
    this package; it imports none of them."""
    imported = _imported_names(module.read_text(encoding="utf-8"))

    for name in imported:
        for forbidden in FORBIDDEN_IMPORTS:
            assert not (name == forbidden or name.startswith(f"{forbidden}.")), (
                f"{module.name} imports {name}"
            )


def test_the_reducers_know_nothing_about_a_database():
    imported = _imported_names(Path(compute_module.__file__).read_text(encoding="utf-8"))

    assert not any(
        name.split(".")[0] in {"sqlmodel", "sqlalchemy"} or name.startswith("loregarden.db")
        for name in imported
    )


def test_the_classifier_knows_nothing_about_git_or_a_database():
    imported = _imported_names(Path(classify_module.__file__).read_text(encoding="utf-8"))

    assert "loregarden.services.git_subprocess" not in imported
    assert "subprocess" not in imported


@pytest.mark.parametrize("forbidden", ["subprocess.run", "subprocess.Popen", "os.system"])
def test_the_package_never_spawns_a_process_itself(forbidden):
    """AC2: GIT_DIR overrides cwd, so an unscrubbed call reads another repo."""
    for module in _package_modules():
        assert forbidden not in module.read_text(encoding="utf-8"), module.name


def test_only_git_history_shells_git_and_it_does_so_at_most_twice():
    """One `git log` read plus the HEAD lookup. Any third call site is a second
    read nobody budgeted for."""
    call_sites = {
        module.name: module.read_text(encoding="utf-8").count("run_git(")
        for module in _package_modules()
    }

    assert {name for name, count in call_sites.items() if count} == {"git_history.py"}
    assert call_sites["git_history.py"] <= 2


# ==========================================================================
# R10 / AC11 — no operator-visible surface
# ==========================================================================

SURFACE_ROOTS = (
    Path(settings.repo_root) / "server" / "loregarden" / "api",
    Path(settings.repo_root) / "server" / "loregarden" / "mcp",
    Path(settings.repo_root) / "server" / "loregarden" / "cli",
    Path(settings.repo_root) / "client" / "src",
)


@pytest.mark.parametrize("root", SURFACE_ROOTS, ids=lambda p: p.name)
def test_nothing_operator_facing_reaches_the_signals(root):
    """AC11: the signals are reachable only as Python functions and rows. A
    route, a tool, a subcommand or a page here has not met the criterion."""
    if not root.exists():
        pytest.skip(f"{root} is not present in this checkout")

    offenders = [
        path
        for pattern in ("*.py", "*.ts", "*.tsx")
        for path in root.rglob(pattern)
        if "code_signals" in path.read_text(encoding="utf-8", errors="ignore")
    ]

    assert offenders == []


# ==========================================================================
# R12 / AC8, AC10 — the computation writes nothing, and the measurement
# ==========================================================================


def _porcelain(root: Path) -> set[str]:
    result = run_git(
        ["status", "--porcelain"], cwd=root, check=False, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    return set(result.stdout.splitlines())


def test_computing_the_signals_writes_nothing_into_the_repository(authored_repo, config):
    before = _porcelain(authored_repo)
    assert before == set()

    compute_git_signals(authored_repo, config)

    assert _porcelain(authored_repo) == set()


def test_refreshing_writes_nothing_into_the_repository_under_measurement(
    session, workspace, authored_repo, config
):
    refresh_workspace_signals(session, workspace.id, authored_repo, config)

    assert _porcelain(authored_repo) == set()


def test_a_refresh_over_this_checkout_fits_the_measured_shape(session, other_workspace, config):
    """AC10's measurement harness, against this checkout and a throwaway
    database. The porcelain assertion is a DELTA: during implement the worktree
    legitimately holds the implementer's own new files.

    Recorded scale as of 2026-11-16: 1027 commits and 3445 tracked files, which
    supersedes the description's original 728 files / 229 commits (stale by
    roughly 4.5x). Expected shape: 1-3s and 4-20k rows across both tables.
    """
    repo_root = Path(settings.repo_root)
    if not (repo_root / ".git").exists():
        pytest.skip("this checkout is not a git repository")

    before = _porcelain(repo_root)
    report = refresh_workspace_signals(session, other_workspace.id, repo_root, config)
    after = _porcelain(repo_root)

    assert after == before
    assert report.elapsed_seconds < 22
    assert report.commits_read > 0
    assert report.signal_rows > 0
    assert report.head_sha
