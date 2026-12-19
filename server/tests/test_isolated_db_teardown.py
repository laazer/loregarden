"""lg-carry-product-3354: the suite's per-test databases do not accumulate.

`isolated_db` is autouse, so every test in this suite is handed its own ~3 MB
copy of the schema template under `tmp_path_factory`. pytest prunes that factory
only *between* runs — its last three numbered roots — never inside one. A full
run of this suite is 5877 tests, which is about 17 GB on a 14 GB scratch volume:
the run died of ENOSPC inside whichever test happened to be writing, four times,
and the run-temp reaper could not help because the space was held by the live
run itself.

So the removal is the fixture's own, at teardown, and these tests hold it there.
"""

from __future__ import annotations

import re
from pathlib import Path

CONFTEST = Path(__file__).resolve().parent / "conftest.py"


def test_the_fixture_removes_its_database_directory_at_teardown() -> None:
    source = CONFTEST.read_text(encoding="utf-8")
    body = source.split("def isolated_db_fixture", 1)[1].split("\ndef ", 1)[0]

    assert "yield engine" in body, "a return cannot tear anything down"
    assert "engine.dispose()" in body, "close the pool before removing the files under it"
    assert "shutil.rmtree(" in body, "the per-test database directory is removed"
    assert "ignore_errors=True" not in body, "a teardown that silently keeps the tree is the bug"


def test_a_removal_that_fails_is_reported() -> None:
    """A silent teardown failure reads exactly like a working one until the volume fills."""
    source = CONFTEST.read_text(encoding="utf-8")
    body = source.split("def isolated_db_fixture", 1)[1].split("\ndef ", 1)[0]

    assert re.search(r"onerror=", body), "rmtree's failures are collected, not swallowed"
    assert "warnings.warn(" in body, "and said out loud"


def test_every_test_in_this_run_left_no_database_behind(tmp_path_factory) -> None:
    """The measurement, on the real factory this run is using.

    What accumulates is bytes, not inodes: the teardown empties each per-test
    directory and leaves the directory itself (see the fixture's comment — a
    removed one makes `mktemp` reuse its number, its path, and its database URL,
    and caches keyed by that URL then answer across tests). So the thing to count
    is databases, not directories.
    """
    root = tmp_path_factory.getbasetemp()
    live = [path for path in root.glob("pytest-db*/*.db") if path.is_file()]

    # This test's own, and at most one other mid-teardown on another xdist worker.
    assert len(live) <= 2, f"{len(live)} per-test databases are still on disk: {live[:5]}"


def test_the_numbered_directory_itself_survives_its_teardown() -> None:
    """A recycled number is a recycled database URL, and caches are keyed by it.

    `mktemp` picks the next number by scanning for the highest existing
    `pytest-db<N>`. Removing the directory sends the next test back to the same
    number, the same `sqlite:///…` URL, and therefore the same entry in
    `cached_duration_stats`, whose per-URL entry lives for 300 seconds. Four
    `test_queue_estimates` tests read another test's medians that way.
    """
    source = CONFTEST.read_text(encoding="utf-8")
    body = source.split("def isolated_db_fixture", 1)[1].split("\ndef ", 1)[0]
    teardown = body.split("yield engine", 1)[1]

    assert "database.parent.iterdir()" in teardown, "the contents are what is removed"
    assert "shutil.rmtree(\n                database.parent," not in teardown
    for line in teardown.splitlines():
        stripped = line.strip()
        if stripped.startswith(("shutil.rmtree(", "os.rmdir(", "database.parent.rmdir(")):
            assert "database.parent" not in stripped, f"the numbered root itself is removed: {line}"
