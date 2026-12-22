"""Which ignore rule, if any, keeps a path out of a repository.

A file git ignores never reaches a branch however correctly an agent writes it,
and the stage that wrote it then reads as work not produced. Asking first names
the rule (its file and line) instead.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.services.git.git_subprocess import run_git


def ignoring_rule(repo_root: Path, relative: str) -> str | None:
    """The rule that ignores ``relative`` in ``repo_root``, as ``file:line:pattern``, or None.

    Decided by ``check-ignore -q`` alone: ``-v`` also prints a negated rule
    (``!keep.yaml``) that re-includes the path, with the same exit 0, so it is
    read only for the words once the path is known to be ignored. A tracked path
    is never ignored, whatever the rules say. Raises ValueError when git could
    not answer: "could not look" is not "nothing ignores it".
    """
    asked = run_git(
        ["check-ignore", "-q", "--", relative], cwd=repo_root, capture_output=True, text=True
    )
    if asked.returncode == 1:
        return None
    if asked.returncode != 0:
        raise ValueError(
            f"git check-ignore failed in {repo_root} for {relative}: "
            f"{(asked.stderr or '').strip() or f'exit {asked.returncode}'}"
        )
    named = run_git(
        ["check-ignore", "-v", "--", relative], cwd=repo_root, capture_output=True, text=True
    )
    if named.returncode != 0:
        raise ValueError(
            f"git check-ignore -v failed in {repo_root} for {relative}: "
            f"{(named.stderr or '').strip() or f'exit {named.returncode}'}"
        )
    return named.stdout.split("\t", 1)[0].strip()
