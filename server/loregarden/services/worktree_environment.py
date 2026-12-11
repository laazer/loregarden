"""Provisioning a fresh worktree's language environments: what git never puts in one.

A worktree is created without any ignored directory. `toolchain_links` covers
node dependencies by linking the parent's `node_modules`. A Python environment
cannot be linked that way: its editable install points at the parent checkout's
source, so a ticket's tests would import main's code instead of its own. So
every tree installs its own, from the lockfile it tracks. Before this, nothing
did. In the 30 days to 2026-12-10, ticket runs met `No module named …` in 28
blobert runs (PIL, numpy), 31 loremaker runs and 29 lore-eden runs (bcrypt,
structlog), each one an agent finding an empty tree and improvising.

What runs, per directory with a tracked ``pyproject.toml``:

- a tracked ``uv.lock``: ``uv sync --frozen --all-extras``;
- a tracked ``poetry.lock``: ``poetry install``, with the environment kept in
  the tree (``.venv``) so removing the tree removes it, and ``poetry env use``
  first when a ``.python-version`` pins the interpreter;
- neither, where the parent checkout keeps a ``.venv`` beside it: a ``uv venv``
  and an editable install with every extra, which is how such a ``.venv`` is
  made. A project the parent never installed is not one its gates run.

A workspace whose repository needs something else stores its own steps
(`Workspace.worktree_setup_json`), and they replace the detected ones whole.

Each tree records what it last installed (`_STAMP`, in the tree's own git
directory, so git never sees it and removing the tree removes it). A tree
handed back to a later stage installs again only when a manifest or the steps
changed, or when the last attempt failed and `_RETRY_FAILED_AFTER` has passed.
A failed install leaves the tree usable and says so: a warning here, and the
record `stamped_report` reads back for `loregarden_doctor`.
"""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import tomllib
from loregarden.agents.cli_invocation import SERVER_VENV_ENV_VARS
from loregarden.models.domain import Workspace, WorktreeSetupSource
from loregarden.services.git.git_subprocess import without_git_bindings
from loregarden.services.toolchain_links import ManifestListingFailed, git_dir, tracked_manifests
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

logger = logging.getLogger(__name__)

_PYPROJECT = "pyproject.toml"
_UV_LOCK = "uv.lock"
_POETRY_LOCK = "poetry.lock"
_PYTHON_VERSION = ".python-version"
_VENV = ".venv"
_STAMP = "loregarden-environment.json"

#: One step's budget. A cold `poetry install` of loremaker is the slowest
#: realistic case; a warm `uv sync` takes seconds.
# ceiling: a single install step running past 900s — upgrade: provision in the background and gate the first stage on it
_STEP_TIMEOUT_SECONDS = 900
#: A failed install is retried no sooner than this on hand-back: a network
#: blip is retryable, but every stage of a ticket paying a failing install
#: again is not.
_RETRY_FAILED_AFTER_SECONDS = 600
_OUTPUT_TAIL_CHARS = 2000

#: The interpreter and project bindings the server's own environment carries
#: (it runs under `uv run`). Inherited, `uv sync` and `poetry install` would
#: install into loregarden's venv instead of the tree's.
_FOREIGN_ENV_VARS = frozenset(
    {*SERVER_VENV_ENV_VARS, "UV_PROJECT_ENVIRONMENT", "UV_PROJECT", "POETRY_ACTIVE"}
)


class WorktreeSetupStep(BaseModel):
    """One command that provisions a fresh tree, run without a shell."""

    model_config = ConfigDict(extra="forbid", frozen=True, use_attribute_docstrings=True)

    dir: str = ""
    """Where to run it, relative to the tree's root; "" is the root."""
    command: tuple[str, ...] = Field(min_length=1)
    """The argv, e.g. ["uv", "sync", "--frozen", "--extra", "dev"]."""
    env: dict[str, str] = Field(default_factory=dict)
    """Variables set for this step only."""

    def runs_in(self, tree: Path) -> Path:
        target = (tree / self.dir).resolve()
        if not target.is_relative_to(tree.resolve()):
            raise ValueError(f"setup step dir {self.dir!r} leaves the tree")
        return target


_STEPS = TypeAdapter(list[WorktreeSetupStep])


def parse_setup_steps(raw: str) -> list[WorktreeSetupStep]:
    """A workspace's stored steps. Raises `ValidationError` on a malformed column."""
    return _STEPS.validate_json(raw or "[]")


def dump_setup_steps(steps: list[WorktreeSetupStep]) -> str:
    return _STEPS.dump_json(steps).decode()


class StepOutcome(BaseModel):
    dir: str
    command: tuple[str, ...]
    returncode: int
    seconds: float
    output_tail: str = ""


class EnvironmentReport(BaseModel):
    """What provisioning a tree did. ``ok`` is false only when a step failed."""

    ok: bool
    fingerprint: str = ""
    source: WorktreeSetupSource = WorktreeSetupSource.NONE
    steps: list[StepOutcome] = Field(default_factory=list)
    reused: bool = False
    """True when the tree's record already covered these steps and nothing ran."""
    detail: str = ""
    at: float = 0.0

    @property
    def failed_step(self) -> StepOutcome | None:
        return next((step for step in self.steps if step.returncode != 0), None)

    def describe_failure(self) -> str:
        """What failed, in words an operator acts on; "" when nothing did."""
        if self.ok:
            return ""
        failed = self.failed_step
        if failed is None:
            return f"the tree's environment could not be planned: {self.detail}"
        return (
            f"installing the tree's environment failed at `{' '.join(failed.command)}` in "
            f"{failed.dir or '.'} (exit {failed.returncode}): {failed.output_tail}"
        )


@dataclass(frozen=True)
class _Plan:
    steps: list[WorktreeSetupStep]
    source: WorktreeSetupSource
    manifests: list[Path]


def provision_worktree(workspace: Workspace, repo_path: Path, tree: Path) -> EnvironmentReport:
    """Install ``tree``'s language environments, unless its record says they are current."""
    try:
        plan = _plan(workspace, repo_path, tree)
    except (ValidationError, ValueError) as exc:
        logger.warning(
            "Workspace %s has unusable worktree setup steps; %s was not provisioned: %s",
            workspace.slug,
            tree,
            exc,
        )
        return EnvironmentReport(
            ok=False, source=WorktreeSetupSource.WORKSPACE, detail=str(exc), at=time.time()
        )
    except ManifestListingFailed as exc:
        logger.warning("Could not tell what %s needs installed, so nothing was: %s", tree, exc)
        return EnvironmentReport(
            ok=False, source=WorktreeSetupSource.DETECTED, detail=str(exc), at=time.time()
        )
    if not plan.steps:
        return EnvironmentReport(ok=True, source=WorktreeSetupSource.NONE, at=time.time())
    fingerprint = _fingerprint(plan)
    stamp_path = _stamp_path(tree)
    previous = _read_stamp(stamp_path)
    if previous is not None and previous.fingerprint == fingerprint:
        if previous.ok or time.time() - previous.at < _RETRY_FAILED_AFTER_SECONDS:
            return previous.model_copy(update={"reused": True})
    report = _run(plan, tree, fingerprint)
    if stamp_path is not None:
        try:
            stamp_path.write_text(report.model_dump_json(), encoding="utf-8")
        except OSError:
            logger.warning(
                "Could not record %s's environment at %s; the next stage installs again",
                tree,
                stamp_path,
                exc_info=True,
            )
    failed = report.failed_step
    if failed is not None:
        logger.warning(
            "Provisioning worktree %s failed at `%s` in %s (exit %s); its gates and tests "
            "will report for themselves. Output:\n%s",
            tree,
            " ".join(failed.command),
            failed.dir or ".",
            failed.returncode,
            failed.output_tail,
        )
    return report


def stamped_report(tree: Path) -> EnvironmentReport | None:
    """What ``tree`` last recorded installing; None when it never recorded anything."""
    return _read_stamp(_stamp_path(tree))


def detected_steps(repo_path: Path, tree: Path) -> list[WorktreeSetupStep]:
    """The steps ``tree``'s tracked lockfiles call for, ignoring any stored override."""
    return _detected(repo_path, tree).steps


def _plan(workspace: Workspace, repo_path: Path, tree: Path) -> _Plan:
    stored = parse_setup_steps(workspace.worktree_setup_json)
    if stored:
        for step in stored:
            step.runs_in(tree)
        manifests = [
            tree / step.dir / name
            for step in stored
            for name in (_PYPROJECT, _UV_LOCK, _POETRY_LOCK, _PYTHON_VERSION)
        ]
        return _Plan(steps=stored, source=WorktreeSetupSource.WORKSPACE, manifests=manifests)
    return _detected(repo_path, tree)


def _detected(repo_path: Path, tree: Path) -> _Plan:
    steps: list[WorktreeSetupStep] = []
    manifests: list[Path] = []
    tracked = set(_tracked(tree, (_PYPROJECT, _UV_LOCK, _POETRY_LOCK, _PYTHON_VERSION)))
    for pyproject in sorted(path for path in tracked if Path(path).name == _PYPROJECT):
        project = Path(pyproject).parent
        found = _project_steps(project, tracked, repo_path, tree)
        if found:
            steps.extend(found)
            manifests.extend(
                tree / project / name
                for name in (_PYPROJECT, _UV_LOCK, _POETRY_LOCK, _PYTHON_VERSION)
            )
    return _Plan(
        steps=steps,
        source=WorktreeSetupSource.DETECTED if steps else WorktreeSetupSource.NONE,
        manifests=manifests,
    )


def _project_steps(
    project: Path, tracked: set[str], repo_path: Path, tree: Path
) -> list[WorktreeSetupStep]:
    where = "" if str(project) == "." else str(project)
    if str(project / _UV_LOCK) in tracked:
        return [WorktreeSetupStep(dir=where, command=("uv", "sync", "--frozen", "--all-extras"))]
    if str(project / _POETRY_LOCK) in tracked:
        in_tree = {"POETRY_VIRTUALENVS_IN_PROJECT": "true"}
        steps = []
        pinned = tree / project / _PYTHON_VERSION
        if str(project / _PYTHON_VERSION) in tracked and pinned.is_file():
            version = pinned.read_text(encoding="utf-8").strip()
            if version:
                steps.append(
                    WorktreeSetupStep(
                        dir=where, command=("poetry", "env", "use", version), env=in_tree
                    )
                )
        steps.append(
            WorktreeSetupStep(
                dir=where, command=("poetry", "install", "--no-interaction"), env=in_tree
            )
        )
        return steps
    if not (repo_path / project / _VENV).is_dir():
        return []
    extras = _extras(tree / project / _PYPROJECT)
    target = f".[{','.join(extras)}]" if extras else "."
    return [
        WorktreeSetupStep(dir=where, command=("uv", "venv", "--allow-existing", _VENV)),
        WorktreeSetupStep(
            dir=where, command=("uv", "pip", "install", "--python", _VENV, "-e", target)
        ),
    ]


class _ProjectTable(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    optional_dependencies: dict[str, list[str]] = Field(
        default_factory=dict, alias="optional-dependencies"
    )


class _Pyproject(BaseModel):
    model_config = ConfigDict(extra="ignore")

    project: _ProjectTable = Field(default_factory=_ProjectTable)


def _extras(pyproject: Path) -> list[str]:
    try:
        parsed = _Pyproject.model_validate(tomllib.loads(pyproject.read_text(encoding="utf-8")))
    except (OSError, tomllib.TOMLDecodeError, ValidationError):
        logger.warning(
            "Could not read extras from %s; installing it without them", pyproject, exc_info=True
        )
        return []
    return sorted(parsed.project.optional_dependencies)


def _tracked(tree: Path, names: tuple[str, ...]) -> list[str]:
    """The tracked files named ``names``, from the one manifest listing a tree shares.

    `toolchain_links.tracked_manifests` lists node, `.env` and Python manifests in
    a single cached `git ls-files`, so detection adds no git call to a stage.
    Raises `ManifestListingFailed` when git cannot answer.
    """
    return [
        path
        for path in tracked_manifests(tree)
        if Path(path).name in names and _VENV not in Path(path).parts
    ]


def _fingerprint(plan: _Plan) -> str:
    digest = hashlib.sha256(dump_setup_steps(plan.steps).encode())
    for manifest in sorted(set(plan.manifests)):
        digest.update(str(manifest.name).encode())
        try:
            digest.update(manifest.read_bytes())
        except (
            FileNotFoundError
        ):  # silent-ok: an absent optional manifest is part of the fingerprint as absence
            digest.update(b"\0absent")
    return digest.hexdigest()


def _run(plan: _Plan, tree: Path, fingerprint: str) -> EnvironmentReport:
    outcomes: list[StepOutcome] = []
    for step in plan.steps:
        outcome = _run_step(step, tree)
        outcomes.append(outcome)
        if outcome.returncode != 0:
            break
    ok = all(outcome.returncode == 0 for outcome in outcomes)
    return EnvironmentReport(
        ok=ok, fingerprint=fingerprint, source=plan.source, steps=outcomes, at=time.time()
    )


def _step_env(step: WorktreeSetupStep) -> dict[str, str]:
    env = {k: v for k, v in without_git_bindings(os.environ).items() if k not in _FOREIGN_ENV_VARS}
    env.update(step.env)
    return env


def _run_step(step: WorktreeSetupStep, tree: Path) -> StepOutcome:
    started = time.monotonic()
    cwd = step.runs_in(tree)
    try:
        done = subprocess.run(  # noqa: S603 - argv from the repo's lockfiles or the operator's stored steps, no shell
            list(step.command),
            cwd=str(cwd),
            env=_step_env(step),
            capture_output=True,
            text=True,
            timeout=_STEP_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as exc:
        return _outcome(step, started, 127, f"{step.command[0]} is not installed: {exc}")
    except subprocess.TimeoutExpired:
        return _outcome(step, started, 124, f"timed out after {_STEP_TIMEOUT_SECONDS}s")
    return _outcome(step, started, done.returncode, (done.stdout or "") + (done.stderr or ""))


def _outcome(step: WorktreeSetupStep, started: float, code: int, output: str) -> StepOutcome:
    return StepOutcome(
        dir=step.dir,
        command=step.command,
        returncode=code,
        seconds=round(time.monotonic() - started, 2),
        output_tail=output.strip()[-_OUTPUT_TAIL_CHARS:],
    )


def _stamp_path(tree: Path) -> Path | None:
    """Where ``tree`` keeps its record: its own git directory, read without asking git."""
    gitdir = git_dir(tree)
    if gitdir is None:
        logger.warning(
            "Could not read %s's git directory; its environment record is not kept", tree
        )
        return None
    return gitdir / _STAMP


def _read_stamp(path: Path | None) -> EnvironmentReport | None:
    if path is None or not path.is_file():
        return None
    try:
        return EnvironmentReport.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError):
        logger.warning("Unreadable environment record %s; installing again", path, exc_info=True)
        return None
