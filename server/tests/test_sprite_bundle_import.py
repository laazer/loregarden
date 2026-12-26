"""Behavioral tests for scripts/hive/import_sprite_bundle.py (R1) and script cleanup (R9)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

IMPORTER_SCRIPT = OWN_CHECKOUT_ROOT / "scripts" / "hive" / "import_sprite_bundle.py"
CONTRACT_DIR = OWN_CHECKOUT_ROOT / "client" / "src" / "lib" / "hive" / "spriteBundle" / "contract"
EXAMPLE_DIR = CONTRACT_DIR / "example"
COMMITTED_BUNDLE_DATA = (
    OWN_CHECKOUT_ROOT / "client" / "src" / "lib" / "hive" / "spriteBundle" / "bundleData.ts"
)


def _hash_tree(dest_dir: Path, bundle_data_ts: Path) -> str:
    """Compute a deterministic recursive sha256 over dest_dir and bundleData.ts."""
    digest = hashlib.sha256()
    if dest_dir.exists():
        for path in sorted(dest_dir.rglob("*")):
            rel = path.relative_to(dest_dir).as_posix()
            if path.is_symlink():
                digest.update(f"L:{rel}:{os.readlink(path)}\n".encode())
            elif path.is_file():
                digest.update(f"F:{rel}:".encode())
                digest.update(path.read_bytes())
                digest.update(b"\n")
            elif path.is_dir():
                digest.update(f"D:{rel}\n".encode())
    else:
        digest.update(b"NO_DEST_DIR\n")
    if bundle_data_ts.exists():
        digest.update(b"TS:")
        digest.update(bundle_data_ts.read_bytes())
    else:
        digest.update(b"NO_TS\n")
    return digest.hexdigest()


def _recompute_bundle_version(manifest: dict) -> str:
    body = {k: v for k, v in manifest.items() if k != "bundle_version"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _run_importer(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(IMPORTER_SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture()
def tmp_repo(tmp_path: Path) -> Path:
    """Create a minimal tmp repo layout with vendored schema/lock and pre-existing dest."""
    repo = tmp_path / "repo"
    dest = repo / "client" / "src" / "assets" / "hive" / "sprite_bundle"
    dest.mkdir(parents=True)
    (dest / "sentinel.txt").write_text("original-dest", encoding="utf-8")

    bundle_ts = repo / "client" / "src" / "lib" / "hive" / "spriteBundle" / "bundleData.ts"
    bundle_ts.parent.mkdir(parents=True)
    bundle_ts.write_text("export const HIVE_SPRITE_BUNDLE_SOURCE = null;\n", encoding="utf-8")

    # Copy vendored schema + lock into the tmp repo so R1.a checks work hermetically.
    schema_dst = repo / "client" / "src" / "lib" / "hive" / "spriteBundle" / "contract" / "schema"
    if (CONTRACT_DIR / "schema").exists():
        shutil.copytree(CONTRACT_DIR / "schema", schema_dst)
    else:
        schema_dst.mkdir(parents=True)
    return repo


@pytest.fixture()
def valid_bundle_dir(tmp_path: Path) -> Path:
    """Copy the vendored example bundle into a writable temp directory."""
    if not EXAMPLE_DIR.exists():
        pytest.fail(f"Vendored example bundle missing at {EXAMPLE_DIR} (R5 not implemented yet)")
    dst = tmp_path / "bundle"
    shutil.copytree(EXAMPLE_DIR, dst)
    return dst


def _dest_paths(repo: Path) -> tuple[Path, Path]:
    return (
        repo / "client" / "src" / "assets" / "hive" / "sprite_bundle",
        repo / "client" / "src" / "lib" / "hive" / "spriteBundle" / "bundleData.ts",
    )


# --- R1: Refusal cases (every refusal exits non-zero, names reason, leaves dest unchanged) ---


def test_r1a_refuses_unknown_schema_version(tmp_repo: Path, valid_bundle_dir: Path) -> None:
    manifest_path = valid_bundle_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["schema_version"] = "2"
    manifest["bundle_version"] = _recompute_bundle_version(manifest)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    dest, ts = _dest_paths(tmp_repo)
    before = _hash_tree(dest, ts)
    result = _run_importer([str(valid_bundle_dir), "--repo-root", str(tmp_repo)])

    assert result.returncode != 0
    assert "refused:" in result.stderr
    assert "schema_version" in result.stderr
    assert _hash_tree(dest, ts) == before


def test_r1a_refuses_schema_lock_mismatch(tmp_repo: Path, valid_bundle_dir: Path) -> None:
    """Break pass: tampered vendored schema must be refused against schema_versions.lock.json."""
    schema_file = (
        tmp_repo
        / "client"
        / "src"
        / "lib"
        / "hive"
        / "spriteBundle"
        / "contract"
        / "schema"
        / "sprite_bundle.v1.schema.json"
    )
    schema_file.write_text(schema_file.read_text(encoding="utf-8") + "\n ", encoding="utf-8")

    dest, ts = _dest_paths(tmp_repo)
    before = _hash_tree(dest, ts)
    result = _run_importer([str(valid_bundle_dir), "--repo-root", str(tmp_repo)])

    assert result.returncode != 0
    assert "refused:" in result.stderr
    assert "schema" in result.stderr.lower()
    assert _hash_tree(dest, ts) == before


def test_r1b_refuses_sha256_mismatch(tmp_repo: Path, valid_bundle_dir: Path) -> None:
    target = valid_bundle_dir / "hero" / "canonical.png"
    raw = bytearray(target.read_bytes())
    raw[0] ^= 0xFF
    target.write_bytes(bytes(raw))

    dest, ts = _dest_paths(tmp_repo)
    before = _hash_tree(dest, ts)
    result = _run_importer([str(valid_bundle_dir), "--repo-root", str(tmp_repo)])

    assert result.returncode != 0
    assert "refused:" in result.stderr
    assert "sha256" in result.stderr
    assert _hash_tree(dest, ts) == before


def test_r1b_refuses_bytes_mismatch(tmp_repo: Path, valid_bundle_dir: Path) -> None:
    manifest_path = valid_bundle_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"][0]["bytes"] += 1
    manifest["bundle_version"] = _recompute_bundle_version(manifest)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    dest, ts = _dest_paths(tmp_repo)
    before = _hash_tree(dest, ts)
    result = _run_importer([str(valid_bundle_dir), "--repo-root", str(tmp_repo)])

    assert result.returncode != 0
    assert "refused:" in result.stderr
    assert "bytes" in result.stderr
    assert _hash_tree(dest, ts) == before


@pytest.mark.parametrize(
    "bad_path",
    [
        "../x.png",
        "/etc/passwd",
        "Hero/canonical.png",
    ],
)
def test_r1b_refuses_bad_paths(tmp_repo: Path, valid_bundle_dir: Path, bad_path: str) -> None:
    manifest_path = valid_bundle_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"][0]["path"] = bad_path
    manifest["bundle_version"] = _recompute_bundle_version(manifest)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    dest, ts = _dest_paths(tmp_repo)
    before = _hash_tree(dest, ts)
    result = _run_importer([str(valid_bundle_dir), "--repo-root", str(tmp_repo)])

    assert result.returncode != 0
    assert "refused:" in result.stderr
    assert _hash_tree(dest, ts) == before


def test_r1b_refuses_symlink(tmp_repo: Path, valid_bundle_dir: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.png"
    outside.write_bytes((valid_bundle_dir / "hero" / "canonical.png").read_bytes())
    target = valid_bundle_dir / "hero" / "canonical.png"
    target.unlink()
    target.symlink_to(outside)

    dest, ts = _dest_paths(tmp_repo)
    before = _hash_tree(dest, ts)
    result = _run_importer([str(valid_bundle_dir), "--repo-root", str(tmp_repo)])

    assert result.returncode != 0
    assert "refused:" in result.stderr
    assert "symlink" in result.stderr.lower()
    assert _hash_tree(dest, ts) == before


def test_r1c_refuses_extra_unlisted_on_disk_file(tmp_repo: Path, valid_bundle_dir: Path) -> None:
    (valid_bundle_dir / "hero" / "extra.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    dest, ts = _dest_paths(tmp_repo)
    before = _hash_tree(dest, ts)
    result = _run_importer([str(valid_bundle_dir), "--repo-root", str(tmp_repo)])

    assert result.returncode != 0
    assert "refused:" in result.stderr
    assert "extra.png" in result.stderr
    assert _hash_tree(dest, ts) == before


def test_r1c_refuses_unlisted_manifest_file_reference(
    tmp_repo: Path, valid_bundle_dir: Path
) -> None:
    manifest_path = valid_bundle_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["characters"][0]["animations"][0]["directions"][0]["file"] = "hero/unlisted.png"
    manifest["bundle_version"] = _recompute_bundle_version(manifest)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    dest, ts = _dest_paths(tmp_repo)
    before = _hash_tree(dest, ts)
    result = _run_importer([str(valid_bundle_dir), "--repo-root", str(tmp_repo)])

    assert result.returncode != 0
    assert "refused:" in result.stderr
    assert "hero/unlisted.png" in result.stderr
    assert _hash_tree(dest, ts) == before


def test_r1d_refuses_tampered_bundle_version(tmp_repo: Path, valid_bundle_dir: Path) -> None:
    manifest_path = valid_bundle_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["bundle_version"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    dest, ts = _dest_paths(tmp_repo)
    before = _hash_tree(dest, ts)
    result = _run_importer([str(valid_bundle_dir), "--repo-root", str(tmp_repo)])

    assert result.returncode != 0
    assert "refused:" in result.stderr
    assert "bundle_version" in result.stderr
    assert _hash_tree(dest, ts) == before


@pytest.mark.parametrize("payload", ["{not valid json", "[]"])
def test_r1e_refuses_invalid_or_non_object_manifest(
    tmp_repo: Path, valid_bundle_dir: Path, payload: str
) -> None:
    (valid_bundle_dir / "manifest.json").write_text(payload, encoding="utf-8")

    dest, ts = _dest_paths(tmp_repo)
    before = _hash_tree(dest, ts)
    result = _run_importer([str(valid_bundle_dir), "--repo-root", str(tmp_repo)])

    assert result.returncode != 0
    assert "refused:" in result.stderr
    assert _hash_tree(dest, ts) == before


# --- R1: Rollback on post-swap failure ---


def test_r1_rolls_back_on_failure_after_dir_swap(tmp_repo: Path, valid_bundle_dir: Path) -> None:
    """Inject a failure at the TS replace step after the directory swap and assert full rollback."""
    if not IMPORTER_SCRIPT.exists():
        pytest.fail(f"Importer script missing at {IMPORTER_SCRIPT}")

    spec = importlib.util.spec_from_file_location("import_sprite_bundle", IMPORTER_SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    dest, ts = _dest_paths(tmp_repo)
    before = _hash_tree(dest, ts)
    real_replace = os.replace

    def failing_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        if Path(dst) == ts:
            raise OSError("injected TS swap failure")
        real_replace(src, dst)

    with patch("os.replace", side_effect=failing_replace):
        rc = module.main([str(valid_bundle_dir), "--repo-root", str(tmp_repo)])

    assert rc != 0
    assert _hash_tree(dest, ts) == before


# --- R1: Happy path & --empty ---


def test_r1_imports_vendored_example_into_tmp_repo(tmp_repo: Path, valid_bundle_dir: Path) -> None:
    dest, ts = _dest_paths(tmp_repo)
    result = _run_importer([str(valid_bundle_dir), "--repo-root", str(tmp_repo)])

    assert result.returncode == 0, result.stderr
    assert "imported 1 characters, 3 files, bundle " in result.stdout

    # Dest holds manifest.json + exactly the 3 PNGs (old sentinel removed).
    files = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
    assert files == [
        "folder/canonical.png",
        "hero/canonical.png",
        "hero/walk.png",
        "manifest.json",
    ]

    ts_text = ts.read_text(encoding="utf-8")
    assert "import.meta.glob" not in ts_text
    assert "manifest.json" in ts_text
    assert "hero/canonical.png" in ts_text
    assert "hero/walk.png" in ts_text
    assert "folder/canonical.png" in ts_text


def test_r1_empty_flag_matches_committed_bundle_data_byte_for_byte(tmp_repo: Path) -> None:
    assert COMMITTED_BUNDLE_DATA.exists(), f"Missing {COMMITTED_BUNDLE_DATA}"
    _, ts = _dest_paths(tmp_repo)
    result = _run_importer(["--empty", "--repo-root", str(tmp_repo)])

    assert result.returncode == 0, result.stderr
    assert ts.read_bytes() == COMMITTED_BUNDLE_DATA.read_bytes()


# --- R9: Script cleanup ---


def test_r9_export_officeplace_cast_deleted_and_unreferenced() -> None:
    deleted = OWN_CHECKOUT_ROOT / "scripts" / "hive" / "export_officeplace_cast.ts"
    assert not deleted.exists(), "scripts/hive/export_officeplace_cast.ts must be deleted"

    # Tracked files only: untracked caches (.pytest_cache records this test's own name) are
    # not the repository, and a walk over them can never pass after the first run.
    tracked = (
        subprocess.run(
            ["git", "-C", str(OWN_CHECKOUT_ROOT), "ls-files", "-z"],
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .split("\0")
    )
    hits: list[str] = []
    for rel in filter(None, tracked):
        path = OWN_CHECKOUT_ROOT / rel
        if not path.is_file() or path == Path(__file__).resolve():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if "export_officeplace_cast" in text:
            hits.append(path.relative_to(OWN_CHECKOUT_ROOT).as_posix())

    assert hits == [], f"Found lingering references to export_officeplace_cast: {hits}"


def test_r9_generate_sprites_no_longer_writes_manifest_or_officeplace() -> None:
    gen = OWN_CHECKOUT_ROOT / "scripts" / "hive" / "generate_sprites.py"
    source = gen.read_text(encoding="utf-8")
    assert "manifestData" not in source
    assert "officeplace" not in source
