"""Reaping the scratch TMPDIR covers every family this repository creates.

`reap_scratch_temps` today names pytest roots and jest transform caches only.
Live `/Volumes/lg-scratch/tmp` on 2026-12-31 still held `jest_dx/haste-map-*`
and `perf-cache-*` files, unowned `loregarden-land-verify-*` trees, and
`loregarden-run-*` prompt dirs. Other workspaces' names (`blobert_`,
`playwright_`, `lore-eden-`) share that volume and must stay.

Policies pinned here: a live owner, lock, or pid stays; an unowned
`loregarden-run-*` younger than 24h stays; never-delete shared dirs stay;
a worktree holder is unregistered before the directory goes.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from loregarden.services.land_verify_checkouts import (
    LAND_VERIFY_HOLDER_PREFIX,
    LEGACY_HOLDER_AGE_SECONDS,
)
from loregarden.services.temp_holders import HELD_MARKER, held_holder, make_holder
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.test_scratch_prefix_completeness import (
    FILE_FAMILIES,
    NEVER_DELETE,
    production_scratch_prefixes,
)
from tests.worktree_helpers import git, make_repo

REAPER = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "pytest-temp-reap.sh"
DAY = 24 * 3600

# Live TMPDIR names, 2026-12-31, hashes trimmed. haste-map and perf-cache are
# files; transform caches are directories. Suffix alphabet includes `_`.
LIVE_HASTE = (
    "haste-map-1e46570a2572b1b7a99938e9cc8280ab-"
    "666e1404e5f486c65be7f514e2b55dfd-3ccafb364efebfdce9b29dd7d4f3b4a3"
)
LIVE_PERF = "perf-cache-9c0b61f97c593da2ec86cde5587fe208-da39a3ee5e6b4b0d3255bfef95601890"
LIVE_RUN = "loregarden-run-v6w4_99q"
LIVE_LAND = "loregarden-land-verify-3_tx01ji"
NEAR_MISS_BLOBERT = "blobert_spot_pattern_bghbvz66.png"
NEAR_MISS_PLAYWRIGHT = "playwright_chromiumdev_profile-Qoun0e"
NEAR_MISS_EDEN = "lore-eden-stage-vb4kdp8f"
NEAR_MISS_DUP = "check-duplicate-code-gqympih7"
# Live TMPDIR, 2026-12-31: ts-org-catalog entries are json files, not dirs.
LIVE_TS_CATALOG = "loregarden-ts-org-catalog-a56f36abe91f76d8.json"
LIVE_CAPACITY = "lg-capacity-4242-started"
LIVE_CHANGE = "loregarden-change-loregarden-seededabcd12"
LIVE_CRITERION = "criterion-jest-iBBEtY"


def _reap(tmp_root: Path) -> subprocess.CompletedProcess[str]:
    script = f'source "{REAPER}"; reap_scratch_temps "{tmp_root}"'
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env=os.environ.copy(),
    )


def _age(path: Path, seconds: float) -> None:
    when = time.time() - seconds
    os.utime(path, (when, when))


def _file(path: Path, *, age: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"cache")
    _age(path, age)
    return path


def _dir(path: Path, *, age: float) -> Path:
    path.mkdir(parents=True)
    (path / "payload").write_text("x", encoding="utf-8")
    _age(path, age)
    return path


def test_aged_haste_map_and_perf_cache_files_are_reaped_and_fresh_ones_stay(
    tmp_path: Path,
) -> None:
    """AC1/AC5. Live jest_dx stores these as files; a dir-only matcher misses them."""
    jest = tmp_path / "jest_dx"
    stale_haste = _file(jest / LIVE_HASTE, age=2 * DAY)
    stale_perf = _file(jest / LIVE_PERF, age=2 * DAY)
    fresh_haste = _file(jest / "haste-map-fresh", age=60)
    other_user = _file(tmp_path / "jest_otheruser" / LIVE_HASTE, age=2 * DAY)

    result = _reap(tmp_path)

    assert result.returncode == 0, result.stderr
    assert not stale_haste.exists()
    assert not stale_perf.exists()
    assert not other_user.exists(), "completeness matches every jest_* cache dir, not only jest_dx"
    assert fresh_haste.exists()


def test_an_unowned_land_verify_tree_past_its_window_is_reaped(tmp_path: Path) -> None:
    """AC1/AC5. sweep_orphaned_holders skips a holder with no owner file."""
    abandoned = _dir(
        tmp_path / f"{LAND_VERIFY_HOLDER_PREFIX}3j6g1k7j", age=LEGACY_HOLDER_AGE_SECONDS + 60
    )
    young = _dir(tmp_path / f"{LAND_VERIFY_HOLDER_PREFIX}waiting1", age=2 * 3600)

    result = _reap(tmp_path)

    assert result.returncode == 0, result.stderr
    assert not abandoned.exists()
    assert young.exists(), "an unowned tree younger than 24h may still be waiting on capacity"


def test_a_live_owner_or_lock_keeps_its_land_verify_root(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    with held_holder(LAND_VERIFY_HOLDER_PREFIX) as live:
        (live / "tree").mkdir()
        _age(live, LEGACY_HOLDER_AGE_SECONDS + 60)
        owned = make_holder(LAND_VERIFY_HOLDER_PREFIX)
        _age(owned, LEGACY_HOLDER_AGE_SECONDS + 60)

        result = _reap(tmp_path)

        assert result.returncode == 0, result.stderr
        assert live.exists()
        assert (live / HELD_MARKER).exists()
        assert owned.exists(), "BREAK: age-only reap deletes a live owner"


def test_a_loregarden_run_tree_younger_than_24h_stays(tmp_path: Path) -> None:
    """BREAK: the 30-minute pytest window would delete a live agent prompt dir."""
    young = _dir(tmp_path / LIVE_RUN, age=2 * 3600)
    (young / "prompt.md").write_text("prompt\n", encoding="utf-8")
    stale = _dir(tmp_path / "loregarden-run-oldxxxx", age=LEGACY_HOLDER_AGE_SECONDS + 60)

    result = _reap(tmp_path)

    assert result.returncode == 0, result.stderr
    assert young.exists()
    assert (young / "prompt.md").exists()
    assert not stale.exists()


def test_other_workspaces_temps_and_unnamed_duplicate_code_stay(tmp_path: Path) -> None:
    """Near misses recorded on the live scratch TMPDIR; a catch-all sweep would take them."""
    blobert = _file(tmp_path / NEAR_MISS_BLOBERT, age=3 * DAY)
    playwright = _dir(tmp_path / NEAR_MISS_PLAYWRIGHT, age=3 * DAY)
    eden = _dir(tmp_path / NEAR_MISS_EDEN, age=3 * DAY)
    duplicate = _dir(tmp_path / NEAR_MISS_DUP, age=3 * DAY)

    result = _reap(tmp_path)

    assert result.returncode == 0, result.stderr
    assert blobert.exists()
    assert playwright.exists()
    assert eden.exists()
    assert duplicate.exists(), "check-duplicate-code has no production creator here"


def test_live_shared_dirs_are_never_age_deleted(tmp_path: Path) -> None:
    native = _dir(tmp_path / "loregarden-native-git-501", age=10 * DAY)
    hook = _dir(tmp_path / "loregarden-stage-report-stop-hook", age=10 * DAY)
    locks = _dir(tmp_path / "loregarden-push-locks", age=10 * DAY)

    result = _reap(tmp_path)

    assert result.returncode == 0, result.stderr
    assert native.exists()
    assert hook.exists()
    assert locks.exists()


def test_seeded_abandoned_families_are_gone_after_one_reap_and_a_live_owner_stays(
    tmp_path: Path, monkeypatch
) -> None:
    """AC5: one reap of a fake root holding the families the volume actually fills with."""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    haste = _file(tmp_path / "jest_dx" / LIVE_HASTE, age=2 * DAY)
    perf = _file(tmp_path / "jest_dx" / LIVE_PERF, age=2 * DAY)
    land = _dir(
        tmp_path / f"{LAND_VERIFY_HOLDER_PREFIX}1ltpkb1o", age=LEGACY_HOLDER_AGE_SECONDS + 60
    )
    with held_holder(LAND_VERIFY_HOLDER_PREFIX) as live:
        (live / "keep").write_text("live", encoding="utf-8")
        result = _reap(tmp_path)
        assert result.returncode == 0, result.stderr
        assert not haste.exists()
        assert not perf.exists()
        assert not land.exists()
        assert live.exists()
        assert (live / "keep").exists()


def _plant_family(root: Path, prefix: str, *, age: float) -> Path:
    if prefix == "pytest-of-":
        planted = root / "pytest-of-someone" / "pytest-99"
        return _aged_fixture_dir(planted, age)
    if prefix in {"haste-map-", "perf-cache-", "jest-transform-cache-"}:
        path = root / "jest_dx" / f"{prefix}aged01"
        return (
            _aged_fixture_dir(path, age)
            if prefix == "jest-transform-cache-"
            else _aged_fixture_file(path, age)
        )
    special = {
        "loregarden-ts-org-catalog-": (LIVE_TS_CATALOG, False),
        "lg-capacity-": (LIVE_CAPACITY, False),
        "node-compile-cache": ("node-compile-cache", True),
        "loregarden-push-locks": (prefix, True),
        "loregarden-stage-report-stop-hook": (prefix, True),
        "loregarden-native-git-": ("loregarden-native-git-501", True),
    }
    if prefix in special:
        name, is_dir = special[prefix]
        path = root / name
        return _aged_fixture_dir(path, age) if is_dir else _aged_fixture_file(path, age)
    path = root / f"{prefix}aged01" if prefix.endswith("-") else root / prefix
    return (
        _aged_fixture_file(path, age) if prefix in FILE_FAMILIES else _aged_fixture_dir(path, age)
    )


def _aged_fixture_file(path: Path, age: float) -> Path:
    return _file(path, age=age)


def _aged_fixture_dir(path: Path, age: float) -> Path:
    return _dir(path, age=age)


def test_one_reap_removes_every_scanned_abandoned_family_except_never_delete(
    tmp_path: Path,
) -> None:
    """AC1. BREAK: a registry that only names prefixes in comments still fails this reap.

    Completeness is a string reach; this plants an aged abandoned entry of every
    production prefix the scanner finds and asserts one reap removes the
    age-deletable ones. Never-delete shared dirs stay.
    """
    planted: dict[str, Path] = {}
    for prefix in sorted(production_scratch_prefixes()):
        planted[prefix] = _plant_family(tmp_path, prefix, age=LEGACY_HOLDER_AGE_SECONDS + 3600)

    result = _reap(tmp_path)

    assert result.returncode == 0, result.stderr
    stayed = []
    gone_but_kept = []
    for prefix, path in planted.items():
        if prefix in NEVER_DELETE:
            if not path.exists():
                gone_but_kept.append(prefix)
        elif path.exists():
            stayed.append(prefix)
    assert gone_but_kept == [], "never-delete shared dirs were removed: " + ", ".join(gone_but_kept)
    assert stayed == [], "reaper left abandoned production families: " + ", ".join(stayed)


def test_live_ts_org_catalog_and_capacity_files_follow_the_same_age_window(
    tmp_path: Path,
) -> None:
    """Census 2026-12-31: catalog caches are json files; capacity writes *-started files."""
    stale_catalog = _file(tmp_path / LIVE_TS_CATALOG, age=2 * DAY)
    fresh_catalog = _file(tmp_path / "loregarden-ts-org-catalog-freshfresh01.json", age=60)
    stale_capacity = _file(tmp_path / LIVE_CAPACITY, age=2 * DAY)
    change = _dir(tmp_path / LIVE_CHANGE, age=2 * DAY)
    criterion = _dir(tmp_path / LIVE_CRITERION, age=2 * DAY)

    result = _reap(tmp_path)

    assert result.returncode == 0, result.stderr
    assert not stale_catalog.exists()
    assert fresh_catalog.exists()
    assert not stale_capacity.exists()
    assert not change.exists()
    assert not criterion.exists()


def test_reaping_a_registered_worktree_unregisters_it(tmp_path: Path) -> None:
    """BREAK: rm -rf of a land-verify holder leaves the repository listing the checkout."""
    repo = make_repo(tmp_path, "holder-repo")
    holder = tmp_path / "scratch" / f"{LAND_VERIFY_HOLDER_PREFIX}deadwt"
    tree = holder / "tree"
    holder.mkdir(parents=True)
    git(repo, "worktree", "add", "--detach", str(tree), "main")
    _age(holder, LEGACY_HOLDER_AGE_SECONDS + 60)

    result = _reap(holder.parent)

    assert result.returncode == 0, result.stderr
    assert not holder.exists()
    listed = git(repo, "worktree", "list", "--porcelain").stdout
    assert str(tree.resolve()) not in listed


def test_reaping_skips_a_tmpdir_symlink_and_does_not_unregister_through_one(
    tmp_path: Path,
) -> None:
    """AC7. Path.is_dir() and tree.exists() follow; the house pattern does not.

    A symlink named as a registered family is left in place, the target's
    children stay, and git worktree remove is not run on a checkout reached
    only through a holder/tree symlink.
    """
    target_jest = tmp_path / "outside-jest"
    aged_haste = _file(target_jest / LIVE_HASTE, age=2 * DAY)
    jest_link = tmp_path / "jest_dx"
    jest_link.symlink_to(target_jest)

    pytest_target = tmp_path / "outside-pytest" / "pytest-99"
    pytest_child = _dir(pytest_target, age=2 * DAY)
    pytest_link = tmp_path / "pytest-of-someone"
    pytest_link.symlink_to(pytest_target.parent)

    family_target = tmp_path / "outside-run"
    family_child = _dir(family_target, age=LEGACY_HOLDER_AGE_SECONDS + 60)
    family_link = tmp_path / LIVE_RUN
    family_link.symlink_to(family_target)

    real_jest = tmp_path / "jest_real"
    haste_target = tmp_path / "outside-haste"
    haste_target.write_bytes(b"keep-haste")
    _age(haste_target, 2 * DAY)
    haste_link = real_jest / LIVE_HASTE
    real_jest.mkdir()
    haste_link.symlink_to(haste_target)

    repo = make_repo(tmp_path, "symlink-repo")
    checkout = tmp_path / "live-checkout"
    git(repo, "worktree", "add", "--detach", str(checkout), "main")
    holder = tmp_path / f"{LAND_VERIFY_HOLDER_PREFIX}via-tree"
    holder.mkdir()
    (holder / "tree").symlink_to(checkout)
    _age(holder, LEGACY_HOLDER_AGE_SECONDS + 60)

    result = _reap(tmp_path)

    assert result.returncode == 0, result.stderr
    assert jest_link.is_symlink()
    assert aged_haste.exists()
    assert pytest_link.is_symlink()
    assert pytest_child.exists()
    assert family_link.is_symlink()
    assert family_child.exists()
    assert haste_link.is_symlink()
    assert haste_target.exists()
    assert checkout.exists()
    assert (checkout / "seed.txt").exists()
    listed = git(repo, "worktree", "list", "--porcelain").stdout
    assert str(checkout.resolve()) in listed
