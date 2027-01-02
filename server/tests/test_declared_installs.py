"""Every tree loregarden prepares holds what its tracked lockfiles declare, or says it does not.

Two landings were refused by a tree short of a `node_modules` its own lockfile
declared, each after the previous fix was called permanent: lor-extract-lore-36
changed a lockfile, and a copy of the parent's install lacked the new package;
lor-what-new-60 moved one, and the parent had nothing at the new path to copy.
Both were cases the copy-or-install decision did not list. So this generates
the layouts instead of listing them: a node project at the root or nested,
whose lockfile the tree shares with the parent, changed, added, moved away from
the parent's path, or that the parent never installed, holds empty, holds part
of (an install interrupted before npm recorded it finished, which
lg-build-verification-2758 met), or pulled over an older install
(lor-what-new-68's landing had no `tsup`), or whose tree already holds such an
older install; with and without steps the workspace stores.
In every one, a prepared tree has a finished install of every tracked
lockfile, and a tree where the install fails, or ends without finishing, is
reported not ok, naming the path, instead of handed to a suite.
"""

from __future__ import annotations

import itertools
import os
import stat
import sys
from pathlib import Path

import pytest
from loregarden.models.domain import Workspace
from loregarden.services.tree_preparation import prepare_tree
from loregarden.services.worktree_environment import WorktreeSetupStep, dump_setup_steps
from tests.worktree_helpers import git, make_repo, npm_lock

LOCK = "package-lock.json"
#: How the tree's project relates to the parent checkout's.
RELATIONS = (
    "shared",
    "changed",
    "added",
    "moved",
    "never_installed",
    "installed_empty",
    "installed_partly",
    "pulled_not_installed",
    "stale_in_tree",
)
#: npm's own record that an install finished (`toolchain_links.NPM_INSTALL_RECORD`).
RECORD = ".package-lock.json"
#: How the fake npm ends: it installs, fails, or exits 0 having installed part.
NPM_ENDINGS = {
    "installs": "os.makedirs('node_modules/dep', exist_ok=True)\n"
    f"open('node_modules/{RECORD}', 'w').write(open('{LOCK}').read())\n",
    "fails": "sys.exit(1)\n",
    "interrupted": "os.makedirs('node_modules/dep', exist_ok=True)\n",
}
WHERE = ("", "gates/pkg")


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _fake_npm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ending: str) -> Path:
    """An `npm` that ends as `NPM_ENDINGS[ending]` where it runs, and logs each call."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "npm.log"
    script = bin_dir / "npm"
    body = (
        f"#!{sys.executable}\n"
        "import os, shutil, sys\n"
        f"open({str(log)!r}, 'a').write(os.getcwd() + '\\n')\n"
        # The real `npm ci` empties the directory before it installs.
        "shutil.rmtree('node_modules', ignore_errors=True)\n" + NPM_ENDINGS[ending]
    )
    script.write_text(body)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def _layout(tmp_path: Path, where: str, relation: str) -> tuple[Path, Path, str]:
    """The parent repository, a tree cut from it, and where the tree's project is."""
    repo = make_repo(tmp_path)
    project = Path(where) if where else Path()
    _write(repo, {".gitignore": "node_modules/\n.venv/\n"})
    if relation != "added":
        _write(
            repo, {str(project / "package.json"): "{}\n", str(project / LOCK): npm_lock(dep="2")}
        )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "project")
    installed = repo / project / "node_modules"
    if relation not in ("never_installed", "added"):
        installed.mkdir(parents=True)
        if relation != "installed_empty":
            (installed / "dep").mkdir()
        if relation not in ("installed_empty", "installed_partly"):
            held = "1" if relation == "pulled_not_installed" else "2"
            (installed / RECORD).write_text(npm_lock(dep=held))
    tree = tmp_path / "tree"
    git(repo, "worktree", "add", "-q", "--detach", str(tree))
    in_tree = project
    if relation == "changed":
        _write(tree, {str(project / LOCK): npm_lock(dep="3")})
    elif relation == "added":
        _write(
            tree, {str(project / "package.json"): "{}\n", str(project / LOCK): npm_lock(dep="2")}
        )
    elif relation == "stale_in_tree":
        _write(tree, {str(project / "node_modules" / RECORD): npm_lock(dep="1")})
    elif relation == "moved":
        in_tree = project / "moved"
        in_tree_abs = tree / in_tree
        in_tree_abs.mkdir(parents=True)
        for name in ("package.json", LOCK):
            git(tree, "mv", str(project / name), str(in_tree / name))
    git(tree, "add", "-A")
    git(tree, "commit", "-qm", "ticket", "--allow-empty")
    return repo, tree, str(in_tree)


def _workspace(repo: Path, stored: bool) -> Workspace:
    steps = [WorktreeSetupStep(command=(sys.executable, "-c", "pass"))] if stored else []
    return Workspace(
        slug="w", name="w", repo_path=str(repo), worktree_setup_json=dump_setup_steps(steps)
    )


@pytest.mark.parametrize(
    ("where", "relation", "stored"), list(itertools.product(WHERE, RELATIONS, (False, True)))
)
def test_every_tracked_lockfile_has_its_node_modules_once_prepared(
    tmp_path, monkeypatch, where, relation, stored
):
    log = _fake_npm(tmp_path, monkeypatch, ending="installs")
    repo, tree, project = _layout(tmp_path, where, relation)

    report = prepare_tree(repo, tree, _workspace(repo, stored))

    assert report.ok, report.describe_failure()
    held = (tree / project / "node_modules" / RECORD).read_text()
    assert held == (tree / project / LOCK).read_text()
    # Control: the copy serves only where the parent installed the tree's lockfile
    # at the same path; every other layout ran an install, and in the project.
    installs = log.read_text().splitlines() if log.exists() else []
    if relation == "shared":
        assert installs == []
    else:
        assert [Path(cwd).resolve() for cwd in installs] == [(tree / project).resolve()]


@pytest.mark.parametrize(
    ("relation", "ending"),
    list(itertools.product([r for r in RELATIONS if r != "shared"], ("fails", "interrupted"))),
)
def test_a_tree_whose_install_fails_is_not_ready_and_says_what_it_lacks(
    tmp_path, monkeypatch, relation, ending
):
    _fake_npm(tmp_path, monkeypatch, ending=ending)
    repo, tree, project = _layout(tmp_path, "gates/pkg", relation)

    report = prepare_tree(repo, tree, _workspace(repo, stored=False))

    assert not report.ok
    assert f"{project}/node_modules" in report.describe_failure() or report.failed_step


def test_a_tree_the_copy_could_not_reach_is_reported_by_path(tmp_path, monkeypatch):
    # Nothing installs and nothing copies (git would commit the copy): the
    # check after preparation is what reports it, whatever the steps said.
    _fake_npm(tmp_path, monkeypatch, ending="installs")
    repo, tree, project = _layout(tmp_path, "gates/pkg", "shared")
    _write(tree, {".gitignore": ""})
    git(tree, "commit", "-qam", "stop ignoring node_modules")

    report = prepare_tree(repo, tree, _workspace(repo, stored=False))

    assert not report.ok
    assert report.missing == [f"{project}/node_modules"]
    assert f"{project}/node_modules" in report.describe_failure()
