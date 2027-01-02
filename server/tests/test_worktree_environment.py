"""A fresh worktree gets its own Python environments, and a `.env` it can read.

Ticket runs met `No module named …` in blobert, loremaker and lore-eden trees
because nothing installed anything in a tree; agents improvised. These pin what
each repository shape is given, that a tree installs once per manifest state,
and that a failure is recorded where the doctor reads it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import AgentRun, Ticket, TicketState, Workspace, WorktreeSetupSource
from loregarden.services import worktree_environment
from loregarden.services.doctor import check_toolchain_installed
from loregarden.services.toolchain_links import link_ignored_toolchains, own_toolchain_links
from loregarden.services.worktree_environment import (
    WorktreeSetupStep,
    detected_steps,
    dump_setup_steps,
    provision_worktree,
    stamped_report,
)
from loregarden.services.worktree_service import WorktreeService
from sqlmodel import Session
from tests.worktree_helpers import git, make_repo, npm_lock


def _commit(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "files")


def _tree(repo: Path) -> Path:
    tree = repo.parent / f"tree-{len(list(repo.parent.iterdir()))}"
    git(repo, "worktree", "add", "-q", "--detach", str(tree))
    return tree


def _workspace(repo: Path, steps: list[WorktreeSetupStep] | None = None) -> Workspace:
    return Workspace(
        slug="env",
        name="env",
        repo_path=str(repo),
        worktree_setup_json=dump_setup_steps(steps or []),
    )


def _recorder(log: Path, *, exit_code: int = 0) -> WorktreeSetupStep:
    """A step that appends the environment it ran with to ``log``, then exits ``exit_code``."""
    script = (
        "import json, os, sys; "
        f"open({str(log)!r}, 'a').write(json.dumps(dict(os.environ)) + '\\n'); "
        f"sys.exit({exit_code})"
    )
    return WorktreeSetupStep(command=(sys.executable, "-c", script), env={"STEP_ONLY": "1"})


def _runs(log: Path) -> list[dict[str, str]]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_a_uv_project_syncs_its_lock_with_every_extra(tmp_path):
    repo = make_repo(tmp_path)
    _commit(repo, {"py/pyproject.toml": "[project]\nname='p'\n", "py/uv.lock": "version = 1\n"})

    steps = detected_steps(repo, _tree(repo))

    assert steps == [
        WorktreeSetupStep(dir="py", command=("uv", "sync", "--frozen", "--all-extras"))
    ]


def test_a_poetry_project_installs_into_the_tree_on_its_pinned_python(tmp_path):
    repo = make_repo(tmp_path)
    _commit(
        repo,
        {
            "server/pyproject.toml": "[tool.poetry]\nname='s'\n",
            "server/poetry.lock": "# lock\n",
            "server/.python-version": "3.10\n",
        },
    )

    steps = detected_steps(repo, _tree(repo))

    in_tree = {"POETRY_VIRTUALENVS_IN_PROJECT": "true"}
    assert steps == [
        WorktreeSetupStep(dir="server", command=("poetry", "env", "use", "3.10"), env=in_tree),
        WorktreeSetupStep(
            dir="server", command=("poetry", "install", "--no-interaction"), env=in_tree
        ),
    ]


def test_an_unlocked_project_is_installed_only_where_the_parent_installed_it(tmp_path):
    repo = make_repo(tmp_path)
    pyproject = "[project]\nname='p'\n[project.optional-dependencies]\nsql=['x']\ndev=['y']\n"
    _commit(
        repo, {"python/pyproject.toml": pyproject, "gates/pyproject.toml": "[project]\nname='g'\n"}
    )
    (repo / "python" / ".venv").mkdir()

    steps = detected_steps(repo, _tree(repo))

    assert steps == [
        WorktreeSetupStep(
            dir="python", command=("uv", "venv", "--seed", "--allow-existing", ".venv")
        ),
        WorktreeSetupStep(
            dir="python", command=("uv", "pip", "install", "--python", ".venv", "-e", ".[dev,sql]")
        ),
    ]


def test_a_repository_with_no_python_project_installs_nothing(tmp_path):
    repo = make_repo(tmp_path)
    tree = _tree(repo)

    report = provision_worktree(_workspace(repo), repo, tree)

    assert report.ok and report.source is WorktreeSetupSource.NONE and not report.steps


def test_stored_steps_replace_detection_and_run_without_the_servers_venv(tmp_path):
    repo = make_repo(tmp_path)
    _commit(repo, {"pyproject.toml": "[project]\nname='p'\n", "uv.lock": "version = 1\n"})
    log = tmp_path / "log.jsonl"
    tree = _tree(repo)

    with mock.patch.dict(
        "os.environ", {"VIRTUAL_ENV": "/server/.venv", "UV_PROJECT_ENVIRONMENT": "/x"}
    ):
        report = provision_worktree(_workspace(repo, [_recorder(log)]), repo, tree)

    assert report.ok and report.source is WorktreeSetupSource.WORKSPACE
    [ran] = _runs(log)
    assert "VIRTUAL_ENV" not in ran and "UV_PROJECT_ENVIRONMENT" not in ran
    assert ran["STEP_ONLY"] == "1"


def test_a_tree_installs_once_until_a_manifest_changes(tmp_path):
    repo = make_repo(tmp_path)
    _commit(repo, {"pyproject.toml": "[project]\nname='p'\n"})
    log = tmp_path / "log.jsonl"
    tree = _tree(repo)
    workspace = _workspace(repo, [_recorder(log)])

    first = provision_worktree(workspace, repo, tree)
    again = provision_worktree(workspace, repo, tree)
    (tree / "pyproject.toml").write_text("[project]\nname='p'\nversion='2'\n")
    changed = provision_worktree(workspace, repo, tree)

    assert first.ok and not first.reused
    assert again.reused
    assert not changed.reused
    assert len(_runs(log)) == 2


def test_a_failed_install_is_recorded_for_the_doctor_and_retried_later(tmp_path, isolated_db):
    repo = make_repo(tmp_path)
    log = tmp_path / "log.jsonl"
    tree = _tree(repo)
    workspace = _workspace(repo, [_recorder(log, exit_code=3), _recorder(log)])

    failed = provision_worktree(workspace, repo, tree)
    soon = provision_worktree(workspace, repo, tree)
    with mock.patch.object(worktree_environment.time, "time", return_value=failed.at + 601):
        later = provision_worktree(workspace, repo, tree)

    assert not failed.ok and failed.failed_step is not None
    assert failed.failed_step.returncode == 3
    assert len(failed.steps) == 1  # stopped at the failure
    assert soon.reused
    assert not later.reused
    assert len(_runs(log)) == 2
    assert stamped_report(tree) == later
    with Session(isolated_db) as session:
        finding = check_toolchain_installed(session, workspace, tree)
    assert finding.status.value == "fail"
    assert "exit 3" in finding.finding


def test_a_missing_installer_is_a_failure_not_a_crash(tmp_path):
    repo = make_repo(tmp_path)
    step = WorktreeSetupStep(command=("no-such-installer-xyz", "sync"))

    report = provision_worktree(_workspace(repo, [step]), repo, _tree(repo))

    assert not report.ok
    assert report.failed_step is not None and report.failed_step.returncode == 127


def test_a_stored_step_may_not_leave_the_tree(tmp_path):
    repo = make_repo(tmp_path)
    step = WorktreeSetupStep(dir="../..", command=("true",))

    report = provision_worktree(_workspace(repo, [step]), repo, _tree(repo))

    assert not report.ok and "leaves the tree" in report.describe_failure()


@pytest.fixture(name="env_repo")
def env_repo_fixture(tmp_path):
    """loremaker's shape: a tracked template, an ignored local `.env` beside it."""
    repo = make_repo(tmp_path)
    _commit(
        repo,
        {
            ".gitignore": ".env\n",
            ".env.tmpl": "SECRET=\n",
            "client/.env.tmpl": "API=\n",
            "client/.env.local": "tracked=1\n",
        },
    )
    (repo / ".env").write_text("SECRET=s\n")
    (repo / "client" / ".env").write_text("API=a\n")
    return repo


def test_an_ignored_env_file_is_linked_and_not_counted_as_work(env_repo):
    tree = _tree(env_repo)

    link_ignored_toolchains(env_repo, tree)

    assert (tree / ".env").is_symlink() and (tree / ".env").read_text() == "SECRET=s\n"
    assert (tree / "client" / ".env").read_text() == "API=a\n"
    assert git(tree, "status", "--porcelain").stdout == ""
    assert own_toolchain_links(tree) == frozenset()  # ignored: git never lists it


def test_an_env_file_the_parent_does_not_ignore_is_not_linked(tmp_path):
    repo = make_repo(tmp_path)
    _commit(repo, {".env.example": "A=\n"})
    (repo / ".env").write_text("A=untracked-not-ignored\n")
    tree = _tree(repo)

    link_ignored_toolchains(repo, tree)

    assert not (tree / ".env").exists()


def test_a_ticket_tree_is_provisioned_when_cut_and_when_handed_back(tmp_path, isolated_db):
    repo = make_repo(tmp_path)
    _commit(repo, {"pyproject.toml": "[project]\nname='p'\n"})
    log = tmp_path / "log.jsonl"
    with Session(isolated_db) as session:
        workspace = _workspace(repo, [_recorder(log)])
        session.add(workspace)
        session.commit()
        ticket = Ticket(
            external_id="env-1",
            workspace_id=workspace.id,
            title="t",
            state=TicketState.IN_PROGRESS,
            branch="loregarden/env-1",
        )
        session.add(ticket)
        session.commit()
        run = AgentRun(run_code="r", ticket_id=ticket.id, workspace_id=workspace.id, agent_id="a")
        session.add(run)
        session.commit()
        service = WorktreeService(session, repo_path=str(repo))

        cut = service.get_or_create_for_ticket(ticket, run.id)
        assert cut is not None
        tree = Path(cut.worktree_path)
        (tree / "pyproject.toml").write_text("[project]\nname='p'\nversion='2'\n")
        service.get_or_create_for_ticket(ticket, run.id)

    assert len(_runs(log)) == 2
    assert stamped_report(tree) is not None


def test_provisioning_asks_git_nothing_the_links_did_not_already_ask(tmp_path):
    """The per-stage git ceiling (`test_stage_git_snapshot`) has no room for a
    second manifest listing or a `rev-parse` for the record's path: detection
    and the record ride on the one listing `link_ignored_toolchains` made."""
    repo = make_repo(tmp_path)
    _commit(repo, {"pyproject.toml": "[project]\nname='p'\n", "client/package.json": "{}\n"})
    log = tmp_path / "log.jsonl"
    tree = _tree(repo)
    link_ignored_toolchains(repo, tree)

    real_run = subprocess.run

    def no_git(argv, *args, **kwargs):
        assert argv[0] != "git", f"provisioning asked git: {argv}"
        return real_run(argv, *args, **kwargs)

    with mock.patch.object(subprocess, "run", side_effect=no_git):
        report = provision_worktree(_workspace(repo, [_recorder(log)]), repo, tree)
        detected = detected_steps(repo, tree)

    assert report.ok and len(_runs(log)) == 1
    assert detected == []  # unlocked, and the parent never made a .venv


_NPM_CI = ("npm", "ci", "--prefer-offline", "--no-audit", "--no-fund")


def _node_repo(tmp_path: Path, *, installed: bool = True) -> Path:
    repo = make_repo(tmp_path)
    _commit(repo, {"ts/package.json": '{"name": "p"}\n', "ts/package-lock.json": npm_lock(dep="1")})
    if installed:
        (repo / "ts" / "node_modules" / "dep").mkdir(parents=True)
        (repo / "ts" / "node_modules" / ".package-lock.json").write_text(npm_lock(dep="1"))
    return repo


def test_a_node_lockfile_the_parent_shares_installs_nothing_beyond_the_clone(tmp_path):
    repo = _node_repo(tmp_path)

    assert detected_steps(repo, _tree(repo)) == []


def test_a_lockfile_that_lists_no_package_is_owed_no_install(tmp_path):
    # npm installs nothing for one, not even an empty node_modules, so a check
    # wanting the directory reported a missing install nobody could provide.
    repo = make_repo(tmp_path)
    nothing = '{"lockfileVersion": 3, "packages": {"": {"name": "p"}}}\n'
    _commit(repo, {"ts/package.json": '{"name": "p"}\n', "ts/package-lock.json": nothing})
    tree = _tree(repo)

    report = provision_worktree(_workspace(repo), repo, tree)

    assert detected_steps(repo, tree) == []
    assert report.ok and report.missing == []


def test_a_node_lockfile_that_differs_from_the_parents_is_installed_in_the_tree(tmp_path):
    # lor-extract-lore-36 added tsup on its branch; the clone of main's
    # node_modules lacked it, and its landing failed `tsup: command not found`.
    repo = _node_repo(tmp_path)
    tree = _tree(repo)
    (tree / "ts" / "package-lock.json").write_text(npm_lock(dep="1", tsup="8"))
    git(tree, "commit", "-qam", "add a dependency")

    assert detected_steps(repo, tree) == [WorktreeSetupStep(dir="ts", command=_NPM_CI)]


def test_an_install_the_parent_pulled_past_is_not_copied_and_says_so(tmp_path, caplog):
    # lor-what-new-68: lore-eden's checkout had pulled a lockfile naming tsup and
    # never installed it. Both lockfiles matched, so every tree got the old install.
    repo = _node_repo(tmp_path)
    _commit(repo, {".gitignore": "node_modules/\n"})
    _commit(repo, {"ts/package-lock.json": npm_lock(dep="1", tsup="8")})
    tree = _tree(repo)

    link_ignored_toolchains(repo, tree)

    assert not (tree / "ts" / "node_modules").exists()
    assert "`npm ci` in" in caplog.text and str(repo / "ts") in caplog.text
    assert detected_steps(repo, tree) == [WorktreeSetupStep(dir="ts", command=_NPM_CI)]


def _npm_that_empties_first(bin_dir: Path) -> None:
    """An `npm` that starts as the real `npm ci` does: it empties `node_modules`, link or not."""
    bin_dir.mkdir()
    stub = bin_dir / "npm"
    stub.write_text(
        "#!/bin/sh\nrm -rf node_modules/* node_modules/.package-lock.json\n"
        "[ ! -L node_modules ] || rm node_modules\n"
        "mkdir -p node_modules/own && cp package-lock.json node_modules/.package-lock.json\n"
    )
    stub.chmod(0o755)


def test_installing_in_a_tree_with_an_old_link_leaves_the_parents_install_alone(
    tmp_path, monkeypatch
):
    # lg-hive-workplace-900: its lockfile differed from the primary's, so its
    # old link was not swapped for a clone, and `npm ci` emptied the primary.
    repo = _node_repo(tmp_path)
    (repo / ".git" / "info" / "exclude").write_text("node_modules\n")
    tree = _tree(repo)
    (tree / "ts" / "package-lock.json").write_text(npm_lock(dep="2"))
    git(tree, "commit", "-qam", "add a dependency")
    link = tree / "ts" / "node_modules"
    link.symlink_to(repo / "ts" / "node_modules")
    _npm_that_empties_first(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")

    link_ignored_toolchains(repo, tree)
    report = provision_worktree(_workspace(repo), repo, tree)

    assert report.ok, report.describe_failure()
    assert (repo / "ts" / "node_modules" / "dep").is_dir()
    assert not link.is_symlink() and (link / "own").is_dir()


def test_a_node_project_the_parent_never_installed_is_installed_from_its_own_lockfile(tmp_path):
    # A lockfile is a declaration; whether the parent checkout happens to hold
    # an install does not decide whether the tree gets one.
    repo = _node_repo(tmp_path, installed=False)

    assert detected_steps(repo, _tree(repo)) == [WorktreeSetupStep(dir="ts", command=_NPM_CI)]


def test_a_moved_node_project_is_installed_at_its_new_path(tmp_path):
    # lor-what-new-60 moved gates/ to gates/lore_eden_gates/; the parent had an
    # install only at the old path, and the landing ran without a parser.
    repo = _node_repo(tmp_path)
    tree = _tree(repo)
    git(tree, "mv", "ts", "moved")
    git(tree, "commit", "-qm", "move the project")

    assert detected_steps(repo, tree) == [WorktreeSetupStep(dir="moved", command=_NPM_CI)]


def test_an_unlocked_projects_declared_build_requirements_go_into_its_venv(tmp_path):
    # A `uv venv` has no setuptools; lor-what-new-60's wheel-build tests needed
    # the `setuptools>=68` its pyproject declares.
    repo = make_repo(tmp_path)
    _commit(
        repo,
        {
            "python/pyproject.toml": (
                '[build-system]\nrequires = ["setuptools>=68", "wheel"]\n'
                '[project]\nname = "p"\nversion = "0"\n'
                "[project.optional-dependencies]\ndev = []\n"
            )
        },
    )
    (repo / "python" / ".venv").mkdir()

    install = ("uv", "pip", "install", "--python", ".venv")
    assert detected_steps(repo, _tree(repo)) == [
        WorktreeSetupStep(
            dir="python", command=("uv", "venv", "--seed", "--allow-existing", ".venv")
        ),
        WorktreeSetupStep(dir="python", command=(*install, "setuptools>=68", "wheel")),
        WorktreeSetupStep(dir="python", command=(*install, "-e", ".[dev]")),
    ]
