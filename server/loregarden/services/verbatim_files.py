"""Files no fixer may rewrite, as `.gitattributes` declares them.

A fix-capable gate (a formatter, `ruff --fix`, an end-of-file fixer) run over a
recorded fixture or snapshot changes the bytes a test compares against, and the
damage reads as a test failure on someone else's branch. The boundary is
declared once, where every tool already reads it: a path whose `text` attribute
is unset (`-text`, or `binary`, which implies it). git then never normalizes
it, and the gate autofix guards it here: every such file's bytes are taken
before the fixers run and put back after, and the output names each one a fixer
touched. The pre-commit fixer (`format-staged.sh`) asks git the same question
and passes such files to no fixer at all.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from loregarden.services.git.git_subprocess import run_git
from loregarden.services.own_tree_files import excluding_own_files


class VerbatimUnreadable(RuntimeError):
    """git could not say which files are byte-exact, so nothing may be fixed."""


@dataclass(frozen=True)
class VerbatimSnapshot:
    root: Path
    contents: dict[str, bytes] = field(default_factory=dict)


def verbatim_paths(root: Path) -> list[str]:
    """Every tracked or untracked (not ignored) path under `root` with `text` unset."""
    listed = run_git(
        [
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            *excluding_own_files(root),
        ],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if listed.returncode != 0:
        error = listed.stderr.decode(errors="replace")
        # Outside a repository git reads no .gitattributes, so nothing is declared.
        if "not a git repository" in error:
            return []
        raise VerbatimUnreadable(f"git ls-files failed: {error}")
    if not listed.stdout:
        return []
    attrs = run_git(
        ["check-attr", "-z", "--stdin", "text"],
        cwd=root,
        input=listed.stdout,
        capture_output=True,
        check=False,
    )
    if attrs.returncode != 0:
        raise VerbatimUnreadable(f"git check-attr failed: {attrs.stderr.decode(errors='replace')}")
    fields = attrs.stdout.decode(errors="surrogateescape").split("\0")
    return [
        fields[i]
        for i in range(0, len(fields) - 2, 3)
        if fields[i + 1] == "text" and fields[i + 2] == "unset"
    ]


def snapshot(root: Path) -> VerbatimSnapshot:
    """The bytes of every byte-exact file, before a fixer can touch them."""
    contents = {}
    for rel in verbatim_paths(root):
        path = root / rel
        if path.is_file() and not path.is_symlink():
            contents[rel] = path.read_bytes()
    return VerbatimSnapshot(root=root, contents=contents)


def restore(taken: VerbatimSnapshot) -> list[str]:
    """Put back every byte-exact file a fixer changed or removed; the paths restored."""
    restored = []
    for rel, original in taken.contents.items():
        path = taken.root / rel
        if path.is_file() and path.read_bytes() == original:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(original)
        restored.append(rel)
    return restored
