"""Session check: fail the pytest run when `server/loregarden` moved after parse.

Registered from `tests/conftest.py`. A worker that requested `package_trees`
compares the live tree to the snapshot and writes one sidecar. The xdist
controller unions those sidecars, prints D5 once, writes the hook sidecar when
`LOREGARDEN_PACKAGE_DRIFT_FILE` was taken at configure, and fails the run.
A worker setting `session.exitstatus` does not fail xdist: the wrapper snapshots
that status before other `pytest_sessionfinish` hooks run.

Copy D5 is artifact bdb0ebe6-3abf-46d0-80cc-bdb11cacd09d.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
from tests.package_tree_lock import shared as package_tree_shared
from tests.source_ast import PackageDrift, compare_live_package_to_snapshot

HOOK_SIDECAR_ENV = "LOREGARDEN_PACKAGE_DRIFT_FILE"
WORKER_DIR_KEY = "loregarden_package_drift_dir"
LIVE_DRIFT_GROUP = "package_tree_live_drift"
_SHARED_HOLD = "_loregarden_package_tree_shared"
D5_REFUSAL = (
    "This pytest run is refused because the tree moved, not because a test found "
    "a code defect. Restore a stable checkout and rerun pytest."
)


def d5_block(drift: PackageDrift) -> str:
    lines = [
        "PACKAGE-TREE-MOVED: "
        f"{drift.path_count()} server/loregarden path(s) changed after package_trees parsed."
    ]
    lines.extend(f"  changed: {path}" for path in drift.changed)
    lines.extend(f"  added: {path}" for path in drift.added)
    lines.extend(f"  removed: {path}" for path in drift.removed)
    lines.append(D5_REFUSAL)
    return "\n".join(lines)


def _union(reports: list[PackageDrift]) -> PackageDrift:
    changed: set[str] = set()
    added: set[str] = set()
    removed: set[str] = set()
    for report in reports:
        changed.update(report.changed)
        added.update(report.added)
        removed.update(report.removed)
    return PackageDrift(tuple(sorted(changed)), tuple(sorted(added)), tuple(sorted(removed)))


def _write_json(path: Path, drift: PackageDrift) -> None:
    path.write_text(
        json.dumps(
            {
                "changed": list(drift.changed),
                "added": list(drift.added),
                "removed": list(drift.removed),
            }
        )
        + "\n",
        encoding="utf-8",
    )


def _read_json(path: Path) -> PackageDrift:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return PackageDrift(
        tuple(payload.get("changed") or ()),
        tuple(payload.get("added") or ()),
        tuple(payload.get("removed") or ()),
    )


class PackageTreeDrift:
    """Worker compare + sidecar; controller (or serial) union, print, fail."""

    def __init__(self, config: pytest.Config) -> None:
        self._worker = hasattr(config, "workerinput")
        self._hook_sidecar = os.environ.pop(HOOK_SIDECAR_ENV, None)
        if self._worker:
            raw = config.workerinput.get(WORKER_DIR_KEY)
            self._sidecar_dir = Path(raw) if raw else None
            hook = config.workerinput.get(HOOK_SIDECAR_ENV)
            if hook:
                self._hook_sidecar = hook
        else:
            self._sidecar_dir = Path(tempfile.mkdtemp(prefix="loregarden-package-drift-"))

    def pytest_configure_node(self, node) -> None:
        if self._sidecar_dir is not None:
            node.workerinput[WORKER_DIR_KEY] = str(self._sidecar_dir)
        if self._hook_sidecar:
            node.workerinput[HOOK_SIDECAR_ENV] = self._hook_sidecar

    def pytest_runtest_setup(self, item: pytest.Item) -> None:
        if not _holds_shared_for_item(item):
            return
        hold = package_tree_shared()
        hold.__enter__()
        setattr(item, _SHARED_HOLD, hold)

    def pytest_runtest_teardown(self, item: pytest.Item) -> None:
        hold = getattr(item, _SHARED_HOLD, None)
        if hold is None:
            return
        delattr(item, _SHARED_HOLD)
        hold.__exit__(None, None, None)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        del exitstatus
        drift = compare_live_package_to_snapshot()
        if self._worker:
            if drift is not None:
                self._write_worker_sidecar(drift)
            return
        reports, unreadable = self._collect_reports(drift)
        if unreadable:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
            session.shouldfail = "PACKAGE-TREE-MOVED"
        if not reports:
            self._cleanup()
            return
        union = _union(reports)
        if union.empty() and not unreadable:
            self._cleanup()
            return
        if not union.empty():
            print(d5_block(union), file=sys.stderr, flush=True)
            self._write_hook_sidecar(union)
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
            session.shouldfail = "PACKAGE-TREE-MOVED"
        self._cleanup()

    def _write_worker_sidecar(self, drift: PackageDrift) -> None:
        if self._sidecar_dir is None:
            return
        worker = os.environ.get("PYTEST_XDIST_WORKER", "serial")
        _write_json(self._sidecar_dir / f"{worker}.json", drift)

    def _collect_reports(self, local: PackageDrift | None) -> tuple[list[PackageDrift], bool]:
        reports: list[PackageDrift] = []
        unreadable = False
        if local is not None:
            reports.append(local)
        if self._sidecar_dir is None or not self._sidecar_dir.is_dir():
            return reports, unreadable
        for path in sorted(self._sidecar_dir.glob("*.json")):
            try:
                reports.append(_read_json(path))
            except (OSError, json.JSONDecodeError, TypeError, AttributeError) as exc:
                unreadable = True
                print(
                    f"PACKAGE-TREE-MOVED: WARNING: could not read worker sidecar {path}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
        return reports, unreadable

    def _write_hook_sidecar(self, drift: PackageDrift) -> None:
        if not self._hook_sidecar:
            return
        _write_json(Path(self._hook_sidecar), drift)

    def _cleanup(self) -> None:
        if self._worker or self._sidecar_dir is None:
            return
        shutil.rmtree(self._sidecar_dir, ignore_errors=True)


def _holds_shared_for_item(item: pytest.Item) -> bool:
    """A package_trees test that is not itself a live-tree pin."""
    if "package_trees" not in item.fixturenames:
        return False
    return not any(
        mark.args and mark.args[0] == LIVE_DRIFT_GROUP for mark in item.iter_markers("xdist_group")
    )


def register(config: pytest.Config) -> None:
    """Take the hook sidecar path and install the session check on this run."""
    config.pluginmanager.register(PackageTreeDrift(config), "package_tree_drift")
