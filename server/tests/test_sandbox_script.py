"""`scripts/sandbox.sh` leaves nothing behind when the snapshot fails.

The script redirects the CLI's stdout into `env.sh.tmp` and only then installs
its cleanup trap (`scripts/sandbox.sh:61-80`), so a failed snapshot left a
zero-byte `env.sh.tmp` and a retry needed manual cleanup — one of the three
defects this ticket names.

Exercised through real bash against a stub CLI rather than by reading the
script, because the thing under test is the ORDER of a redirect and a trap.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SANDBOX_SH = REPO_ROOT / "scripts" / "sandbox.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _fake_root(tmp_path: Path, *, cli_body: str) -> Path:
    """A throwaway checkout holding the real script and a stub CLI.

    `sandbox.sh` derives ROOT from its own dirname, so copying it is how the
    stub gets reached. Nothing here touches the live data/sandbox.
    """
    root = tmp_path / "checkout"
    (root / "scripts" / "lib").mkdir(parents=True)
    shutil.copy2(SANDBOX_SH, root / "scripts" / "sandbox.sh")

    (root / "scripts" / "lib" / "primary-checkout.sh").write_text(
        f"resolve_primary_checkout() {{ echo '{root}'; return 0; }}\n"
    )
    cli = root / "scripts" / "loregarden-cli.sh"
    cli.write_text("#!/usr/bin/env bash\n" + cli_body)
    cli.chmod(0o755)
    return root


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("LOREGARDEN_REPO_ROOT", None)
    # the script launches two servers after the snapshot; a bad port keeps the
    # successful path from binding anything, and the failing path never gets there
    env["SANDBOX_SERVER_PORT"] = "0"
    env["SANDBOX_CLIENT_PORT"] = "0"
    return subprocess.run(
        [shutil.which("bash"), str(root / "scripts" / "sandbox.sh"), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        cwd=str(root),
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
