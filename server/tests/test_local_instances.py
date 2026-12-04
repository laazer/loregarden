"""Loregarden's local-instance templates, and the boot they launch into.

The launcher itself is lore-eden's and tested there against real processes.
What is loregarden's is what the templates hand it — which worktree, which
database, which server a client proxies to — and the sandbox boot that keeps a
branch server off main's runs and worktrees.
"""

import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from lore_eden.instances import (
    FileInstanceRegistry,
    InstanceKind,
    LaunchContext,
    LaunchRequest,
    TemplateParamError,
    register_self,
)
from loregarden import main as main_module
from loregarden.config import settings
from loregarden.main import app
from loregarden.services import local_instances
from loregarden.services.local_instances import (
    SNAPSHOT_BACKUP_PAGES,
    ClientTemplate,
    DatabaseMode,
    ServerTemplate,
    list_worktrees,
    register_main,
    snapshot_database,
)


@pytest.fixture(name="checkout")
def checkout_fixture(tmp_path: Path) -> Path:
    """A repository with a server/ and client/ like loregarden's, and one worktree."""
    root = tmp_path / "checkout"
    (root / "server").mkdir(parents=True)
    (root / "server" / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (root / "client").mkdir()
    (root / "client" / "package.json").write_text("{}", encoding="utf-8")

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "Test")
    git("add", "-A")
    git("commit", "-q", "-m", "seed")
    git("worktree", "add", "-q", "-b", "feat-x", str(tmp_path / "feat-x"))
    return root


@pytest.fixture(name="main_db")
def main_db_fixture(tmp_path: Path) -> Path:
    path = tmp_path / "main.db"
    with sqlite3.connect(path) as db:
        db.execute("create table tickets (title text)")
        db.execute("insert into tickets values ('from main')")
    return path


@pytest.fixture(name="registry")
def registry_fixture() -> FileInstanceRegistry:
    return local_instances.get_registry()


def _ctx(registry: FileInstanceRegistry, tmp_path: Path) -> LaunchContext:
    instance_dir = tmp_path / "instance"
    instance_dir.mkdir()
    return LaunchContext("loregarden-x-1", instance_dir, registry)


def test_worktrees_are_listed_with_their_branches(checkout: Path, tmp_path: Path) -> None:
    trees = list_worktrees(checkout)
    assert [(t.path.resolve(), t.branch) for t in trees] == [
        (checkout.resolve(), "main"),
        ((tmp_path / "feat-x").resolve(), "feat-x"),
    ]


def test_server_runs_sandboxed_on_a_snapshot_of_main(
    checkout: Path, main_db: Path, registry: FileInstanceRegistry, tmp_path: Path
) -> None:
    ctx = _ctx(registry, tmp_path)
    feat = str((tmp_path / "feat-x").resolve())
    live_captures = tmp_path / "live-captures"
    (live_captures / "t1").mkdir(parents=True)
    (live_captures / "t1" / "shot.png").write_bytes(b"png")
    with (
        patch.object(settings, "repo_root", checkout),
        patch.object(settings, "database_url", f"sqlite:///{main_db}"),
        patch.object(settings, "review_captures_dir", live_captures),
    ):
        spec = ServerTemplate().build(
            LaunchRequest(template="server", params={"worktree": feat}), ctx
        )
    assert spec.env["LOREGARDEN_SANDBOX"] == "1"
    assert spec.env["LOREGARDEN_REPO_ROOT"] == feat
    assert spec.env["LOREGARDEN_OBSIDIAN_VAULT_DIR"] == ""
    snapshot = ctx.instance_dir / "loregarden.db"
    assert spec.env["LOREGARDEN_DATABASE_URL"].endswith(str(snapshot))
    with sqlite3.connect(snapshot) as db:
        assert db.execute("select title from tickets").fetchall() == [("from main",)]
    captures = Path(spec.env["LOREGARDEN_REVIEW_CAPTURES_DIR"])
    assert captures == ctx.instance_dir / "review-captures"
    assert (captures / "t1" / "shot.png").read_bytes() == b"png"
    assert spec.labels["branch"] == "feat-x"


def test_a_fresh_server_database_copies_nothing(
    checkout: Path, main_db: Path, registry: FileInstanceRegistry, tmp_path: Path
) -> None:
    ctx = _ctx(registry, tmp_path)
    with (
        patch.object(settings, "repo_root", checkout),
        patch.object(settings, "database_url", f"sqlite:///{main_db}"),
    ):
        ServerTemplate().build(
            LaunchRequest(
                template="server",
                params={"worktree": str(checkout.resolve()), "database": DatabaseMode.FRESH},
            ),
            ctx,
        )
    assert not (ctx.instance_dir / "loregarden.db").exists()


def test_a_path_that_is_not_one_of_the_repos_worktrees_is_refused(
    checkout: Path, registry: FileInstanceRegistry, tmp_path: Path
) -> None:
    with (
        patch.object(settings, "repo_root", checkout),
        pytest.raises(TemplateParamError, match="must be one of"),
    ):
        ServerTemplate().build(
            LaunchRequest(template="server", params={"worktree": "/etc"}), _ctx(registry, tmp_path)
        )


def test_client_against_main_needs_a_registered_main(
    checkout: Path, registry: FileInstanceRegistry, tmp_path: Path
) -> None:
    with (
        patch.object(settings, "repo_root", checkout),
        pytest.raises(TemplateParamError, match="No main server is registered"),
    ):
        ClientTemplate().build(LaunchRequest(template="client"), _ctx(registry, tmp_path))


def test_client_proxies_to_main_when_it_is_registered(
    checkout: Path, registry: FileInstanceRegistry, tmp_path: Path
) -> None:
    main = register_self(
        registry,
        project="loregarden",
        name="main",
        kind=InstanceKind.SERVER,
        host="127.0.0.1",
        port=8000,
    )
    assert main is not None
    with patch.object(settings, "repo_root", checkout):
        spec = ClientTemplate().build(LaunchRequest(template="client"), _ctx(registry, tmp_path))
    assert spec.env == {"LOREGARDEN_API_TARGET": "http://127.0.0.1:8000"}
    assert spec.target_instance_id == main.record.id
    assert spec.cwd == checkout.resolve() / "client"


def test_main_is_advertised_only_when_the_dev_server_says_where_it_is(
    registry: FileInstanceRegistry,
) -> None:
    assert register_main() is None
    with patch.object(settings, "dev_port", 8123):
        handle = register_main()
        assert handle is not None
        assert registry.find_main("loregarden").url == "http://127.0.0.1:8123"
        with patch.object(settings, "sandbox", True):
            assert register_main() is None
        handle.release()


def test_sandbox_boot_skips_recovery_and_the_reconcile_timer(isolated_db) -> None:
    with (
        patch.object(settings, "sandbox", True),
        patch.object(main_module, "_recover_previous_boot") as recover,
        patch.object(main_module, "start_reconcile_loop") as timer,
    ):
        with TestClient(app):
            pass
    recover.assert_not_called()
    timer.assert_not_called()


def test_ordinary_boot_still_recovers(isolated_db) -> None:
    with (
        patch.object(main_module, "_recover_previous_boot") as recover,
        patch.object(main_module, "start_reconcile_loop", return_value=None),
    ):
        with TestClient(app):
            pass
    recover.assert_called_once()


def test_templates_are_served_under_api_instances(client: TestClient) -> None:
    response = client.get("/api/instances/templates")
    assert response.status_code == 200, response.text
    assert sorted(t["name"] for t in response.json()) == ["loregarden/client", "loregarden/server"]
    assert client.get("/api/instances").json() == {"instances": [], "unreadable": []}


# -- the stepped backup, against a source that is still being written ---------

#: Enough pages that `SNAPSHOT_BACKUP_PAGES` takes more than one step, so a
#: restart has progress to throw away. 2048 pages is ~8.4 MB per step.
_STEPPED_SOURCE_MB = 60
#: The writer's bounded lifetime. The copy must finish well inside it; with the
#: defect the copy cannot finish until the writer stops, which is also what
#: makes this test terminate either way.
_WRITER_SECONDS = 15

_WRITER = """
import sqlite3, sys, time
conn = sqlite3.connect(sys.argv[1])
conn.execute("INSERT INTO busy VALUES ('started')")
conn.commit()
end = time.monotonic() + float(sys.argv[2])
while time.monotonic() < end:
    conn.execute("INSERT INTO busy VALUES ('x')")
    conn.commit()
    time.sleep(0.005)
"""


def test_the_database_copy_converges_while_main_keeps_writing(tmp_path: Path) -> None:
    """`snapshot_database` must finish while main is still writing to the source.

    Its own docstring promises "a consistent copy of main's database, taken
    while main keeps writing", and both callers do exactly that: `task sandbox`
    copies the live database with the dev server running (the live WAL changed
    in 13 of 19 one-second intervals when this was measured), and
    `ServerTemplate.build` does it for `database=snapshot`.

    `Connection.backup(pages=N)` with N > 0 releases the source lock between
    steps, so an EXTERNAL writer restarts the copy from zero — `remaining` goes
    back UP, and the copy converges only once the writing stops. A copy of the
    live 1,979,411-page database takes ~240 s, so it would never converge.
    """
    source = tmp_path / "main.db"
    with sqlite3.connect(source) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.execute("CREATE TABLE busy (v TEXT)")
        for _ in range(_STEPPED_SOURCE_MB // 5):
            conn.executemany("INSERT INTO t VALUES (?)", [("y" * 500,)] * 10_000)
            conn.commit()

    writer_script = tmp_path / "writer.py"
    writer_script.write_text(_WRITER)
    writer = subprocess.Popen(
        [sys.executable, str(writer_script), str(source), str(_WRITER_SECONDS)]
    )
    try:
        # do not start the copy until the writer has really committed once
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with sqlite3.connect(f"file:{source}?mode=ro", uri=True) as probe:
                if probe.execute("SELECT count(*) FROM busy").fetchone()[0]:
                    break
            time.sleep(0.05)
        else:  # pragma: no cover - the writer failed to start at all
            pytest.fail("the concurrent writer never committed")

        remaining: list[int] = []
        started = time.monotonic()
        with patch.object(settings, "database_url", f"sqlite:///{source}"):
            snapshot_database(
                tmp_path / "copy.db",
                progress=lambda status, left, total: remaining.append(left),
            )
        elapsed = time.monotonic() - started
    finally:
        writer.terminate()
        writer.wait(timeout=10)

    discarded = sum(1 for a, b in zip(remaining, remaining[1:]) if b > a)
    assert elapsed < _WRITER_SECONDS / 2, (
        f"the copy took {elapsed:.1f} s of the writer's {_WRITER_SECONDS} s, i.e. it only "
        f"converged once the writing stopped: the backup threw away its progress {discarded} "
        f"time(s) (`remaining` went back up). pages={SNAPSHOT_BACKUP_PAGES} releases the source "
        "lock between steps, so an external writer restarts the copy from zero."
    )
    with sqlite3.connect(f"file:{tmp_path / 'copy.db'}?mode=ro", uri=True) as copy:
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_the_copy_reports_a_real_percentage_before_it_finishes(tmp_path: Path) -> None:
    """Progress must advance *during* the copy, not arrive once at 100%.

    The single-step backup that makes the copy converge cannot report through
    sqlite's own callback — one step fires it once, on completion, which is the
    four minutes of total silence the Loading criterion exists to replace. So
    the percentage is read from the destination's measured growth instead, and
    this pins that it is a true series: several readings, strictly before the
    end, never going backwards, over the page count the source reported up
    front.

    Without this, swapping the watcher back for `backup(progress=…)` would
    still converge, still pass every other test, and quietly ship the silence.
    """
    source = tmp_path / "main.db"
    with sqlite3.connect(source) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t (v TEXT)")
        for _ in range(_STEPPED_SOURCE_MB // 5):
            conn.executemany("INSERT INTO t VALUES (?)", [("y" * 500,)] * 10_000)
            conn.commit()
    with sqlite3.connect(f"file:{source}?mode=ro", uri=True) as probe:
        pages = probe.execute("PRAGMA page_count").fetchone()[0]

    seen: list[tuple[int, int]] = []
    with (
        patch.object(local_instances, "PROGRESS_POLL_SECONDS", 0.002),
        patch.object(settings, "database_url", f"sqlite:///{source}"),
    ):
        snapshot_database(
            tmp_path / "copy.db",
            progress=lambda status, left, total: seen.append((left, total)),
        )

    assert len(seen) >= 3, (
        f"only {len(seen)} progress reading(s): that is a spinner, not a percentage"
    )
    assert {total for _left, total in seen} == {pages}, "the page count must be the source's own"
    remaining = [left for left, _total in seen]
    assert remaining == sorted(remaining, reverse=True), (
        f"`remaining` went back up, so the copy threw away progress: {remaining}"
    )
    assert remaining[0] < pages, "the first reading already claims nothing was copied"
    assert remaining[0] > 0, (
        "the first reading is already at 100%, so every reading landed after the copy finished — "
        "that is the silence this reports instead of a percentage"
    )
