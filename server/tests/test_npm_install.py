"""Whether an install is the one a lockfile names, read from npm's own record of it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loregarden.services.npm_install import install_matches_lock

LOCKED = {
    "": {"name": "p"},
    "packages/own": {"version": "0.0.1"},
    "node_modules/a": {"version": "1", "resolved": "https://r/a-1.tgz"},
    "node_modules/a/node_modules/b": {"version": "2"},
    "node_modules/other-platform": {"version": "3", "optional": True},
}
INSTALLED = {path: LOCKED[path] for path in ("node_modules/a", "node_modules/a/node_modules/b")}


def _project(tmp_path: Path, record: object, lock: object) -> tuple[Path, Path]:
    modules = tmp_path / "node_modules"
    modules.mkdir()
    (modules / ".package-lock.json").write_text(json.dumps(record))
    path = tmp_path / "package-lock.json"
    path.write_text(json.dumps(lock))
    return tmp_path, path


@pytest.mark.parametrize(
    ("installed", "matches"),
    [
        pytest.param(INSTALLED, True, id="absent-optional-package"),
        pytest.param(
            {**INSTALLED, "node_modules/other-platform": {"version": "3"}},
            True,
            id="present-optional-package",
        ),
        pytest.param(
            {**INSTALLED, "node_modules/other-platform": {"version": "2"}},
            False,
            id="optional-package-at-another-version",
        ),
        pytest.param(
            {"node_modules/a": INSTALLED["node_modules/a"]}, False, id="missing-nested-package"
        ),
        pytest.param(
            {**INSTALLED, "node_modules/a": {"version": "0", "resolved": "https://r/a-1.tgz"}},
            False,
            id="another-version",
        ),
        pytest.param(
            {**INSTALLED, "node_modules/a": {"version": "1", "resolved": "git+ssh://r/a#old"}},
            False,
            id="same-version-from-elsewhere",
        ),
        pytest.param(
            {**INSTALLED, "node_modules/dropped": {"version": "1"}},
            False,
            id="package-the-lockfile-dropped",
        ),
    ],
)
def test_an_install_matches_only_the_lockfile_it_came_from(tmp_path, installed, matches):
    project, lock = _project(tmp_path, {"packages": installed}, {"packages": LOCKED})

    assert install_matches_lock(project, lock) is matches


@pytest.mark.parametrize(
    ("record", "lock"),
    [
        pytest.param({"packages": INSTALLED}, {"dependencies": {}}, id="lockfile-v1"),
        pytest.param({}, {"packages": LOCKED}, id="record-lists-nothing"),
        pytest.param([], {"packages": LOCKED}, id="unreadable-record"),
        pytest.param({"packages": INSTALLED}, [], id="unreadable-lockfile"),
    ],
)
def test_what_cannot_be_compared_is_not_a_match(tmp_path, record, lock):
    project, path = _project(tmp_path, record, lock)

    assert install_matches_lock(project, path) is False


def test_an_install_npm_never_finished_is_not_a_match(tmp_path):
    project, lock = _project(tmp_path, {"packages": INSTALLED}, {"packages": LOCKED})
    (project / "node_modules" / ".package-lock.json").unlink()

    assert install_matches_lock(project, lock) is False
