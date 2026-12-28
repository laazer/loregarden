"""A vault note iCloud has evicted is skipped and counted, never read.

Reading an evicted file asks iCloud for it and blocks until it arrives. With
2,577 of a vault's 3,848 notes evicted, one `loregarden_search_memory` call
for a workspace held its request past 120s, because the scan read every note
in turn. The scan now checks the file's flags (metadata, which stays local)
first, skips what is not on disk, and reports how many it skipped.

No test can make a real dataless file, so these drive `is_evicted` through a
predicate keyed by path and drive the predicate itself through a stat result.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from loregarden.services import memory_store as memory_store_module
from loregarden.services.memory_service import AgentMemoryService
from loregarden.services.memory_store import ObsidianMemoryStore
from loregarden.services.path_resolve import SF_DATALESS, is_evicted
from loregarden.services.retrieval_basis import RetrievalBasis


@pytest.fixture(name="vault")
def vault_fixture(tmp_path) -> tuple[ObsidianMemoryStore, Path]:
    """Three matching posts; returns the store and the path of the one to evict."""
    root = tmp_path / "vault"
    root.mkdir()
    store = ObsidianMemoryStore(root)
    for n in range(3):
        store.upsert_blog_post(
            ticket_id=f"t-{n}", workspace_slug="ws", title=f"evictionterm post {n}", body="body"
        )
    paths = sorted(root.rglob("*.md"))
    assert len(paths) == 3, "the fixture must write one file per post"
    return store, paths[0]


def _evicting(path: Path):
    return mock.patch.object(
        memory_store_module, "is_evicted", side_effect=lambda candidate: candidate == path
    )


# --- the predicate ------------------------------------------------------------


@pytest.mark.parametrize(
    ("flags", "expected"), [(SF_DATALESS, True), (SF_DATALESS | 0x20, True), (0, False)]
)
def test_is_evicted_reads_the_dataless_flag(tmp_path, flags, expected):
    target = tmp_path / "note.md"
    target.write_text("x", encoding="utf-8")
    with (
        mock.patch("loregarden.services.path_resolve.sys.platform", "darwin"),
        mock.patch.object(Path, "stat", return_value=SimpleNamespace(st_flags=flags)),
    ):
        assert is_evicted(target) is expected


def test_is_evicted_is_false_where_files_carry_no_such_flag(tmp_path):
    target = tmp_path / "note.md"
    target.write_text("x", encoding="utf-8")
    with mock.patch("loregarden.services.path_resolve.sys.platform", "linux"):
        assert is_evicted(target) is False


def test_a_local_file_is_not_evicted(tmp_path):
    target = tmp_path / "note.md"
    target.write_text("x", encoding="utf-8")
    assert is_evicted(target) is False


# --- the scan -----------------------------------------------------------------


def test_the_scan_never_reads_an_evicted_note(vault):
    store, evicted = vault
    real_read = ObsidianMemoryStore._read_note
    with (
        _evicting(evicted),
        mock.patch.object(
            ObsidianMemoryStore, "_read_note", autospec=True, side_effect=real_read
        ) as read,
    ):
        notes = store.list_notes(workspace_slug="ws")

    read_paths = {call.args[1] for call in read.call_args_list}
    assert evicted not in read_paths
    assert len(notes) == 2
    assert all(note.path != str(evicted.relative_to(store.vault_dir)) for note in notes)


def test_the_scan_warns_with_how_many_it_skipped(vault, caplog):
    store, evicted = vault
    with _evicting(evicted), caplog.at_level(logging.WARNING, logger=memory_store_module.__name__):
        store.list_notes(workspace_slug="ws")

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.args[0] for r in warnings] == [1]


def test_a_scan_with_nothing_evicted_warns_nothing(vault, caplog):
    store, _ = vault
    with caplog.at_level(logging.WARNING, logger=memory_store_module.__name__):
        assert len(store.list_notes(workspace_slug="ws")) == 3
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


def test_count_evicted_notes_counts_only_evicted_files(vault):
    store, evicted = vault
    assert store.count_evicted_notes(workspace_slug="ws") == 0
    with _evicting(evicted):
        assert store.count_evicted_notes(workspace_slug="ws") == 1


# --- the search basis ---------------------------------------------------------


def test_the_search_basis_reports_the_evicted_notes_as_not_downloaded(vault):
    store, evicted = vault
    service = AgentMemoryService(obsidian=store, graph_sqlite_base=None)
    with _evicting(evicted):
        answer = service.search("evictionterm", workspace_slugs=["ws"])

    basis = answer["basis"]
    assert len(answer["obsidian"]) == 2
    assert (basis.corpus_total, basis.scanned, basis.not_examined) == (3, 2, 1)
    assert basis.not_downloaded == 1
    assert basis.as_dict()["not_downloaded"] == 1


def test_a_fully_downloaded_vault_reports_zero_not_downloaded(vault):
    store, _ = vault
    basis = AgentMemoryService(obsidian=store, graph_sqlite_base=None).search(
        "evictionterm", workspace_slugs=["ws"]
    )["basis"]
    assert basis.not_downloaded == 0


@pytest.mark.parametrize("not_downloaded", [-1, 3])
def test_the_basis_refuses_a_not_downloaded_count_outside_not_examined(not_downloaded):
    with pytest.raises(ValueError, match="not_downloaded"):
        RetrievalBasis(
            corpus_total=5, scanned=3, not_examined=2, legs={}, not_downloaded=not_downloaded
        )
