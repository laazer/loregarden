"""The checks a repository asks the merge queue to run on this machine.

``.loregarden/merge-checks.yaml`` names them. A repository that commits one is
judged by these commands instead of by GitHub's checks, which is what lets a
private repository with no Actions minutes use the queue:

    checks:
      - name: Backend
        command: ["bash", "scripts/test.sh"]
        cwd: backend
        paths: ["backend/*"]
        footprint: stack
        timeout_minutes: 30

Only ``name`` and ``command`` are required. A command passes when it exits 0. It
runs in a throwaway checkout of the staged commit whose dependencies are already
installed (`tree_preparation`), so no check needs an install step. Checks run
one at a time in file order, and the first failure stops the entry: put the
quick ones first.

``paths`` runs a check only when the change touches a matching file, and
``ignore_paths`` skips it when every changed file matches. Both are globs over
repository-relative paths, and ``*`` crosses directories, as in ``review.yaml``.

``{base}`` in a command is the commit the change was staged on, ``{worktree}``
the checkout, and ``{loregarden}`` loregarden's own checkout, for its gates.

The file is read from the staged commit, not from the workspace's checkout: a
pull request that changes its checks is judged by the changed ones, as GitHub
judges a changed workflow, and an uncommitted edit changes nothing.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

import yaml
from loregarden.models.domain import DockerFootprint
from loregarden.services.git.git_subprocess import run_git
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

CONFIG_FILE = ".loregarden/merge-checks.yaml"
#: What the hosted jobs these replace were allowed.
DEFAULT_TIMEOUT_MINUTES = 30


class MergeChecksInvalid(ValueError):
    """The declaration cannot be used; the message says why."""


class MergeCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    command: list[str] = Field(min_length=1)
    #: Where the command runs, relative to the checkout.
    cwd: str = ""
    paths: list[str] = Field(default_factory=list)
    ignore_paths: list[str] = Field(default_factory=list)
    #: What the command reserves on the machine's capacity ledger while it runs.
    footprint: DockerFootprint = DockerFootprint.STACK
    #: Counted from when the command starts; time in line for capacity is free.
    timeout_minutes: int = Field(default=DEFAULT_TIMEOUT_MINUTES, gt=0)

    @field_validator("footprint")
    @classmethod
    def _names_a_size(cls, value: DockerFootprint) -> DockerFootprint:
        if value in (DockerFootprint.NONE, DockerFootprint.CUSTOM):
            raise ValueError(f"{value.value!r} reserves nothing; name a size")
        return value

    @field_validator("cwd")
    @classmethod
    def _inside_the_checkout(cls, value: str) -> str:
        path = PurePosixPath(value)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError(f"{value!r} must be a path inside the repository")
        return value

    def covers(self, changed: list[str]) -> bool:
        """Whether a change to ``changed`` is one this check has something to say about."""
        reached = [name for name in changed if not _matches(name, self.ignore_paths)]
        if self.paths:
            return any(_matches(name, self.paths) for name in reached)
        return bool(reached) or not self.ignore_paths


class MergeChecks(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checks: list[MergeCheck] = Field(min_length=1)

    @field_validator("checks")
    @classmethod
    def _names_are_distinct(cls, value: list[MergeCheck]) -> list[MergeCheck]:
        names = [check.name for check in value]
        repeated = sorted({name for name in names if names.count(name) > 1})
        if repeated:
            raise ValueError(f"names repeat: {', '.join(repeated)}")
        return value


def _matches(name: str, globs: list[str]) -> bool:
    return any(fnmatchcase(name, glob) for glob in globs)


def _git(repo_root: Path, *args: str) -> str:
    try:
        result = run_git(
            list(args), cwd=str(repo_root), check=False, capture_output=True, text=True
        )
    except OSError as exc:
        raise MergeChecksInvalid(f"git did not run in {repo_root}: {exc}") from exc
    if result.returncode != 0:
        words = (result.stderr or result.stdout or "").strip()
        raise MergeChecksInvalid(f"git {args[0]} failed: {words or result.returncode}")
    return result.stdout


def checks_at(repo_root: Path, commit: str) -> MergeChecks | None:
    """The checks ``commit`` declares; None when it declares none.

    Raises `MergeChecksInvalid` for a file that cannot be used, so a typo in it
    never reads as "no local checks" and falls back to GitHub's.
    """
    if not _git(repo_root, "ls-tree", "--name-only", commit, "--", CONFIG_FILE).strip():
        return None
    try:
        raw = yaml.safe_load(_git(repo_root, "show", f"{commit}:{CONFIG_FILE}"))
        return MergeChecks.model_validate(raw)
    except yaml.YAMLError as exc:
        raise MergeChecksInvalid(f"not valid YAML: {' '.join(str(exc).split())}") from exc
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(part) for part in error['loc']) or 'the file'}: {error['msg']}"
            for error in exc.errors()
        ]
        raise MergeChecksInvalid("; ".join(problems)) from exc


def changed_files(repo_root: Path, base: str, commit: str) -> list[str]:
    """Every path ``commit`` changes from ``base``, a rename counting as both its names."""
    listed = _git(repo_root, "diff", "--name-only", "--no-renames", "-z", base, commit)
    return [name for name in listed.split("\0") if name]
