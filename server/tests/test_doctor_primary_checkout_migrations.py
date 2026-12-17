"""`DoctorCheck.PRIMARY_CHECKOUT_MIGRATIONS` — is the primary checkout parked?

UX-4 (lg-carry-product-824). The guard refuses a migration from a primary
checkout that is not on main, and that refusal arrives at server boot or at a
CLI call, after the operator has already started something. This answers it
first: "is the primary checkout parked on a branch that will refuse to migrate
the live database?", before anything is spent.

Its own module, per the `doctor_dev_server` / `doctor_docker` /
`doctor_memory_graphs` convention: `services/doctor.py` is 1061 lines against a
1500-line cap and a new arm does not go in it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.db import migrations
from loregarden.models.domain import DoctorCheck, DoctorStatus, Workspace
from loregarden.services.doctor import CHECKS, DISPATCH_PREFLIGHT_CHECKS
from loregarden.services.git.git_subprocess import run_git
from sqlmodel import Session

SHIPPED = "0001_shipped"
PARKED = "parked-on-a-ticket"

DOCTOR_MODULE = "loregarden.services.doctor_primary_checkout_migrations"


def _git(cwd: Path, *args: str) -> None:
    run_git(
        ["-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture
def primary(tmp_path) -> Path:
    """A real primary checkout whose origin/main ships one id, with live data in it.

    The same shape as `tests/test_shared_database_guard.py::checkouts`, built
    here rather than imported: this file's subject is the doctor check, and a
    fixture shared across test modules through an import is a dependency between
    two suites that have no other reason to move together.
    """
    root = tmp_path / "primary"
    ledger = root / "server/loregarden/db/migration_ids.py"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(f'SHIPPED_MIGRATION_IDS: tuple[str, ...] = (\n    "{SHIPPED}",\n)\n')
    (ledger.parent / "versions").mkdir()
    _git(tmp_path, "init", "-q", "-b", "main", str(root))
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "ledger")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    (root / "data").mkdir()
    (root / "data/loregarden.db").touch()
    return root.resolve()


@pytest.fixture
def parked(primary) -> Path:
    _git(primary, "checkout", "-q", "-b", PARKED)
    return primary


@pytest.fixture(name="workspace")
def workspace_fixture(session, primary) -> Workspace:
    workspace = Workspace(slug="loregarden", name="loregarden", repo_path=str(primary))
    session.add(workspace)
    session.commit()
    return workspace


def _check(session: Session, workspace: Workspace, repo_root: Path):
    return CHECKS[DoctorCheck.PRIMARY_CHECKOUT_MIGRATIONS](session, workspace, repo_root)


def test_the_check_is_registered_and_lives_in_its_own_module():
    """UX-4: a `DoctorCheck` member, registered in `CHECKS`, with its check in its own module."""
    assert DoctorCheck.PRIMARY_CHECKOUT_MIGRATIONS.value == "primary_checkout_migrations"
    assert DoctorCheck.PRIMARY_CHECKOUT_MIGRATIONS in CHECKS
    assert CHECKS[DoctorCheck.PRIMARY_CHECKOUT_MIGRATIONS].__module__ == DOCTOR_MODULE


def test_the_check_is_not_a_dispatch_preflight():
    """UX-4: on a parked primary it costs the ledger read, and `doctor_docker`'s
    docstring records that a preflight adding a second to every dispatch is one
    somebody turns off."""
    assert DoctorCheck.PRIMARY_CHECKOUT_MIGRATIONS not in DISPATCH_PREFLIGHT_CHECKS


def test_a_parked_primary_fails_naming_the_branch_and_the_ids(session, workspace, parked):
    """UX-4 FAIL: the finding names the branch and the ids; the remediation is typable."""
    finding = _check(session, workspace, parked)

    assert finding.status is DoctorStatus.FAIL
    assert PARKED in finding.finding
    assert any(mid in finding.finding for mid, _ in migrations.MIGRATIONS), finding.finding
    assert f"git -C {parked} checkout main" in finding.remediation


def test_a_primary_on_main_passes_with_a_sentence(session, workspace, primary):
    """UX-4 PASS: a sentence and never blank, following `check_memory_graphs_readable`,
    where a PASS carries what was observed and only the remediation is empty."""
    finding = _check(session, workspace, primary)

    assert finding.status is DoctorStatus.PASS
    assert finding.finding == (
        f"The primary checkout {primary} is on main, so a migration applied there is "
        "one origin/main ships."
    )
    assert finding.remediation == ""


def test_the_check_is_never_warn(session, workspace, primary, parked, tmp_path):
    """UX-4: a permanently yellow check is one the operator stops reading.

    Asked of every state this check can reach, including the two that cannot be
    read at all — an unreadable repository and a missing origin/main — because
    WARN is the natural thing to reach for there, and it is the wrong answer.
    """
    _git(parked, "update-ref", "-d", "refs/remotes/origin/main")
    unreadable = tmp_path / "not-a-repo"
    unreadable.mkdir()

    for repo_root in (parked, unreadable):
        assert _check(session, workspace, repo_root).status is not DoctorStatus.WARN


def test_a_repository_that_cannot_be_read_fails_rather_than_passing(session, workspace, tmp_path):
    """AC 3 / AC 6: an unreadable precondition is a refusal, in the doctor too.

    A check that reports PASS because it could not look is the
    `bun install --frozen-lockfile` failure — a strictness answer of "fine"
    produced by having no input.
    """
    unreadable = tmp_path / "not-a-repo"
    unreadable.mkdir()

    assert _check(session, workspace, unreadable).status is DoctorStatus.FAIL


def test_a_missing_origin_main_fails_rather_than_passing(session, workspace, parked):
    """AC 3 / AC 6: no ledger to read means no answer, which is not a clean bill."""
    _git(parked, "update-ref", "-d", "refs/remotes/origin/main")

    assert _check(session, workspace, parked).status is DoctorStatus.FAIL
