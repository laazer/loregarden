"""Loregarden's local-instance templates, and the boot they launch into.

The launcher itself is lore-eden's and tested there against real processes.
What is loregarden's is what the templates hand it — which worktree, which
database, which server a client proxies to — and the sandbox boot that keeps a
branch server off main's runs and worktrees.
"""

import json
import os
import re
import shutil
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
from lore_eden.instances.manager import STOP_GRACE_SECONDS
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
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.toolchain import require_commands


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
    # Without its own limit uvicorn waits forever for a request being answered, and
    # every stop during one ends in SIGKILL once the launcher's grace runs out.
    wait = int(spec.command[spec.command.index("--timeout-graceful-shutdown") + 1])
    assert 0 < wait < STOP_GRACE_SECONDS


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


# --------------------------------------------------------------------------- #
# The node preflight on the client template (lg-carry-product-1383 AC12)
# --------------------------------------------------------------------------- #
#
# `ClientTemplate.build` launches `test -d node_modules || npm ci; exec npm run
# dev …` under whatever `node` the instance process inherits. Under a Node older
# than `client/package.json` engines.node, Vite dies on syntax it cannot parse
# and still exits 0, so the operator gets only a readiness timeout from
# `health_path="/"` / `CLIENT_READY_TIMEOUT_SECONDS` naming neither Node nor the
# version needed — the same defect as `scripts/sandbox.sh`, second arm.
#
# These exercise the real `sh` command the template builds, in a real client
# directory, against the REAL checker under the REAL node. The out-of-range
# condition comes from the DECLARED range, never from a stub `node`: a stub that
# printed the refusal itself would prove only the stub (wrong oracle). `npm` IS
# stubbed — it is a true external boundary, and it is also how "npm was never
# reached" becomes observable rather than inferred from absent output.

# OWN_CHECKOUT_ROOT, not REPO_ROOT: the checker and local_instances.py read
# here are the ones THIS BRANCH changed. Through REPO_ROOT a run that
# inherits LOREGARDEN_REPO_ROOT naming another checkout greps that tree
# instead, and the AC12c assertion below passes vacuously without ever
# reading this branch's code. See tests/repo_paths.py.
CHECK_NODE_VERSION = OWN_CHECKOUT_ROOT / "client" / "scripts" / "check-node-version.cjs"

#: What a stub npm records, so reaching it is observable (AC12a).
NPM_STUB = '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$NPM_LOG"\nexit 0\n'


def _running_node_version() -> str:
    """`process.version` of the node these tests run under, e.g. `v26.4.0`.

    Read from node itself, so the oracle is the version actually used and not a
    literal that rots on the next upgrade.
    """
    require_commands("node")
    return subprocess.run(
        [shutil.which("node"), "-p", "process.version"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()


def _range_the_running_node_fails() -> str:
    """A declared `engines.node` the running node cannot satisfy.

    Derived from the running major, so it stays out of range on every host
    rather than only on one that does not run Node 14.
    """
    major = int(_running_node_version().lstrip("v").split(".")[0])
    return "^14.17.0" if major != 14 else f"^{major + 1}.0.0"


def _range_the_running_node_satisfies() -> str:
    major = int(_running_node_version().lstrip("v").split(".")[0])
    return f">={major}.0.0"


def _client_with_the_real_checker(checkout: Path, engines_node: str | None) -> None:
    """Give the checkout's `client/` the real checker and a declared range.

    The checker is a copy of the shipping file, so what the command runs is the
    one that runs in production. `engines_node=None` omits the key, which is how
    the checker's exit 2 ("cannot check the Node version") is reached without a
    seam in production code.
    """
    scripts = checkout / "client" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    shutil.copy2(CHECK_NODE_VERSION, scripts / "check-node-version.cjs")
    manifest: dict[str, object] = {"name": "client", "private": True}
    if engines_node is not None:
        manifest["engines"] = {"node": engines_node}
    (checkout / "client" / "package.json").write_text(json.dumps(manifest) + "\n", encoding="utf-8")


def _build_client_spec(checkout: Path, registry: FileInstanceRegistry, tmp_path: Path) -> "object":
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
        return ClientTemplate().build(LaunchRequest(template="client"), _ctx(registry, tmp_path))


def _run_the_launch_command(spec, tmp_path: Path) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run the template's own command, with `npm` stubbed, from the spec's cwd.

    The launcher substitutes `{host}`/`{port}`; this does the same, so what runs
    is the command string the template built rather than a paraphrase of it.
    """
    require_commands("node", "bash")
    stub_bin = tmp_path / "stub-bin"
    stub_bin.mkdir(exist_ok=True)
    npm = stub_bin / "npm"
    npm.write_text(NPM_STUB, encoding="utf-8")
    npm.chmod(0o755)
    npm_log = tmp_path / "npm-ran"

    argv = [
        "127.0.0.1" if part == "{host}" else "5199" if part == "{port}" else part
        for part in spec.command
    ]
    env = dict(os.environ)
    env["PATH"] = f"{stub_bin}{os.pathsep}{env['PATH']}"
    env["NPM_LOG"] = str(npm_log)
    result = subprocess.run(
        argv, capture_output=True, text=True, env=env, cwd=str(spec.cwd), timeout=120
    )
    return result, npm_log


def test_the_client_command_checks_node_before_npm_ci_and_npm_run_dev(
    checkout: Path, registry: FileInstanceRegistry, tmp_path: Path
) -> None:
    """AC12a/AC12d: the checker runs first, by position, in the built command.

    Ordering only — the behaviour that a non-zero exit actually stops the
    command is the next two tests, because a command that runs the checker
    first and ignores its exit code would pass this one.
    """
    _client_with_the_real_checker(checkout, _range_the_running_node_satisfies())
    spec = _build_client_spec(checkout, registry, tmp_path)

    script = next(part for part in spec.command if "npm run dev" in part)
    checker = script.find("scripts/check-node-version.cjs")
    assert checker != -1, f"the client command runs no node preflight: {script!r}"
    assert "node scripts/check-node-version.cjs" in script, (
        f"the checker must be run by node, relative to client/ (the cwd): {script!r}"
    )
    assert checker < script.find("npm ci"), f"npm ci runs before the checker: {script!r}"
    assert checker < script.find("npm run dev"), f"vite starts before the checker: {script!r}"


def test_an_out_of_range_node_stops_the_client_command_before_npm(
    checkout: Path, registry: FileInstanceRegistry, tmp_path: Path
) -> None:
    """AC12a/AC12b/AC12d: a bad node costs neither an install nor a Vite start,
    and the checker's own two facts reach the log.

    Kills the mutants that keep the checker but discard its verdict — `node … ||
    true`, `node …;` with no test of the status, or a `&&` chain that only
    guards `npm run dev` and lets `npm ci` run first. Each of those still runs
    the checker first, so the ordering test above passes for all of them.
    """
    declared = _range_the_running_node_fails()
    _client_with_the_real_checker(checkout, declared)
    spec = _build_client_spec(checkout, registry, tmp_path)

    result, npm_log = _run_the_launch_command(spec, tmp_path)

    assert result.returncode != 0, (result.stdout, result.stderr)
    output = result.stdout + result.stderr
    # AC12b: the version found AND the range required, not a readiness timeout
    assert f"Node {_running_node_version()} is not supported" in output, output
    assert f'engines.node requires "{declared}"' in output, output
    # AC12a: before BOTH the install and the dev server
    assert not npm_log.exists(), f"npm ran under an out-of-range node: {npm_log.read_text()}"


def test_a_checker_exit_2_also_stops_the_client_command(
    checkout: Path, registry: FileInstanceRegistry, tmp_path: Path
) -> None:
    """AC12a: branch on non-zero, not on exit 1.

    An unreadable range is no evidence that "Vite dies on syntax and the process
    still exits 0" was avoided. Kills a guard written as `node …; [ $? -eq 1 ]
    && exit 1`, which passes the test above and falls straight through here.
    """
    _client_with_the_real_checker(checkout, None)
    spec = _build_client_spec(checkout, registry, tmp_path)

    result, npm_log = _run_the_launch_command(spec, tmp_path)

    assert result.returncode != 0, (result.stdout, result.stderr)
    assert "cannot check the Node version" in result.stdout + result.stderr
    assert not npm_log.exists(), f"exit 2 fell through to the launch: {npm_log.read_text()}"


def test_a_supported_node_leaves_the_client_launch_exactly_as_it_was(
    checkout: Path, registry: FileInstanceRegistry, tmp_path: Path
) -> None:
    """AC12 (and its out-of-scope pin): the guard goes in front, nothing else moves.

    Kills the mutant that refuses unconditionally or inverts the comparison —
    which would pass every assertion above. Also pins that `npm ci` still runs
    when `node_modules` is absent, and that `npm run dev` still receives
    `--host`, `--port` and `--strictPort`.
    """
    _client_with_the_real_checker(checkout, _range_the_running_node_satisfies())
    spec = _build_client_spec(checkout, registry, tmp_path)

    result, npm_log = _run_the_launch_command(spec, tmp_path)

    assert result.returncode == 0, (result.stdout, result.stderr)
    combined = result.stdout + result.stderr
    assert "is not supported" not in combined, combined
    assert "cannot check the Node version" not in combined, combined
    assert npm_log.exists(), "a supported node never reached npm"
    calls = npm_log.read_text(encoding="utf-8").splitlines()
    assert calls[0] == "ci", f"npm ci no longer runs when node_modules is absent: {calls}"
    assert calls[-1] == "run dev -- --host 127.0.0.1 --port 5199 --strictPort", calls


def test_local_instances_declares_no_node_version_of_its_own() -> None:
    """AC12c: the range is the checker's to read, never copied into Python.

    A second copy is how this class of bug spreads: the copy and the manifest
    drift, and the refusal starts naming a requirement nothing enforces. Static,
    because a copied range that happens to agree today is still the defect.
    """
    source = (
        OWN_CHECKOUT_ROOT / "server" / "loregarden" / "services" / "local_instances.py"
    ).read_text(encoding="utf-8")

    literals = re.findall(r"(?:\^|>=)\s*\d+(?:\.\d+)+|\b\d+\.\d+\.\d+\b", source)
    assert literals == [], f"local_instances.py carries its own node version: {literals}"
    assert "engines.node requires" not in source


def test_the_server_template_starts_no_node_and_so_gains_no_preflight(
    checkout: Path, main_db: Path, registry: FileInstanceRegistry, tmp_path: Path
) -> None:
    """AC12e: every other template is unchanged.

    `engines.node` constrains the client toolchain. A preflight copied onto the
    server template would make a Python-only instance refuse to start on a
    machine with no node at all.
    """
    with (
        patch.object(settings, "repo_root", checkout),
        patch.object(settings, "database_url", f"sqlite:///{main_db}"),
    ):
        spec = ServerTemplate().build(
            LaunchRequest(
                template="server",
                params={"worktree": str(checkout.resolve()), "database": DatabaseMode.FRESH},
            ),
            _ctx(registry, tmp_path),
        )

    joined = " ".join(spec.command)
    assert "check-node-version" not in joined, joined
    assert "npm" not in joined, joined
