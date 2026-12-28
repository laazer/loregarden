"""Where every running process is working. A leaf, so a branch move can ask it too."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def list_process_cwds() -> list[tuple[str, str, Path]] | None:
    """Every process's working directory, via lsof; None when lsof cannot answer.

    lsof exits 1 when it could not inspect *some* process, while still listing
    the rest, so the exit code alone does not decide: output decides.
    """
    try:
        proc = subprocess.run(
            ["lsof", "-a", "-d", "cwd", "-Fpcn"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("lsof could not list process working directories: %s", exc)
        return None
    if not proc.stdout.strip():
        logger.warning("lsof listed no processes (exit %s): %s", proc.returncode, proc.stderr)
        return None
    found: list[tuple[str, str, Path]] = []
    pid = command = ""
    for line in proc.stdout.splitlines():
        tag, value = line[:1], line[1:]
        if tag == "p":
            pid, command = value, ""
        elif tag == "c":
            command = value
        elif tag == "n" and value.startswith("/"):
            found.append((pid, command, Path(value)))
    return found
