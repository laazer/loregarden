"""`DoctorCheck.MEMORY_GRAPHS_READABLE` — which graph will fail the next snapshot.

Surface B of this ticket. The snapshot costs a measured ~4 minutes and 8.11 GB;
this answers "is there a memory graph that will make it fail, and whose?"
before any of that is spent.

Read-only by construction: the check sniffs 16 bytes through
`services/sqlite_header.sniff_sqlite_header` and never connects to or creates a
database. A diagnostic that changes what it diagnoses is not one.
"""

from __future__ import annotations

import shlex
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.models.domain import DoctorCheck, DoctorStatus, Workspace
from loregarden.services import doctor_memory_graphs
from loregarden.services.doctor import CHECKS, DISPATCH_PREFLIGHT_CHECKS
from loregarden.services.doctor_memory_graphs import check_memory_graphs_readable
from sqlmodel import Session
from tests.worktree_helpers import make_repo


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="loregarden", name="loregarden", repo_path=str(repo))
    session.add(ws)
    session.commit()
    return ws


def _graph(path: Path, marker: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE memory_nodes (id TEXT)")
        conn.execute("INSERT INTO memory_nodes VALUES (?)", (marker,))
    return path


def _bad(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"iCloud placeholder, not a database" * 4)
    return path


def _rows(session: Session, *slugs: str) -> None:
    for slug in slugs:
        session.add(Workspace(slug=slug, name=slug, repo_path=f"/tmp/{slug}"))
    session.commit()


def _vault(root: Path, *, valid=(), invalid=(), bare=()) -> Path:
    base = _graph(root / "memory.db", "base")
    for slug in valid:
        _graph(root / slug / "memory.db", slug)
    for slug in invalid:
        _bad(root / slug / "memory.db")
    for name in bare:
        (root / name).mkdir(parents=True, exist_ok=True)
    return base


def _check(session, workspace, repo, base: Path | None):
    with patch.object(doctor_memory_graphs, "resolved_memory_sqlite_path", return_value=base):
        return check_memory_graphs_readable(session, workspace, repo)


# ---------------------------------------------------------------------------
# AC7 / AC12 — registration
# ---------------------------------------------------------------------------


def test_the_check_is_registered_and_deliberately_not_a_preflight():
    """AC7. `test_doctor.py` asserts `set(CHECKS) == set(DoctorCheck)`, so adding
    the enum member without the registration fails there; this says the other
    half — it stats an iCloud path, and a preflight that adds a second to every
    dispatch is a preflight somebody turns off."""
    assert DoctorCheck.MEMORY_GRAPHS_READABLE in CHECKS
    assert CHECKS[DoctorCheck.MEMORY_GRAPHS_READABLE] is check_memory_graphs_readable
    assert DoctorCheck.MEMORY_GRAPHS_READABLE not in DISPATCH_PREFLIGHT_CHECKS


# ---------------------------------------------------------------------------
# AC7 / AC12 — PASS
# ---------------------------------------------------------------------------


def test_readable_graphs_pass_with_their_counts(session, workspace, repo, tmp_path):
    """AC12: PASS with counts, and absence is never WARN — 5 of the live 10
    workspaces have no graph at all, so a permanent yellow trains the operator
    to ignore the check.

    The two counts come from different places on purpose (AMB-3): the graphs
    from the memory root, the "have none" from `Workspace` rows, which is what
    this check has a `Session` for.
    """
    base = _vault(
        tmp_path / "vault",
        valid=("blobert", "lore-eden", "loregarden", "loremaker", "tinkercg"),
        bare=("BlogPosts", "Checkpoints", "Learnings", "Memory"),
    )
    _rows(session, "blobert", "lore-eden", "loremaker", "tinkercg", "a", "b", "c", "d", "e")

    finding = _check(session, workspace, repo, base)

    assert finding.check is DoctorCheck.MEMORY_GRAPHS_READABLE
    assert finding.status is DoctorStatus.PASS
    assert "5 graphs readable" in finding.finding
    for slug in ("blobert", "lore-eden", "loregarden", "loremaker", "tinkercg"):
        assert slug in finding.finding
    assert (
        "5 workspaces have none, which is normal for a workspace that has recorded no memories"
        in finding.finding
    )
    assert finding.remediation == "", "nothing to do on a PASS"


def test_no_graph_configured_is_a_pass_that_says_so(session, workspace, repo):
    """AC12: PASS when no graph is configured. On CI and in a cloud session
    there is no vault at all, and a red doctor there reports the environment,
    not a fault."""
    finding = _check(session, workspace, repo, None)

    assert finding.status is DoctorStatus.PASS
    assert "FAIL" not in finding.finding
    assert finding.finding != ""


def test_a_workspace_with_no_graph_is_never_a_warn(session, workspace, repo, tmp_path):
    """AC12 states this as the reason the check exists in this shape. A mutant
    that WARNs on absence is permanently yellow on the live machine."""
    base = _vault(tmp_path / "vault", valid=("loregarden",))
    _rows(session, "a", "b", "c", "d", "e", "f", "g", "h", "i")

    finding = _check(session, workspace, repo, base)

    assert finding.status is DoctorStatus.PASS
    assert finding.status is not DoctorStatus.WARN


# ---------------------------------------------------------------------------
# AC7 / AC12 — FAIL
# ---------------------------------------------------------------------------


def test_an_unreadable_graph_fails_and_names_its_path_and_rm(session, workspace, repo, tmp_path):
    """AC7 + AC12: FAIL only when a graph file EXISTS and its first 16 bytes are
    not the header; the finding names every such absolute path with its
    workspace, and the remediation gives the exact `rm` per path."""
    base = _vault(
        tmp_path / "vault",
        valid=("loregarden", "tinkercg"),
        invalid=("blobert", "lore-eden"),
        bare=("Learnings",),
    )
    _rows(session, "blobert", "lore-eden", "tinkercg")

    finding = _check(session, workspace, repo, base)

    assert finding.status is DoctorStatus.FAIL
    for slug in ("blobert", "lore-eden"):
        bad = base.parent / slug / "memory.db"
        assert str(bad) in finding.finding, f"{slug}'s path must be in the finding"
        assert slug in finding.finding
        # Quoted, since that is what the operator pastes; identity under the
        # space-free `tmp_path`, which is why a tmp-only suite missed the defect.
        assert f"rm {shlex.quote(str(bad))}" in finding.remediation, f"the exact rm for {slug}"
    assert "loregarden" not in finding.remediation.replace(str(base.parent), ""), (
        "a readable graph must not be offered for deletion"
    )


def test_the_rm_remediation_is_one_runnable_command_per_path(session, workspace, repo, tmp_path):
    """AC12: the remediation gives the exact `rm` per path — and the live memory
    root is `~/Library/Mobile Documents/com~apple~CloudDocs/Loregarden`, whose
    path carries a space. An unquoted path makes every `rm` this check will ever
    emit on that machine a two-argument `rm` that removes neither file: pasting
    it reports `rm: /Users/<u>/Library/Mobile: No such file or directory`. The
    assertion is over EVERY rm clause, not one site, so a fix cannot quote one
    path and leave the rest."""
    root = tmp_path / "Mobile Documents" / "com~apple~CloudDocs" / "Loregarden"
    base = _vault(root, valid=("loregarden",), invalid=("blobert", "lore-eden"))

    finding = _check(session, workspace, repo, base)

    assert finding.status is DoctorStatus.FAIL
    removes = [c for c in finding.remediation.split("; ") if "rm " in c]
    assert len(removes) == 2, f"one rm per bad path, got {removes!r}"
    for clause in removes:
        command = clause[clause.index("rm ") :]
        argv = shlex.split(command)
        assert argv[0] == "rm"
        assert len(argv) == 2, (
            f"pasting {command!r} hands rm {len(argv) - 1} arguments, not one path"
        )
        assert Path(argv[1]).is_file(), f"{argv[1]} is not the graph file at fault"


def test_one_bad_graph_among_many_still_fails(session, workspace, repo, tmp_path):
    """A mutant that only reports the LAST result, or that `return`s on the first
    readable graph, passes the all-readable test and misses the one that matters.
    The bad graph is sorted last here, and first in the test above."""
    base = _vault(tmp_path / "vault", valid=("blobert", "loregarden"), invalid=("zz-last",))

    finding = _check(session, workspace, repo, base)

    assert finding.status is DoctorStatus.FAIL
    assert str(base.parent / "zz-last" / "memory.db") in finding.finding


def test_a_zero_byte_graph_is_unreadable(session, workspace, repo, tmp_path):
    """The header rule's boundary, and a SPEC GAP worth flagging: a 0-byte file
    IS a legal empty SQLite database — `backup()` copies it fine — but its first
    16 bytes are not the header, so AC5's and AC12's literal rule calls it
    unreadable. Pinned to the rule the criteria state, not to sqlite's tolerance.
    """
    base = _vault(tmp_path / "vault", valid=("loregarden",))
    empty = base.parent / "blobert" / "memory.db"
    empty.parent.mkdir(parents=True)
    empty.write_bytes(b"")

    finding = _check(session, workspace, repo, base)

    assert finding.status is DoctorStatus.FAIL
    assert str(empty) in finding.finding


def test_an_unreadable_base_graph_is_reported_too(session, workspace, repo, tmp_path):
    """The base `memory.db` is a graph file under the memory root like any other,
    and an unreadable one breaks every workspace's snapshot, not one."""
    root = tmp_path / "vault"
    base = root / "memory.db"
    _bad(base)
    _graph(root / "loregarden" / "memory.db", "lg")

    finding = _check(session, workspace, repo, base)

    assert finding.status is DoctorStatus.FAIL
    assert str(base) in finding.finding


def test_a_graph_that_cannot_be_read_at_all_fails(session, workspace, repo, tmp_path):
    """AC12 FAILs when a graph "cannot be read" as well as when its header is
    wrong. A directory where a file is expected is the case that raises an
    OSError rather than returning bytes — the check must report it, not crash."""
    base = _vault(tmp_path / "vault", valid=("loregarden",))
    (base.parent / "blobert" / "memory.db").mkdir(parents=True)

    finding = _check(session, workspace, repo, base)

    assert finding.status is DoctorStatus.FAIL
    assert str(base.parent / "blobert" / "memory.db") in finding.finding


# ---------------------------------------------------------------------------
# AC12 — read-only, and machine-level
# ---------------------------------------------------------------------------


def test_the_check_never_opens_or_creates_a_database(session, workspace, repo, tmp_path):
    """AC12 verbatim: no connect, no create, no mtime change.

    `sqlite3.connect` creates the file it is pointed at, which is how the
    original defect produced a 0-byte `memory.db`. A doctor check that did the
    same would manufacture the fault it reports.
    """
    base = _vault(
        tmp_path / "vault", valid=("blobert", "loregarden"), invalid=("tinkercg",), bare=("Memory",)
    )
    root = base.parent
    before = {p: p.stat().st_mtime_ns for p in sorted(root.rglob("*"))}

    def refuse(*args, **kwargs):
        raise AssertionError(f"the check connected to a database: {args!r}")

    with patch.object(sqlite3, "connect", refuse):
        finding = _check(session, workspace, repo, base)

    assert finding.status is DoctorStatus.FAIL  # tinkercg
    after = {p: p.stat().st_mtime_ns for p in sorted(root.rglob("*"))}
    assert after == before, "the check created a file or touched an mtime"


def test_the_check_ignores_its_workspace_argument(session, workspace, repo, tmp_path):
    """AC12: `CHECKS` runs once per workspace, so this reports the whole memory
    root as ONE machine-level finding, following
    `doctor_docker.check_docker_capacity`. A mutant that scopes to
    `workspace.slug` reports a clean bill for every workspace but the broken one.
    """
    base = _vault(tmp_path / "vault", valid=("loregarden",), invalid=("blobert",))
    other = Workspace(slug="tinkercg", name="tinkercg", repo_path=str(repo))
    session.add(other)
    session.commit()

    for ws in (workspace, other):
        finding = _check(session, ws, repo, base)
        assert finding.status is DoctorStatus.FAIL
        assert str(base.parent / "blobert" / "memory.db") in finding.finding


def test_a_broken_check_does_not_hide_the_others(session, workspace, repo, tmp_path):
    """`run_checks` turns a raising check into one FAIL. This check must not be
    the one that raises: an iCloud path that has gone away is the normal case on
    a machine where the vault is not synced."""
    finding = _check(session, workspace, repo, tmp_path / "not-synced" / "memory.db")

    assert finding.check is DoctorCheck.MEMORY_GRAPHS_READABLE
    assert finding.status is not DoctorStatus.FAIL, (
        "a vault directory that is not there is not an unreadable graph"
    )
