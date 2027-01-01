"""`.lefthook/scripts/pytest-temp-reap.sh`: abandoned pytest temp roots are reaped.

server-tests.sh gives pytest a private `--basetemp`, so only its EXIT trap
removes the tree — and a trap does not run when the shell is killed. TMPDIR on
this machine is a small scratch volume, where one abandoned tree fails every
later suite with ENOSPC inside the seeded-database copy (lg-carry-product-3354).

The policy under test:

- a root stamped with a dead pid is removed;
- a root stamped with a live pid is a run in progress and is left alone;
- an unstamped root is left alone while it is recent, and removed once it is
  older than the staleness window;
- a file that merely matches the name is not a root and is untouched.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from _pytest.pathlib import get_lock_path
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.test_scratch_prefix_completeness import (
    production_scratch_prefixes,
    reaper_registry_text,
    unreachable_prefixes,
)

REAPER = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "pytest-temp-reap.sh"


def _reap(tmp_root: Path, stale_minutes: int = 30) -> subprocess.CompletedProcess[str]:
    script = f'source "{REAPER}"; reap_pytest_temp_roots "{tmp_root}"'
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "LOREGARDEN_PYTEST_TEMP_STALE_MINUTES": str(stale_minutes)},
    )


def _root(tmp_root: Path, name: str, *, owner: int | None = None) -> Path:
    root = tmp_root / f"loregarden-pytest-{name}"
    (root / "pytest").mkdir(parents=True)
    (root / "pytest" / "big.db").write_bytes(b"x" * 4096)
    if owner is not None:
        (root / "owner.pid").write_text(f"{owner}\n")
    return root


def test_a_root_whose_owner_is_dead_is_removed(tmp_path: Path) -> None:
    dead = subprocess.Popen(["true"])
    dead.wait()
    root = _root(tmp_path, "dead", owner=dead.pid)

    result = _reap(tmp_path)

    assert result.returncode == 0, result.stderr
    assert not root.exists()
    assert "reaped 1 abandoned pytest temp root" in result.stdout


def test_a_root_whose_owner_is_alive_is_left_alone(tmp_path: Path) -> None:
    root = _root(tmp_path, "live", owner=os.getpid())

    result = _reap(tmp_path)

    assert result.returncode == 0, result.stderr
    assert (root / "pytest" / "big.db").exists()
    assert "reaped" not in result.stdout


def test_an_unstamped_root_is_kept_while_recent_and_reaped_once_stale(tmp_path: Path) -> None:
    root = _root(tmp_path, "unstamped")

    kept = _reap(tmp_path, stale_minutes=30)
    assert kept.returncode == 0, kept.stderr
    assert root.exists(), "a root with no stamp may belong to a run that has not stamped yet"

    an_hour_ago = time.time() - 3600
    os.utime(root, (an_hour_ago, an_hour_ago))
    reaped = _reap(tmp_path, stale_minutes=30)
    assert reaped.returncode == 0, reaped.stderr
    assert not root.exists()


def test_a_file_matching_the_name_is_not_a_root(tmp_path: Path) -> None:
    decoy = tmp_path / "loregarden-pytest-notadir"
    decoy.write_text("not a run temp root")
    an_hour_ago = time.time() - 3600
    os.utime(decoy, (an_hour_ago, an_hour_ago))

    result = _reap(tmp_path)

    assert result.returncode == 0, result.stderr
    assert decoy.exists()


def _reap_all(tmp_root: Path, stale_minutes: int = 30) -> subprocess.CompletedProcess[str]:
    script = f'source "{REAPER}"; reap_scratch_temps "{tmp_root}"'
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "LOREGARDEN_PYTEST_TEMP_STALE_MINUTES": str(stale_minutes)},
    )


def _default_basetemp(tmp_root: Path, number: int, *, age_seconds: float = 3600) -> Path:
    root = tmp_root / "pytest-of-someone" / f"pytest-{number}"
    (root / "test_one0").mkdir(parents=True)
    (root / "test_one0" / "big.db").write_bytes(b"x" * 4096)
    when = time.time() - age_seconds
    os.utime(root, (when, when))
    return root


def test_a_finished_default_basetemp_is_reaped(tmp_path: Path) -> None:
    """What actually filled the volume: pytest's own basetemps, pruned only to three."""
    root = _default_basetemp(tmp_path, 1057)

    result = _reap_all(tmp_path)

    assert result.returncode == 0, result.stderr
    assert not root.exists()
    assert "reaped 1 finished pytest basetemp" in result.stdout


def test_every_live_runs_basetemp_is_left_alone_and_a_dead_ones_is_not(tmp_path: Path) -> None:
    """Several runs share the parent; `pytest-current` names only the newest."""
    older, newer, dead = (_default_basetemp(tmp_path, number) for number in (7, 8, 9))
    ended = subprocess.Popen(["true"])
    ended.wait()
    for root, owner in ((older, os.getpid()), (newer, os.getpid()), (dead, ended.pid)):
        get_lock_path(root).write_text(str(owner))
        os.utime(root, (0, 0))
    (tmp_path / "pytest-of-someone" / "pytest-current").symlink_to(newer)

    assert _reap_all(tmp_path).returncode == 0

    assert (older / "test_one0" / "big.db").exists(), "an older run still in progress"
    assert (newer / "test_one0" / "big.db").exists()
    assert not dead.exists()


def test_a_recent_default_basetemp_is_kept(tmp_path: Path) -> None:
    root = _default_basetemp(tmp_path, 1060, age_seconds=0)

    result = _reap_all(tmp_path)

    assert result.returncode == 0, result.stderr
    assert root.exists(), "a basetemp younger than the window may still be written"


def test_a_stale_jest_transform_cache_is_dropped_and_a_fresh_one_is_kept(tmp_path: Path) -> None:
    jest = tmp_path / "jest_dx"
    stale = jest / "jest-transform-cache-aaaa"
    fresh = jest / "jest-transform-cache-bbbb"
    for cache in (stale, fresh):
        cache.mkdir(parents=True)
        (cache / "chunk").write_bytes(b"y" * 4096)
    two_days_ago = time.time() - 2 * 24 * 3600
    os.utime(stale, (two_days_ago, two_days_ago))

    result = _reap_all(tmp_path)

    assert result.returncode == 0, result.stderr
    assert not stale.exists()
    assert fresh.exists()
    assert "reaped 1 stale jest transform cache" in result.stdout


def test_every_production_scratch_prefix_is_reaped() -> None:
    """AC2 prevention: a new production prefix the registry cannot reach fails here.

    Spec ce3454a6 names this test. The census is production creators, not a
    live TMPDIR walk and not server/tests fixtures.
    """
    missing = unreachable_prefixes(production_scratch_prefixes(), reaper_registry_text())
    assert missing == [], (
        "reaper registry cannot reach production scratch prefix(es): " + ", ".join(missing)
    )
