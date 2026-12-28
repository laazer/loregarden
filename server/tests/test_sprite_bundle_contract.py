"""Contract pin tests for vendored blobert sprite_bundle fixture (R5)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

CONTRACT_DIR = OWN_CHECKOUT_ROOT / "client" / "src" / "lib" / "hive" / "spriteBundle" / "contract"
EXPECTED_COMMIT = "a62daefaac80168b085710d6d2660751fab110d4"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _verify_contract_pins(contract_dir: Path) -> list[str]:
    """Return a list of pin violations for contract_dir (empty means valid)."""
    errors: list[str] = []
    upstream_path = contract_dir / "UPSTREAM.json"
    if not upstream_path.exists():
        return [f"missing {upstream_path}"]

    upstream = json.loads(upstream_path.read_text(encoding="utf-8"))
    if upstream.get("commit") != EXPECTED_COMMIT:
        errors.append(f"commit mismatch: {upstream.get('commit')} != {EXPECTED_COMMIT}")

    pinned: dict[str, str] = upstream.get("files", {})
    on_disk = {
        p.relative_to(contract_dir).as_posix()
        for p in contract_dir.rglob("*")
        if p.is_file() and p.name != "UPSTREAM.json"
    }
    if on_disk != set(pinned.keys()):
        errors.append(
            f"file set mismatch: extra={sorted(on_disk - set(pinned))} "
            f"missing={sorted(set(pinned) - on_disk)}"
        )

    for rel, expected_hash in sorted(pinned.items()):
        file_path = contract_dir / rel
        if not file_path.exists():
            continue
        actual_hash = _sha256(file_path)
        if actual_hash != expected_hash:
            errors.append(f"sha256 mismatch for {rel}: {actual_hash} != {expected_hash}")

    lock_path = contract_dir / "schema" / "schema_versions.lock.json"
    schema_path = contract_dir / "schema" / "sprite_bundle.v1.schema.json"
    if lock_path.exists() and schema_path.exists():
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        if lock.get("1") != _sha256(schema_path):
            errors.append("schema_versions.lock.json['1'] does not match v1 schema sha256")
    else:
        errors.append("missing schema or schema_versions.lock.json")

    return errors


def test_r5_vendored_contract_matches_upstream_pins() -> None:
    assert CONTRACT_DIR.exists(), f"Vendored contract missing at {CONTRACT_DIR}"
    errors = _verify_contract_pins(CONTRACT_DIR)
    assert errors == [], "\n".join(errors)


def test_r5_mutation_fails_pin_check(tmp_path: Path) -> None:
    """Break pass: flipping one byte of any vendored file must trip the pin check."""
    assert CONTRACT_DIR.exists(), f"Vendored contract missing at {CONTRACT_DIR}"
    copy = tmp_path / "contract"
    shutil.copytree(CONTRACT_DIR, copy)

    target = copy / "example" / "hero" / "canonical.png"
    raw = bytearray(target.read_bytes())
    raw[0] ^= 0x01
    target.write_bytes(bytes(raw))

    errors = _verify_contract_pins(copy)
    assert any("hero/canonical.png" in e and "sha256 mismatch" in e for e in errors)


def test_r5_vendored_contract_matches_blobert_origin_main() -> None:
    blobert_root = os.environ.get("BLOBERT_ROOT")
    if not blobert_root:
        pytest.skip("BLOBERT_ROOT unset: cross-repo comparison not run")

    upstream = json.loads((CONTRACT_DIR / "UPSTREAM.json").read_text(encoding="utf-8"))
    ref = upstream.get("ref", "origin/main")
    root = upstream.get("root", "asset_generation/sprite_bundle")

    for rel in sorted(upstream["files"]):
        proc = subprocess.run(
            ["git", "-C", blobert_root, "show", f"{ref}:{root}/{rel}"],
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, f"git show failed for {rel}: {proc.stderr.decode()}"
        assert proc.stdout == (CONTRACT_DIR / rel).read_bytes(), (
            f"Vendored {rel} drifted from {ref}:{root}/{rel}"
        )
