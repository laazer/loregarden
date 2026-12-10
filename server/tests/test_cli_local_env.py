"""`scripts/loregarden-cli.sh` loads the same `.env` overrides the dev server does.

A run the CLI starts (`mcp call loregarden_start_orchestration`) is spawned by the
CLI's own process, which takes its permission mode from its environment. Without
the operator's `.env`, those runs used `--permission-mode default` while the
server's own runs bypassed, and every unlisted Bash call waited on the inbox.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

SCRIPTS = OWN_CHECKOUT_ROOT / "scripts"

_PROBED = ("LOREGARDEN_ALLOW_PERMISSION_BYPASS", "LOREGARDEN_GH_USER")


@pytest.fixture
def stub_uv(tmp_path: Path) -> Path:
    """A `uv` that records the variables it was started with, in place of the CLI."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "uv"
    lines = "".join(f'printf "%s\\n" "${{{name}-unset}}"\n' for name in _PROBED)
    stub.write_text(f'#!/bin/sh\n{{\n{lines}}} > "$STUB_OUT"\n')
    stub.chmod(0o755)
    return bin_dir


def _run_cli(tmp_path: Path, stub_uv: Path, root: Path) -> list[str]:
    out = tmp_path / "out"
    env = {key: value for key, value in os.environ.items() if not key.startswith("LOREGARDEN_")}
    env.update(
        {
            "PATH": f"{stub_uv}:{env['PATH']}",
            "STUB_OUT": str(out),
            "LOREGARDEN_REPO_ROOT": str(root),
        }
    )
    subprocess.run(
        ["bash", str(SCRIPTS / "loregarden-cli.sh"), "mcp", "list"],
        env=env,
        check=True,
        timeout=60,
    )
    return out.read_text().splitlines()


def test_the_cli_exports_the_roots_local_overrides(tmp_path, stub_uv):
    root = tmp_path / "primary"
    root.mkdir()
    (root / ".env").write_text("LOREGARDEN_ALLOW_PERMISSION_BYPASS=1\nLOREGARDEN_GH_USER=someone\n")

    assert _run_cli(tmp_path, stub_uv, root) == ["1", "someone"]


def test_a_root_with_no_env_file_changes_nothing(tmp_path, stub_uv):
    root = tmp_path / "primary"
    root.mkdir()

    assert _run_cli(tmp_path, stub_uv, root) == ["unset", "unset"]


def test_the_dev_server_and_the_cli_load_overrides_through_one_helper():
    """Two copies of the loading drifted once: only the server's runs bypassed."""
    for script in ("dev-server.sh", "loregarden-cli.sh"):
        text = (SCRIPTS / script).read_text()
        assert 'source "$ROOT/scripts/lib/local-env.sh"' in text, script
        assert "load_local_env " in text, script
        assert 'source "$ROOT/.env"' not in text, script
