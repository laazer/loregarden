"""A tree's own copy of a directory: cloned where the filesystem can, copied where it cannot."""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path
from unittest import mock

import pytest
from loregarden.services import copy_on_write
from loregarden.services.copy_on_write import clone_tree


@pytest.fixture(name="source")
def source_fixture(tmp_path: Path) -> Path:
    source = tmp_path / "node_modules"
    (source / "pkg").mkdir(parents=True)
    (source / "pkg" / "index.js").write_text("module.exports = 1;\n")
    (source / ".bin").mkdir()
    (source / ".bin" / "pkg").symlink_to("../pkg/index.js")
    return source


def _same_tree(source: Path, target: Path) -> None:
    assert (target / "pkg" / "index.js").read_text() == "module.exports = 1;\n"
    assert os.readlink(target / ".bin" / "pkg") == "../pkg/index.js"
    assert not target.is_symlink()
    (target / "pkg" / "index.js").write_text("changed\n")
    assert (source / "pkg" / "index.js").read_text() == "module.exports = 1;\n"


def test_the_copy_is_independent_and_keeps_relative_links(source, tmp_path):
    target = tmp_path / "tree" / "node_modules"
    target.parent.mkdir()
    clone_tree(source, target)
    _same_tree(source, target)


@pytest.mark.skipif(sys.platform != "darwin", reason="clonefile(2) is macOS's")
def test_a_filesystem_that_cannot_clone_gets_a_full_copy_with_a_warning(source, tmp_path, caplog):
    target = tmp_path / "copy"
    fake = mock.MagicMock()
    fake.clonefile.return_value = -1
    with (
        mock.patch.object(copy_on_write.ctypes, "CDLL", return_value=fake),
        mock.patch.object(copy_on_write.ctypes, "get_errno", return_value=errno.ENOTSUP),
    ):
        clone_tree(source, target)
    _same_tree(source, target)
    assert "copying it in full instead" in caplog.text


@pytest.mark.skipif(sys.platform != "darwin", reason="clonefile(2) is macOS's")
def test_a_clone_that_fails_raises_and_leaves_nothing_behind(source, tmp_path):
    target = tmp_path / "copy"

    def dies_partway(_src: bytes, dst: bytes, _flags: int) -> int:
        os.mkdir(dst)  # what a clone that died partway leaves
        return -1

    fake = mock.MagicMock()
    fake.clonefile.side_effect = dies_partway
    with (
        mock.patch.object(copy_on_write.ctypes, "CDLL", return_value=fake),
        mock.patch.object(copy_on_write.ctypes, "get_errno", return_value=errno.ENOSPC),
        pytest.raises(OSError, match="No space left"),
    ):
        clone_tree(source, target)
    assert not target.exists()


def test_a_target_that_is_already_there_is_refused_and_left_intact(source, tmp_path):
    """Someone else's directory: a background `npm ci` that got there first."""
    target = tmp_path / "copy"
    (target / "installing").mkdir(parents=True)
    (target / "installing" / "package.json").write_text("{}\n")
    with pytest.raises(FileExistsError):
        clone_tree(source, target)
    assert (target / "installing" / "package.json").read_text() == "{}\n"


@pytest.mark.skipif(sys.platform != "darwin", reason="clonefile(2) is macOS's")
def test_a_target_made_during_the_clone_is_left_to_whoever_made_it(source, tmp_path):
    target = tmp_path / "copy"

    def beaten_to_it(_src: bytes, dst: bytes, _flags: int) -> int:
        os.mkdir(dst)
        (Path(os.fsdecode(dst)) / "theirs").write_text("x")
        return -1

    fake = mock.MagicMock()
    fake.clonefile.side_effect = beaten_to_it
    with (
        mock.patch.object(copy_on_write.ctypes, "CDLL", return_value=fake),
        mock.patch.object(copy_on_write.ctypes, "get_errno", return_value=errno.EEXIST),
        pytest.raises(FileExistsError),
    ):
        clone_tree(source, target)
    assert (target / "theirs").read_text() == "x"
