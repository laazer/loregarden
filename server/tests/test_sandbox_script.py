"""`scripts/sandbox.sh` leaves nothing behind when the snapshot fails.

The script redirects the CLI's stdout into `env.sh.tmp` and only then installs
its cleanup trap (`scripts/sandbox.sh:61-80`), so a failed snapshot left a
zero-byte `env.sh.tmp` and a retry needed manual cleanup — one of the three
defects this ticket names.

It also covers the node preflight (lg-carry-product-1383): the script launched
`./node_modules/.bin/vite` under whatever `node` came first on PATH, so an old
one died on `??=` with a syntax error naming neither Node nor the version
needed.

Exercised through real bash against a stub CLI rather than by reading the
script, because the things under test are the ORDER of a redirect and a trap,
and the ORDER of a refusal and a 2.5 GB snapshot copy.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from tests import toolchain
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.toolchain import require_commands

# The four below are files THIS BRANCH changed, so they are resolved from
# OWN_CHECKOUT_ROOT rather than REPO_ROOT: REPO_ROOT honours
# LOREGARDEN_REPO_ROOT, and the pre-gate criteria check inherits that
# variable naming the PRIMARY checkout while cwd is the ticket worktree.
# Through the override the harness would copy the primary's unguarded
# scripts/sandbox.sh, and the refusal these tests assert could never
# appear. See tests/repo_paths.py, which names this trap.
SANDBOX_SH = OWN_CHECKOUT_ROOT / "scripts" / "sandbox.sh"
DEV_CLIENT_SH = OWN_CHECKOUT_ROOT / "scripts" / "dev-client.sh"
CHECK_NODE_VERSION = OWN_CHECKOUT_ROOT / "client" / "scripts" / "check-node-version.cjs"

#: The range the repository itself declares; the harness's default, so a test
#: that says nothing about node runs against the real requirement (AC10).
REPO_ENGINES_NODE: str = json.loads((OWN_CHECKOUT_ROOT / "client" / "package.json").read_text())[
    "engines"
]["node"]

#: AC1, verbatim: `scripts/dev-client.sh`'s own line with the label changed.
NO_NODE_LINE = (
    "sandbox: node not found — install a Node matching client/package.json "
    "engines.node (`nvm use` in the repo root reads .nvmrc)"
)
#: AC2/AC3: the only part of the refusal the script itself contributes.
FIX_CLAUSE = " — run `nvm use` in the repo root (reads .nvmrc), or install a supported Node"

#: Externals `sandbox.sh` reaches before the node check — everything else it
#: uses up to that point (`cd`, `pwd`, `echo`, `command -v`) is a bash builtin.
#: AC8 builds its PATH from where these resolve, not from a hardcoded prefix.
COMMANDS_BEFORE_THE_CHECK = ("dirname",)

#: A stub CLI that records having run, so "nothing else runs" is observable
#: rather than inferred from the absence of output (AC5c).
CLI_LEAVES_A_MARKER = 'touch "$(dirname "$0")/../cli-ran"\n'

# bash is an optional host tool: the fixture skips and records a could-not-run,
# which LOREGARDEN_EXPECT_OPTIONAL_TOOLS=1 turns into exit 69 (tests/toolchain.py).
pytestmark = pytest.mark.usefixtures("needs_bash")


@pytest.fixture(autouse=True)
def _needs_node() -> None:
    """Every test here now runs the real checker as a subprocess.

    `require_commands` FAILS with the fix rather than skipping: a skip on
    `shutil.which("node")` is rejected by name by `test_no_toolchain_skips.py`,
    because a suite that reports "skipped" says nothing about lost coverage.
    """
    require_commands("node")


def _running_node_version() -> str:
    """`process.version` of the node the script will find, e.g. `v26.4.0`.

    Read from node itself, so the AC2 oracle is the version actually used and
    not a literal that rots on the next upgrade.
    """
    return subprocess.run(
        [shutil.which("node"), "-p", "process.version"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()


def _range_the_running_node_fails() -> str:
    """A declared `engines.node` the running node cannot satisfy.

    AC8's example is `^14.17.0`; on a host that really runs Node 14 that would
    pass, so the fallback is derived from the running major. The out-of-range
    condition comes from the DECLARED RANGE, never from a stub `node` on PATH:
    a stub that printed the refusal itself would prove only the stub.
    """
    major = int(_running_node_version().lstrip("v").split(".")[0])
    return "^14.17.0" if major != 14 else f"^{major + 1}.0.0"


def _path_without_node() -> str:
    """A PATH holding what the script needs before the check, and no node.

    Derived at runtime: the directories `COMMANDS_BEFORE_THE_CHECK` resolve to,
    minus every directory where node is findable. Hardcoding `/usr/bin:/bin`
    would assert this host's layout instead of the script's behaviour.
    """
    directories: list[str] = []
    for name in COMMANDS_BEFORE_THE_CHECK:
        resolved = shutil.which(name)
        assert resolved is not None, f"this test needs {name} on PATH"
        directory = str(Path(resolved).parent)
        if directory not in directories:
            directories.append(directory)
    kept = [d for d in directories if shutil.which("node", path=d) is None]
    assert kept, f"every directory holding {COMMANDS_BEFORE_THE_CHECK} also holds a node"
    return os.pathsep.join(kept)


def _fake_root(
    tmp_path: Path,
    *,
    cli_body: str,
    engines_node: str | None = REPO_ENGINES_NODE,
) -> Path:
    """A throwaway checkout holding the real script, a stub CLI and a client.

    `sandbox.sh` derives ROOT from its own dirname, so copying it is how the
    stub gets reached. Nothing here touches the live data/sandbox.

    The client half is the REAL `check-node-version.cjs` (so the checker under
    test is the one that ships) beside a `client/package.json` whose
    `engines.node` defaults to the repository's own range and is overridable
    per test. `engines_node=None` omits the key, which is how the checker's
    exit 2 is reached without a seam in production code.
    """
    root = tmp_path / "checkout"
    (root / "scripts" / "lib").mkdir(parents=True)
    shutil.copy2(SANDBOX_SH, root / "scripts" / "sandbox.sh")

    (root / "client" / "scripts").mkdir(parents=True)
    shutil.copy2(CHECK_NODE_VERSION, root / "client" / "scripts" / "check-node-version.cjs")
    manifest: dict[str, object] = {"name": "client", "private": True}
    if engines_node is not None:
        manifest["engines"] = {"node": engines_node}
    (root / "client" / "package.json").write_text(json.dumps(manifest) + "\n")

    (root / "scripts" / "lib" / "primary-checkout.sh").write_text(
        f"resolve_primary_checkout() {{ echo '{root}'; return 0; }}\n"
    )
    cli = root / "scripts" / "loregarden-cli.sh"
    cli.write_text("#!/usr/bin/env bash\n" + cli_body)
    cli.chmod(0o755)
    return root


def _run(
    root: Path,
    *args: str,
    cwd: Path | None = None,
    path: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("LOREGARDEN_REPO_ROOT", None)
    # the script launches two servers after the snapshot; a bad port keeps the
    # successful path from binding anything, and the failing path never gets there
    env["SANDBOX_SERVER_PORT"] = "0"
    env["SANDBOX_CLIENT_PORT"] = "0"
    if path is not None:
        env["PATH"] = path
    return subprocess.run(
        # An absolute path: these cases scrub PATH to prove the script's own
        # refusals, and the interpreter must survive that.
        [toolchain.optional_command_path("bash"), str(root / "scripts" / "sandbox.sh"), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        cwd=str(cwd if cwd is not None else root),
    )


def test_a_failed_snapshot_leaves_no_env_sh_tmp(tmp_path):
    """AC6: the cleanup trap must be installed above the redirect that creates
    the file, so a failure costs no leftovers."""
    root = _fake_root(
        tmp_path,
        cli_body='echo "SandboxSnapshotError: sandbox: memory: FAILED" >&2\nexit 1\n',
    )

    result = _run(root)

    assert result.returncode != 0, result.stdout
    snap = root / "data" / "sandbox"
    assert not (snap / "env.sh.tmp").exists(), "a zero-byte env.sh.tmp survived the failure"
    assert not (snap / "env.sh").exists(), "a failed snapshot must not publish an env"
    assert "FAILED" in result.stderr, "the CLI's own stderr still reaches the operator"


def test_a_failed_snapshot_does_not_clobber_a_reusable_env(tmp_path):
    """A mutant that `mv`s unconditionally, or that redirects straight into
    `env.sh`, destroys the env `task sandbox -- --keep` reuses — turning a
    recoverable failure into a second 4-minute copy."""
    root = _fake_root(tmp_path, cli_body='echo "# half a line"\nexit 1\n')
    snap = root / "data" / "sandbox"
    snap.mkdir(parents=True)
    (snap / "env.sh").write_text("# previous good snapshot\nexport LOREGARDEN_SANDBOX=1\n")

    result = _run(root)

    assert result.returncode != 0
    assert not (snap / "env.sh.tmp").exists()
    assert (snap / "env.sh").read_text().startswith("# previous good snapshot")


def test_the_summary_comment_is_the_line_the_wrapper_echoes(tmp_path):
    """AC11: `head -1 "$ENV_FILE"` is all the operator sees, so the degradation
    has to be on that line. This proves the wrapper still echoes it."""
    summary = "# snapshot in data/sandbox; memory graphs: 4 copied, 1 unreadable (blobert)"
    root = _fake_root(
        tmp_path,
        cli_body=(
            f"echo '{summary}'\n"
            'echo "export LOREGARDEN_SANDBOX=1"\n'
            "echo \"export LOREGARDEN_DATABASE_URL='sqlite:///x.db'\"\n"
            # sourced by the script, so this stops it before it launches servers
            "echo 'exit 0'\n"
            "exit 0\n"
        ),
    )

    result = _run(root)

    assert summary in result.stdout, result.stdout + result.stderr
    assert not (root / "data" / "sandbox" / "env.sh.tmp").exists()
    assert (root / "data" / "sandbox" / "env.sh").read_text().splitlines()[0] == summary


# --------------------------------------------------------------------------- #
# The node preflight (lg-carry-product-1383)
# --------------------------------------------------------------------------- #


def test_no_node_on_path_is_refused_with_the_dev_client_line(tmp_path):
    """AC1/AC8: with no node reachable, exactly `NO_NODE_LINE` on stderr, exit 1.

    The PATH is derived (see `_path_without_node`), so this asserts the script's
    behaviour rather than this host's `/usr/bin` contents.
    """
    root = _fake_root(tmp_path, cli_body=CLI_LEAVES_A_MARKER + "exit 1\n")

    result = _run(root, path=_path_without_node())

    assert result.returncode == 1, (result.returncode, result.stdout, result.stderr)
    # AC11: one \n-terminated line, and no second line.
    assert result.stderr == NO_NODE_LINE + "\n", repr(result.stderr)
    assert NO_NODE_LINE not in result.stdout, "the refusal belongs on stderr"
    assert not (root / "data" / "sandbox").exists()
    assert not (root / "cli-ran").exists(), "the snapshot CLI ran before the refusal"


def test_the_no_node_line_is_the_one_dev_client_already_prints(tmp_path):
    """AC1: the two launchers must never describe the same machine differently.

    Pinning only the literal would let `scripts/dev-client.sh` drift away from
    it silently — which is the shape of the bug this ticket fixes (one launcher
    grew the check, the other did not).
    """
    match = re.search(r'echo "(dev-client: node not found[^"]*)"', DEV_CLIENT_SH.read_text())
    assert match is not None, "scripts/dev-client.sh no longer prints a node-not-found line"
    # the shell source escapes its backticks; the terminal sees them plain
    dev_client_line = match.group(1).replace("\\`", "`")

    assert dev_client_line.replace("dev-client:", "sandbox:", 1) == NO_NODE_LINE


def test_an_out_of_range_node_is_refused_naming_the_version_and_the_range(tmp_path):
    """AC2/AC7: `sandbox: ` + the checker's own output + the fix clause, exit 1.

    The out-of-range condition is produced by the fake checkout's DECLARED
    range, so the oracle is the real checker running under the real node — not
    a stub `node` that would print the refusal itself.
    """
    declared = _range_the_running_node_fails()
    root = _fake_root(
        tmp_path,
        cli_body=CLI_LEAVES_A_MARKER + "exit 1\n",
        engines_node=declared,
    )
    expected = (
        f"sandbox: Node {_running_node_version()} is not supported; "
        f'client/package.json engines.node requires "{declared}"' + FIX_CLAUSE
    )

    result = _run(root)

    assert result.returncode == 1, (result.returncode, result.stdout, result.stderr)
    # byte-for-byte: the script must not reformat, truncate, re-quote or
    # re-order the checker's text, and must add no second line (AC2, AC11)
    assert result.stderr == expected + "\n", repr(result.stderr)
    assert "is not supported" not in result.stdout, "the refusal belongs on stderr"
    assert not (root / "data" / "sandbox").exists()
    assert not (root / "cli-ran").exists()


def test_a_checker_exit_2_refuses_identically(tmp_path):
    """AC3/AC9: an unreadable range is no evidence the bad state was avoided.

    Kills the `|| true` / `if [[ $? -eq 1 ]]` mutant, which falls through to the
    launch on exit 2 — exactly the "Vite dies on syntax and the process still
    exits 0" state the check exists to prevent.
    """
    root = _fake_root(
        tmp_path,
        cli_body=CLI_LEAVES_A_MARKER + "exit 1\n",
        engines_node=None,
    )

    result = _run(root)

    assert result.returncode == 1, (result.returncode, result.stdout, result.stderr)
    assert result.stderr.startswith("sandbox: cannot check the Node version:"), repr(result.stderr)
    assert result.stderr == result.stderr.rstrip("\n") + "\n"
    assert result.stderr.rstrip("\n").endswith(FIX_CLAUSE), repr(result.stderr)
    assert len(result.stderr.splitlines()) == 1, repr(result.stderr)
    assert not (root / "data" / "sandbox").exists()
    assert not (root / "cli-ran").exists(), "exit 2 fell through to the launch"


def test_an_unknown_argument_still_beats_the_node_refusal(tmp_path):
    """AC5a/AC5b: an operator's typo is named before their toolchain.

    With no node reachable at all, `--bogus` must still exit 2 with the
    argument error. Kills a mutant that puts the check above the argument loop
    (the inherited wording's "upstream of the argument loop", corrected by the
    spec stage) and the one that exits 2 for a bad node.
    """
    root = _fake_root(tmp_path, cli_body=CLI_LEAVES_A_MARKER + "exit 1\n")

    result = _run(root, "--bogus", path=_path_without_node())

    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    assert result.stderr == "sandbox: unknown argument --bogus (--seeded, --keep)\n"


def test_the_checker_is_found_from_a_cwd_that_is_not_the_checkout(tmp_path):
    """AC4b: the checker is invoked by absolute path, `$ROOT/client/...`.

    At the insertion point the cwd is still wherever the operator ran
    `task sandbox` from (the script's own `cd "$ROOT/client"` is far below), so
    a relative `client/scripts/check-node-version.cjs` works only by accident
    when the harness happens to run from the checkout. Running from elsewhere
    kills that mutant: a relative path would make the checker unreadable and
    the refusal would stop naming the range.
    """
    declared = _range_the_running_node_fails()
    root = _fake_root(
        tmp_path,
        cli_body=CLI_LEAVES_A_MARKER + "exit 1\n",
        engines_node=declared,
    )
    elsewhere = tmp_path / "wherever-the-operator-was"
    elsewhere.mkdir()
    expected = (
        f"sandbox: Node {_running_node_version()} is not supported; "
        f'client/package.json engines.node requires "{declared}"' + FIX_CLAUSE
    )

    result = _run(root, cwd=elsewhere)

    assert result.returncode == 1, (result.returncode, result.stdout, result.stderr)
    assert result.stderr == expected + "\n", repr(result.stderr)


def test_a_supported_node_prints_nothing_and_the_script_carries_on(tmp_path):
    """AC6: under a node inside the range the check is invisible.

    Kills the mutant that refuses unconditionally (or that inverts the
    comparison): the stub CLI must be reached, and nothing about node may reach
    either stream.
    """
    root = _fake_root(
        tmp_path,
        cli_body=(
            CLI_LEAVES_A_MARKER + "echo '# snapshot in data/sandbox'\n"
            'echo "export LOREGARDEN_SANDBOX=1"\n'
            # sourced by the script, so this stops it before it launches servers
            "echo 'exit 0'\n"
            "exit 0\n"
        ),
    )

    result = _run(root)

    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert (root / "cli-ran").exists(), "the snapshot never ran under a supported node"
    combined = result.stdout + result.stderr
    assert "not supported" not in combined, combined
    assert "node not found" not in combined, combined
    assert "cannot check the Node version" not in combined, combined


def test_the_script_declares_no_node_version_of_its_own():
    """AC4a: the requirement is read from `client/package.json`, never copied.

    A second copy of the range is how this class of bug spreads: the copy and
    the manifest drift, and the refusal starts naming a requirement nothing
    enforces. Static, because a copied range that happens to agree today is
    still the defect.
    """
    text = SANDBOX_SH.read_text()

    for needle in ("20.19", "22.13", "24.0", "engines.node requires"):
        assert needle not in text, f"scripts/sandbox.sh carries its own {needle!r}"
    comparators = re.findall(r"(?:\^|>=)\s*\d+(?:\.\d+)+", text)
    assert comparators == [], f"scripts/sandbox.sh carries a version comparator: {comparators}"


def test_the_refusals_each_end_in_a_runnable_command():
    """AC11: the operator's question ends in something they can type.

    A refusal that only describes the problem leaves them where they started.
    """
    assert NO_NODE_LINE.endswith("(`nvm use` in the repo root reads .nvmrc)")
    assert FIX_CLAUSE.endswith("or install a supported Node")
    assert "`nvm use`" in FIX_CLAUSE
    # AC11's measured volume, against the live range
    assert len(NO_NODE_LINE) == 124, len(NO_NODE_LINE)


def test_the_out_of_range_refusal_is_the_length_the_spec_measured():
    """AC11: the 194-character figure, and why it must not be shortened.

    The wording is pinned verbatim by AC2, so the volume is a consequence of it
    rather than a budget to hit — 194 characters cannot wrap into the two visual
    lines the inherited criterion claimed. Recorded as a test so that a later
    "let's trim this message" edit has to argue with the criterion rather than
    with nobody. Composed for Node 14.21.3, the version the bug was observed
    under, against the range the repository declares today.
    """
    line = (
        "sandbox: Node v14.21.3 is not supported; "
        f'client/package.json engines.node requires "{REPO_ENGINES_NODE}"' + FIX_CLAUSE
    )

    assert len(line) == 194, len(line)
    assert -(-len(line) // 80) == 3, "no longer three visual lines at 80 columns"
