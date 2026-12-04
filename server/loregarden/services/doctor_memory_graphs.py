"""The doctor's answer to "which memory graph will make the next snapshot fail?"

Its own module, following `doctor_docker`: `doctor.py` is environment checks
that shell out to git or stat the tree, and this one reaches the iCloud Obsidian
vault the memory graphs live in.

What it is actually for. `loregarden sandbox snapshot` copies a measured 8.11 GB
ticket database in about four minutes, and only then reaches the memory graphs.
A graph that exists and is not a SQLite database used to kill the whole run at
that point with one line of SQLite wording — the snapshot now names it and
carries on, but the operator still spent the four minutes. This is the thing
that answers the question before any of it is spent.

Read-only by construction. It sniffs 16 bytes through
`services.sqlite_header.sniff_sqlite_header`, as `review_kit._sniff_image` does
for a screenshot, and never calls `sqlite3.connect` — which CREATES the file it
is pointed at, and is exactly how the original defect manufactured a zero-byte
`memory.db`. A diagnostic that changes what it diagnoses is not one.

Deliberately NOT in `DISPATCH_PREFLIGHT_CHECKS`. It stats an iCloud path, and
`doctor_docker`'s own docstring already records that a preflight adding a second
to every dispatch is a preflight somebody turns off.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.config import resolved_memory_sqlite_path
from loregarden.models.domain import DoctorCheck, DoctorFinding, DoctorStatus, Workspace
from loregarden.services.sqlite_header import sniff_sqlite_header
from sqlmodel import Session, select

#: The base `memory.db`'s label where a workspace slug would go. An unreadable
#: base graph breaks every workspace's snapshot rather than one.
BASE_GRAPH_LABEL = "the base graph"


def _candidates(base: Path) -> list[tuple[str, Path]]:
    """Every graph file that EXISTS under the memory root, base included.

    Existence rather than `is_file()`: a directory where `memory.db` should be
    is a graph that cannot be read, which is one of the two things this FAILs on.
    """
    found: list[tuple[str, Path]] = []
    if base.exists():
        found.append((BASE_GRAPH_LABEL, base))
    root = base.parent
    if root.is_dir():
        for child in sorted(root.iterdir()):
            graph = child / base.name
            if child.is_dir() and graph.exists():
                found.append((child.name, graph))
    return found


def _workspaces_without_a_graph(session: Session, base: Path) -> int:
    """`Workspace` rows whose `<root>/<slug>/memory.db` is not there.

    This is what the check has a `Session` for. The snapshot service counts
    *directories* under the memory root and must not grow a session to do
    otherwise; these are rows, and the two numbers are deliberately different
    things with deliberately different wordings.
    """
    slugs = session.exec(select(Workspace.slug)).all()
    return sum(1 for slug in slugs if not (base.parent / slug / base.name).exists())


def check_memory_graphs_readable(
    session: Session, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    """Whether every memory graph that exists can be read, before a snapshot is spent.

    `workspace` and `repo_root` are unused: the memory root belongs to the
    machine, not to a workspace, and `CHECKS` runs once per workspace — so
    scoping to `workspace.slug` would report a clean bill for every workspace
    but the broken one. The signature is the table's, exactly as
    `doctor_docker.check_docker_capacity`'s is.

    Having no graph is a PASS and never a WARN. Five of the live ten workspaces
    have no graph directory at all, so a WARN on absence would be permanently
    yellow, and a check that is always yellow is a check the operator stops
    reading.
    """
    base = resolved_memory_sqlite_path()
    if base is None:
        return DoctorFinding(
            check=DoctorCheck.MEMORY_GRAPHS_READABLE,
            status=DoctorStatus.PASS,
            finding=(
                "No memory graph is configured (LOREGARDEN_MEMORY_SQLITE_URL is unset), so a "
                "sandbox snapshot has nothing to copy and cannot be stopped by one."
            ),
        )

    unreadable = [
        (label, path, reason)
        for label, path in _candidates(base)
        if (reason := sniff_sqlite_header(path))
    ]
    if unreadable:
        named = "; ".join(f"{label} at {path} — {reason}" for label, path, reason in unreadable)
        removes = "; ".join(f"rm {path}" for _label, path, _reason in unreadable)
        return DoctorFinding(
            check=DoctorCheck.MEMORY_GRAPHS_READABLE,
            status=DoctorStatus.FAIL,
            finding=(
                f"{len(unreadable)} memory graph file(s) exist and are not SQLite databases, so "
                f"the next sandbox snapshot will name and skip each of them: {named}"
            ),
            remediation=(
                "Remove each one and let it re-sync, then re-run the snapshot — a graph file "
                f"that is not a database carries nothing a copy could keep: {removes}"
            ),
        )

    readable = [label for label, _path in _candidates(base) if label != BASE_GRAPH_LABEL]
    without = _workspaces_without_a_graph(session, base)
    if not readable:
        return DoctorFinding(
            check=DoctorCheck.MEMORY_GRAPHS_READABLE,
            status=DoctorStatus.PASS,
            finding=(
                f"No workspace under {base.parent} has a memory graph yet, which is normal for "
                "a workspace that has recorded no memories; a snapshot copies nothing and "
                "cannot be stopped by one."
            ),
        )
    return DoctorFinding(
        check=DoctorCheck.MEMORY_GRAPHS_READABLE,
        status=DoctorStatus.PASS,
        finding=(
            f"{len(readable)} graphs readable ({', '.join(readable)}); {without} workspaces "
            "have none, which is normal for a workspace that has recorded no memories"
        ),
    )
