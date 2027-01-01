#!/usr/bin/env python3
"""Reap abandoned scratch temps this repository creates.

One registry names every production family. Hooks, reap-pytest-temps.sh, and
scratch_space_invariant.abandoned_roots share it. Other workspaces' names
(blobert, playwright, lore-eden) are not listed, so they stay.

    scratch_reaper.py reap <temp-dir>
    scratch_reaper.py pytest-roots <temp-dir>
    scratch_reaper.py default-basetemps <temp-dir>
    scratch_reaper.py jest-caches <temp-dir>
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

try:
    import fcntl
except ImportError:  # silent-ok: Windows has no flock; owner and age still apply
    fcntl = None

OWNER_FILE = ".loregarden-owner.json"
HELD_MARKER = ".loregarden-held"
TREE_NAME = "tree"
DAY = 24 * 3600
LEGACY_HOLDER_AGE_SECONDS = DAY
PYTEST_STALE_MINUTES = 30
JEST_CACHE_STALE_MINUTES = 1440


class ReapMode(str, Enum):
    """Public entry points retained for the hook wrappers."""

    REAP = "reap"
    PYTEST_ROOTS = "pytest-roots"
    DEFAULT_BASETEMPS = "default-basetemps"
    JEST_CACHES = "jest-caches"


REAP_MODES = tuple(mode.value for mode in ReapMode)


class FamilyPolicy(str, Enum):
    NEVER = "never"
    PYTEST = "pytest"
    DEFAULT_PYTEST = "default_pytest"
    JEST = "jest"
    HOLDER = "holder"
    AGE = "age"


@dataclass(frozen=True)
class Family:
    prefix: str
    policy: FamilyPolicy
    files: bool = False


# Production prefixes. Completeness scans creators; this list is the matcher.
FAMILIES: tuple[Family, ...] = (
    Family("loregarden-native-git-", FamilyPolicy.NEVER),
    Family("loregarden-stage-report-stop-hook", FamilyPolicy.NEVER),
    Family("loregarden-push-locks", FamilyPolicy.NEVER),
    Family("loregarden-push-", FamilyPolicy.NEVER, files=True),
    Family("loregarden-pytest-", FamilyPolicy.PYTEST),
    Family("pytest-of-", FamilyPolicy.DEFAULT_PYTEST),
    Family("jest-transform-cache-", FamilyPolicy.JEST),
    Family("haste-map-", FamilyPolicy.JEST, files=True),
    Family("perf-cache-", FamilyPolicy.JEST, files=True),
    Family("loregarden-land-verify-", FamilyPolicy.HOLDER),
    Family("loregarden-merge-checks-", FamilyPolicy.HOLDER),
    Family("loregarden-integration-merge-", FamilyPolicy.HOLDER),
    Family("loregarden-change-", FamilyPolicy.HOLDER),
    Family("loregarden-gate-dry-run-", FamilyPolicy.HOLDER),
    Family("loregarden-run-", FamilyPolicy.AGE),
    Family("loregarden-handoff-", FamilyPolicy.AGE),
    Family("loregarden-jest-", FamilyPolicy.AGE),
    Family("loregarden-triage-", FamilyPolicy.AGE),
    Family("loregarden-studio-generate-", FamilyPolicy.AGE),
    Family("loregarden-area-mapper-", FamilyPolicy.AGE),
    Family("loregarden-ticket-split-", FamilyPolicy.AGE),
    Family("loregarden-initiative-grouper-", FamilyPolicy.AGE),
    Family("loregarden-initiative-planner-", FamilyPolicy.AGE),
    Family("loregarden-card-correction-", FamilyPolicy.AGE),
    Family("loregarden-btw-", FamilyPolicy.AGE),
    Family("loregarden-branch-triage-", FamilyPolicy.AGE),
    Family("loregarden-baxter-chat-", FamilyPolicy.AGE),
    Family("loregarden-gate-snapshot-", FamilyPolicy.AGE),
    Family("loregarden-mutmut-", FamilyPolicy.AGE),
    Family("loregarden-mutation-", FamilyPolicy.AGE),
    Family("loregarden-ts-org-catalog-", FamilyPolicy.AGE, files=True),
    Family("lg-progress-", FamilyPolicy.AGE),
    Family("lg-capacity-", FamilyPolicy.AGE, files=True),
    Family("lg-named-tests-pyc-", FamilyPolicy.AGE),
    Family("review-capture-", FamilyPolicy.AGE),
    Family("py-clone-", FamilyPolicy.AGE),
    Family("criterion-jest-", FamilyPolicy.AGE),
    Family("stage-test-budget-", FamilyPolicy.AGE),
    Family("node-compile-cache", FamilyPolicy.AGE),
)

_FAMILIES_BY_LENGTH = tuple(sorted(FAMILIES, key=lambda item: len(item.prefix), reverse=True))


def _stale_minutes(env_name: str, default: int) -> int:
    raw = os.environ.get(env_name, str(default))
    if raw.isdigit():
        return int(raw)
    return default


def pytest_stale_seconds() -> int:
    return _stale_minutes("LOREGARDEN_PYTEST_TEMP_STALE_MINUTES", PYTEST_STALE_MINUTES) * 60


def jest_stale_seconds() -> int:
    return _stale_minutes("LOREGARDEN_JEST_CACHE_STALE_MINUTES", JEST_CACHE_STALE_MINUTES) * 60


def match_family(name: str) -> Family | None:
    for family in _FAMILIES_BY_LENGTH:
        if family.prefix.endswith("-"):
            if name.startswith(family.prefix):
                return family
        elif name == family.prefix or name.startswith(family.prefix):
            return family
    return None


def _symlink(path: Path) -> bool:
    try:
        return path.is_symlink()
    except OSError as exc:
        print(f"scratch reaper: cannot tell whether {path} is a symlink: {exc}", file=sys.stderr)
        return True


def _real_dir(path: Path) -> bool:
    return (not _symlink(path)) and path.is_dir()


def _mtime(path: Path) -> float | None:
    try:
        return path.stat(follow_symlinks=False).st_mtime
    except OSError as exc:
        print(f"scratch reaper: cannot stat {path}: {exc}", file=sys.stderr)
        return None


def _older_than(path: Path, seconds: float, now: float) -> bool:
    stamped = _mtime(path)
    return stamped is not None and now - stamped > seconds


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:  # silent-ok: a gone pid is the answer, not a failure
        return False
    except PermissionError:  # alive, owned by another user
        return True
    except OSError as exc:
        print(
            f"scratch reaper: cannot tell whether pid {pid} is alive: {exc}",
            file=sys.stderr,
        )
        return True
    return True


def _pid_from_file(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:  # silent-ok: no stamp is the unstamped case
        return None
    except OSError as exc:
        print(f"scratch reaper: cannot read {path}: {exc}", file=sys.stderr)
        return None
    if not text.isdigit():
        return 0
    return int(text)


def _owner_pid(holder: Path) -> int | None:
    path = holder / OWNER_FILE
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:  # silent-ok: no owner file is the unowned case
        return None
    except (OSError, ValueError) as exc:
        print(f"scratch reaper: cannot read owner of {holder}: {exc}", file=sys.stderr)
        return -1
    try:
        pid_text = payload["claim_pid"]
    except (TypeError, KeyError):
        return 0
    text = str(pid_text)
    if text.isdigit():
        return int(text)
    return 0


def _lock_held(holder: Path) -> bool | None:
    """True held, False free, None when this holder never took a lock."""
    if not (holder / HELD_MARKER).exists():
        return None
    if fcntl is None:
        return None
    try:
        fd = os.open(holder, os.O_RDONLY)
    except FileNotFoundError:  # silent-ok: gone while judged
        return False
    except OSError as exc:
        print(f"scratch reaper: cannot open {holder} for its lock: {exc}", file=sys.stderr)
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:  # silent-ok: held lock is the live answer
        return True
    except OSError as exc:
        print(f"scratch reaper: cannot test the lock on {holder}: {exc}", file=sys.stderr)
        return True
    finally:
        os.close(fd)
    return False


def _pytest_live(root: Path, now: float, stale: int) -> bool:
    owner = _pid_from_file(root / "owner.pid")
    if owner is not None:
        return _alive(owner)
    return not _older_than(root, stale, now)


def _default_pytest_live(root: Path, parent: Path, now: float, stale: int) -> bool:
    lock = _pid_from_file(root / ".lock")
    if lock is not None and _alive(lock):
        return True
    current = parent / "current"
    try:
        if current.is_symlink() and Path(os.readlink(current)).name == root.name:
            return True
    except OSError as exc:
        print(f"scratch reaper: cannot read {current}: {exc}", file=sys.stderr)
        return True
    return not _older_than(root, stale, now)


def _holder_live(path: Path, now: float) -> bool:
    held = _lock_held(path)
    if held is True:
        return True
    if held is False:
        return False
    owner = _owner_pid(path)
    if owner == -1:
        return True
    if owner is not None:
        return _alive(owner)
    pid = _pid_from_file(path / "owner.pid")
    if pid is not None:
        return _alive(pid)
    return not _older_than(path, LEGACY_HOLDER_AGE_SECONDS, now)


def _age_live(path: Path, now: float, window: float) -> bool:
    owner = _owner_pid(path) if _real_dir(path) else None
    if owner == -1:
        return True
    if owner is not None and _alive(owner):
        return True
    if _real_dir(path):
        held = _lock_held(path)
        if held is True:
            return True
        pid = _pid_from_file(path / "owner.pid")
        if pid is not None and _alive(pid):
            return True
    return not _older_than(path, window, now)


def _family_live(path: Path, family: Family, now: float) -> bool:
    if _symlink(path):
        return True
    if family.policy == FamilyPolicy.NEVER:
        return True
    if family.policy == FamilyPolicy.PYTEST:
        return (not _real_dir(path)) or _pytest_live(path, now, pytest_stale_seconds())
    if family.policy == FamilyPolicy.HOLDER:
        return (not _real_dir(path)) or _holder_live(path, now)
    window = (
        jest_stale_seconds() if family.policy == FamilyPolicy.JEST else LEGACY_HOLDER_AGE_SECONDS
    )
    return _age_live(path, now, window)


def _iter_dir(path: Path) -> list[Path]:
    try:
        return list(path.iterdir())
    except OSError as exc:
        print(f"scratch reaper: cannot list {path}: {exc}", file=sys.stderr)
        return []


def _collect_pytest_of(parent: Path, now: float) -> list[Path]:
    found: list[Path] = []
    stale = pytest_stale_seconds()
    for child in _iter_dir(parent):
        if not child.name.startswith("pytest-") or child.name == "pytest-current":
            continue
        if not _real_dir(child):
            continue
        if child.name[7:].isdigit() and not _default_pytest_live(child, parent, now, stale):
            found.append(child)
    return found


def _collect_jest(cache_dir: Path, now: float) -> list[Path]:
    found: list[Path] = []
    for child in _iter_dir(cache_dir):
        family = match_family(child.name)
        if family is None or family.policy != FamilyPolicy.JEST:
            continue
        if _symlink(child):
            continue
        if family.files and child.is_dir():
            continue
        if not family.files and not _real_dir(child):
            continue
        if not _family_live(child, family, now):
            found.append(child)
    return found


def _abandoned_entry(entry: Path, now: float) -> list[Path]:
    name = entry.name
    if _symlink(entry):
        return []
    if name.startswith("jest_"):
        return _collect_jest(entry, now) if _real_dir(entry) else []
    family = match_family(name)
    if family is None:
        return []
    if family.policy == FamilyPolicy.DEFAULT_PYTEST:
        return _collect_pytest_of(entry, now) if _real_dir(entry) else []
    if family.files == _real_dir(entry):
        return []
    if _family_live(entry, family, now):
        return []
    return [entry]


def abandoned_roots(volume: str | Path, now: float) -> list[Path]:
    """Entries the reaper would remove on ``volume`` at ``now``."""
    root = Path(volume)
    if not root.is_dir():
        return []
    found: list[Path] = []
    for entry in _iter_dir(root):
        found.extend(_abandoned_entry(entry, now))
    return found


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    return subprocess.run(
        ["git", *args],  # py-git: allow - stdlib-only hook script
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _unregister_worktree(holder: Path) -> None:
    if _symlink(holder):
        return
    tree = holder / TREE_NAME
    if not _real_dir(tree):
        return
    try:
        tree_resolved = tree.resolve()
        holder_resolved = holder.resolve()
    except OSError as exc:
        print(f"scratch reaper: cannot resolve worktree {tree}: {exc}", file=sys.stderr)
        return
    if not tree_resolved.is_relative_to(holder_resolved):
        print(
            f"scratch reaper: skip unregister; {tree} resolves outside {holder}",
            file=sys.stderr,
        )
        return
    common = _git(["rev-parse", "--path-format=absolute", "--git-common-dir"], tree)
    if common.returncode != 0:
        return
    git_dir = Path(common.stdout.strip())
    removed = _git(
        ["--git-dir", str(git_dir), "worktree", "remove", "--force", str(tree)],
        git_dir,
    )
    if removed.returncode != 0:
        print(
            f"scratch reaper: WARNING: could not unregister worktree {tree}: "
            f"{(removed.stderr or removed.stdout).strip()}",
            file=sys.stderr,
        )


def _size_kb(path: Path) -> int:
    done = subprocess.run(
        ["du", "-sk", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0 or not done.stdout.strip():
        return 0
    first = done.stdout.split()[0]
    return int(first) if first.isdigit() else 0


def _remove_path(path: Path) -> bool:
    try:
        if _real_dir(path):
            _unregister_worktree(path)
            shutil.rmtree(path)
        elif _symlink(path):
            return False
        else:
            path.unlink()
    except OSError as exc:
        print(f"scratch reaper: WARNING: could not remove {path}: {exc}", file=sys.stderr)
        return False
    return not path.exists()


def _report(count: int, bytes_kb: int, noun: str, root: Path) -> None:
    if count:
        print(f"pre-push: reaped {count} {noun}, {bytes_kb // 1024} MiB, under {root}")


def _reap_paths(paths: list[Path], noun: str, root: Path) -> None:
    reaped = 0
    bytes_kb = 0
    for path in paths:
        size = _size_kb(path)
        if _remove_path(path):
            reaped += 1
            bytes_kb += size
    _report(reaped, bytes_kb, noun, root)


def reap(tmp_root: Path, *, mode: ReapMode = ReapMode.REAP) -> int:
    """Remove abandoned entries. Never fails the caller: return 0."""
    now = time.time()
    if mode == ReapMode.PYTEST_ROOTS:
        paths = [
            path
            for path in abandoned_roots(tmp_root, now)
            if path.parent == tmp_root and path.name.startswith("loregarden-pytest-")
        ]
        _reap_paths(paths, "abandoned pytest temp root(s)", tmp_root)
        return 0
    if mode == ReapMode.DEFAULT_BASETEMPS:
        paths = [
            path
            for path in abandoned_roots(tmp_root, now)
            if path.parent.name.startswith("pytest-of-")
        ]
        _reap_paths(paths, "finished pytest basetemp(s)", tmp_root)
        return 0
    if mode == ReapMode.JEST_CACHES:
        paths = [
            path
            for path in abandoned_roots(tmp_root, now)
            if path.parent.name.startswith("jest_")
            and path.name.startswith("jest-transform-cache-")
        ]
        _reap_paths(paths, "stale jest transform cache(s)", tmp_root)
        return 0
    abandoned = abandoned_roots(tmp_root, now)
    pytest_roots = [
        p for p in abandoned if p.parent == tmp_root and p.name.startswith("loregarden-pytest-")
    ]
    basetemps = [p for p in abandoned if p.parent.name.startswith("pytest-of-")]
    jest_caches = [
        p
        for p in abandoned
        if p.parent.name.startswith("jest_") and p.name.startswith("jest-transform-cache-")
    ]
    accounted = set(pytest_roots) | set(basetemps) | set(jest_caches)
    rest = [p for p in abandoned if p not in accounted]
    _reap_paths(pytest_roots, "abandoned pytest temp root(s)", tmp_root)
    _reap_paths(basetemps, "finished pytest basetemp(s)", tmp_root)
    _reap_paths(jest_caches, "stale jest transform cache(s)", tmp_root)
    _reap_paths(rest, "abandoned scratch temp(s)", tmp_root)
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in REAP_MODES:
        print(
            "usage: scratch_reaper.py reap|pytest-roots|default-basetemps|jest-caches <temp-dir>",
            file=sys.stderr,
        )
        return 2
    root = Path(argv[2] if len(argv) > 2 else os.environ.get("TMPDIR", "/tmp"))
    return reap(root, mode=ReapMode(argv[1]))


if __name__ == "__main__":
    sys.exit(main(sys.argv))
