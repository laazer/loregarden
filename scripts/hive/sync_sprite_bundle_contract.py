#!/usr/bin/env python3
"""Vendor blobert's sprite-bundle contract into the client, or check the vendored copy.

  BLOBERT_ROOT=~/workspace/blobert python3 scripts/hive/sync_sprite_bundle_contract.py --check
  BLOBERT_ROOT=~/workspace/blobert python3 scripts/hive/sync_sprite_bundle_contract.py --write [--commit SHA]

--write copies the contract files at --commit (default: --ref) and pins that commit and each
file's sha256 in UPSTREAM.json. --check exits 1 naming every file that differs from --ref.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTRACT_DIR = ROOT / "client" / "src" / "lib" / "hive" / "spriteBundle" / "contract"
UPSTREAM_ROOT = "asset_generation/sprite_bundle"
CONTRACT_FILES = (
    "schema/sprite_bundle.v1.schema.json",
    "schema/schema_versions.lock.json",
    "example/manifest.json",
    "example/hero/canonical.png",
    "example/hero/walk.png",
    "example/folder/canonical.png",
)


def _git(blobert: Path, *args: str) -> bytes:
    proc = subprocess.run(["git", "-C", str(blobert), *args], capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.decode().strip()}")
    return proc.stdout


def _upstream_bytes(blobert: Path, ref: str) -> dict[str, bytes]:
    return {rel: _git(blobert, "show", f"{ref}:{UPSTREAM_ROOT}/{rel}") for rel in CONTRACT_FILES}


def write(blobert: Path, ref: str, pin: str | None) -> int:
    commit = _git(blobert, "rev-parse", "--verify", f"{pin or ref}^{{commit}}").decode().strip()
    files = _upstream_bytes(blobert, commit)
    for rel, data in files.items():
        target = CONTRACT_DIR / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    upstream = {
        "repo": "blobert",
        "ref": ref,
        "commit": commit,
        "root": UPSTREAM_ROOT,
        "files": {rel: hashlib.sha256(data).hexdigest() for rel, data in sorted(files.items())},
    }
    (CONTRACT_DIR / "UPSTREAM.json").write_text(json.dumps(upstream, indent=2) + "\n", encoding="utf-8")
    print(f"vendored {len(files)} files from blobert {commit[:12]}")
    return 0


def check(blobert: Path, ref: str) -> int:
    drifted = [
        rel
        for rel, data in _upstream_bytes(blobert, ref).items()
        if not (CONTRACT_DIR / rel).is_file() or (CONTRACT_DIR / rel).read_bytes() != data
    ]
    for rel in drifted:
        print(f"drifted: {rel} differs from blobert {ref}", file=sys.stderr)
    if not drifted:
        print(f"contract matches blobert {ref}")
    return 1 if drifted else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    parser.add_argument("--ref", default="origin/main", help="what --check compares against")
    parser.add_argument("--commit", help="with --write: the commit to copy and pin (default: --ref)")
    args = parser.parse_args(argv)
    blobert = os.environ.get("BLOBERT_ROOT")
    if not blobert:
        print("BLOBERT_ROOT is unset: point it at a blobert checkout", file=sys.stderr)
        return 2
    try:
        if args.write:
            return write(Path(blobert), args.ref, args.commit)
        return check(Path(blobert), args.ref)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
