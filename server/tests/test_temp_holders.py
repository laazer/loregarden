"""A temp checkout says who made it, and one whose maker is gone is removed.

Real processes and real directories: the owner of a "dead" holder is a child
that has really exited, read through the same `ps` the sweep reads.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from loregarden.config import settings
from loregarden.models.domain import ProcessState
from loregarden.services.process_identity import boot_identity, identify
from loregarden.services.temp_holders import (
    OWNER_FILE,
    make_holder,
    sweep_orphaned_holders,
)
from sqlalchemy import create_engine
from tests.db_templates import DatabaseCopyUnavailable, open_wal


@pytest.fixture(name="temp_root")
def temp_root_fixture(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "tmp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    monkeypatch.setattr(settings, "orphaned_temp_holder_sweep_enabled", True)
    monkeypatch.setattr(settings, "sandbox", False)
    return root


@pytest.fixture(name="dead_owner")
def dead_owner_fixture() -> dict[str, str]:
    """The owner fields of a process that has really exited."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])  # noqa: S603
    try:
        reading = identify(child.pid)
        assert reading.state is ProcessState.ALIVE, reading
    finally:
        child.kill()
        child.wait()
    return {
        "claim_pid": str(child.pid),
        "claim_birth": reading.stamp,
        "claim_boot_id": boot_identity(),
    }


def _sweep(root: Path):
    return sweep_orphaned_holders(None, roots=frozenset({str(root)}))


def _holder(root: Path, name: str, owner: object = None) -> Path:
    holder = root / name
    (holder / "tree").mkdir(parents=True)
    (holder / "tree" / "file.txt").write_text("checkout\n")
    if owner is not None:
        text = owner if isinstance(owner, str) else json.dumps(owner)
        (holder / OWNER_FILE).write_text(text)
    return holder


def test_a_holder_names_the_process_that_made_it(temp_root):
    holder = make_holder("loregarden-land-verify-")

    assert holder.parent == temp_root
    assert holder.name.startswith("loregarden-land-verify-")
    owner = json.loads((holder / OWNER_FILE).read_text())
    assert owner["claim_pid"] == str(__import__("os").getpid())
    assert owner["claim_birth"]
    assert owner["claim_boot_id"] == boot_identity()


def test_a_holder_outside_the_loregarden_prefix_is_refused(temp_root):  # noqa: ARG001
    with pytest.raises(ValueError, match="loregarden-"):
        make_holder("land-verify-")


def test_a_holder_whose_maker_is_gone_is_removed(temp_root, dead_owner):
    holder = _holder(temp_root, "loregarden-land-verify-abc", dead_owner)

    sweep = _sweep(temp_root)

    assert sweep.removed == [str(holder)]
    assert sweep.failed == []
    assert not holder.exists()


def test_a_holder_whose_maker_is_alive_stays(temp_root):
    holder = make_holder("loregarden-integration-merge-")

    sweep = _sweep(temp_root)

    assert sweep.removed == []
    assert holder.exists()


@pytest.mark.parametrize(
    "owner",
    [
        None,
        "{not json",
        '["a list"]',
        {"claim_pid": "abc", "claim_birth": "x", "claim_boot_id": "y"},
    ],
    ids=["no-owner-file", "unparseable", "not-an-object", "garbled-pid"],
)
def test_a_holder_without_a_readable_owner_stays(temp_root, owner):
    holder = _holder(temp_root, "loregarden-handoff-xyz", owner)

    assert _sweep(temp_root).removed == []
    assert holder.exists()


def test_only_loregarden_directories_are_judged(temp_root, dead_owner):
    other = _holder(temp_root, "pytest-of-someone", dead_owner)

    assert _sweep(temp_root).removed == []
    assert other.exists()


def test_a_sandbox_never_sweeps(temp_root, dead_owner, monkeypatch):
    holder = _holder(temp_root, "loregarden-land-verify-sbx", dead_owner)
    monkeypatch.setattr(settings, "sandbox", True)

    sweep = _sweep(temp_root)

    assert sweep.disabled_reason
    assert holder.exists()


def test_a_test_database_that_will_not_open_says_what_sqlite_said_and_how_much_room(tmp_path):
    database = tmp_path / "pytest.db"
    database.write_bytes(b"this is not a database, and it is long enough to have a header" * 4)
    engine = create_engine(f"sqlite:///{database}")

    with pytest.raises(DatabaseCopyUnavailable) as raised:
        open_wal(engine, database)

    message = str(raised.value)
    assert "SQLITE_NOTADB" in message
    assert "MiB free of" in message
    assert str(database) in message
