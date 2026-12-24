"""A file change counts once it exists again and has stopped changing."""

from __future__ import annotations

import os
from pathlib import Path

from loregarden.services.settled_file_change import SettledFileChange


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _stamp(path: Path, at: float) -> None:
    path.write_text(str(at), encoding="utf-8")
    os.utime(path, (at, at))


def test_a_change_counts_once_it_has_held_for_the_settle_window(tmp_path: Path) -> None:
    watched, clock = tmp_path / ".package-lock.json", _Clock()
    _stamp(watched, 1_000)
    change = SettledFileChange(watched, settle_seconds=3, clock=clock)

    _stamp(watched, 2_000)
    assert not change.changed()  # just seen
    clock.now = 2.9
    assert not change.changed()  # not settled yet
    clock.now = 3.0
    assert change.changed()
    assert not change.changed()  # once per change


def test_a_file_still_changing_restarts_the_window(tmp_path: Path) -> None:
    watched, clock = tmp_path / ".package-lock.json", _Clock()
    _stamp(watched, 1_000)
    change = SettledFileChange(watched, settle_seconds=3, clock=clock)

    _stamp(watched, 2_000)
    change.changed()
    clock.now = 2.0
    _stamp(watched, 3_000)
    assert not change.changed()
    clock.now = 4.0
    assert not change.changed()
    clock.now = 5.0
    assert change.changed()


def test_a_missing_file_is_an_install_under_way_not_a_change(tmp_path: Path) -> None:
    watched, clock = tmp_path / ".package-lock.json", _Clock()
    _stamp(watched, 1_000)
    change = SettledFileChange(watched, settle_seconds=3, clock=clock)

    watched.unlink()  # `npm ci` removes node_modules first
    clock.now = 60
    assert not change.changed()

    _stamp(watched, 2_000)
    assert not change.changed()
    clock.now = 63
    assert change.changed()


def test_an_untouched_file_never_changes(tmp_path: Path) -> None:
    watched, clock = tmp_path / ".package-lock.json", _Clock()
    _stamp(watched, 1_000)
    change = SettledFileChange(watched, settle_seconds=3, clock=clock)

    clock.now = 600
    assert not change.changed()
