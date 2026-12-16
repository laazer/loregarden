"""`DoctorCheck.PRIMARY_CHECKOUT_MIGRATIONS` — is the primary checkout parked?

UX-4 (lg-carry-product-824). `db.shared_database_guard` refuses a migration
from a primary checkout that is not on `main`, and that refusal arrives at
server boot or at a CLI call — after the operator has already started
something. This answers it first: "is the primary checkout parked on a branch
that will refuse to migrate the live database?", before anything is spent.

Its own module, per the `doctor_dev_server` / `doctor_docker` /
`doctor_memory_graphs` convention: `services/doctor.py` is at 1061 lines against
a 1500-line cap and a new arm does not go in it.

Never WARN. A parked primary either carries a migration origin/main does not
ship, which is a FAIL with the branch and the ids named, or it does not, which
is a PASS. A permanently yellow check is one the operator stops reading. An
answer it could not compute at all — an unreadable repository, a missing
origin/main — is a FAIL too, for the reason the guard itself refuses there:
a strictness check whose input is absent must not report "fine".

DELIBERATELY NOT in `DISPATCH_PREFLIGHT_CHECKS`. On a parked primary it costs
the origin/main ledger read, and `doctor_docker`'s own docstring records that a
preflight adding a second to every dispatch is a preflight somebody turns off.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.db.migrations import MIGRATIONS
from loregarden.db.shared_database_guard import (
    MAIN_BRANCH,
    UnshippedMigrationError,
    name_unshipped_ids,
    primary_checkout,
    unshipped_migration_ids,
)
from loregarden.models.domain import DoctorCheck, DoctorFinding, DoctorStatus, Workspace
from loregarden.services.worktree_snapshot import read_tree
from sqlmodel import Session

_CHECK = DoctorCheck.PRIMARY_CHECKOUT_MIGRATIONS


def _fail(finding: str, remediation: str) -> DoctorFinding:
    return DoctorFinding(
        check=_CHECK, status=DoctorStatus.FAIL, finding=finding, remediation=remediation
    )


def check_primary_checkout_migrations(
    session: Session, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    """Whether a migration applied from the primary checkout is one main ships.

    `session` and `workspace` are unused: the answer is a property of the
    checkout on this machine, not of a workspace row, and `CHECKS` runs this
    once per workspace. The signature is the table's, exactly as
    `doctor_memory_graphs.check_memory_graphs_readable`'s is.
    """
    try:
        primary = primary_checkout(repo_root)
    except UnshippedMigrationError as unreadable:
        return _fail(
            f"The checkout at {repo_root} could not be read, so whether a migration applied "
            f"there is one {MAIN_BRANCH} ships is unknown: {unreadable}",
            "Run this from a checkout whose repository git can read, and re-run "
            "`loregarden_doctor`.",
        )

    tree = read_tree(primary)
    if not tree.readable:
        return _fail(
            f"The primary checkout {primary} could not be asked which branch it is on "
            f"({tree.unreadable_reason}), so a migration applied there cannot be shown to "
            f"be one {MAIN_BRANCH} ships.",
            f"Fix the error above, then put the primary checkout back on {MAIN_BRANCH} "
            f"(`git -C {primary} checkout {MAIN_BRANCH}`).",
        )
    if tree.branch == MAIN_BRANCH:
        return DoctorFinding(
            check=_CHECK,
            status=DoctorStatus.PASS,
            finding=(
                f"The primary checkout {primary} is on {MAIN_BRANCH}, so a migration applied "
                f"there is one origin/{MAIN_BRANCH} ships."
            ),
        )

    where = tree.branch or "a detached HEAD (no branch)"
    try:
        unshipped = unshipped_migration_ids([mid for mid, _ in MIGRATIONS], primary)
    except UnshippedMigrationError as unreadable:
        # py-org: allow-ref-write - remediation text quoting a `git checkout` command for the
        # operator to type themselves; this call runs no git subprocess and moves no ref.
        return _fail(
            f"The primary checkout {primary} is on {where}, and which migrations "
            f"origin/{MAIN_BRANCH} ships could not be read, so the next migration from here "
            f"will be refused: {unreadable}",
            f"`git -C {primary} fetch origin`, then put the primary checkout back on "
            f"{MAIN_BRANCH} (`git -C {primary} checkout {MAIN_BRANCH}`).",
        )
    if not unshipped:
        return DoctorFinding(
            check=_CHECK,
            status=DoctorStatus.PASS,
            finding=(
                f"The primary checkout {primary} is on {where}, but every migration this "
                f"build registers is one origin/{MAIN_BRANCH} already ships, so none of them "
                "would be refused against the live database."
            ),
        )
    return _fail(
        f"The primary checkout {primary} is on {where}, which carries "
        f"{name_unshipped_ids(unshipped)} — migration(s) origin/{MAIN_BRANCH} does not ship. "
        "Server boot and every CLI call from here will refuse to apply them to the live "
        "database.",
        f"Put the primary checkout back on {MAIN_BRANCH} "
        f"(`git -C {primary} checkout {MAIN_BRANCH}`), or test against a copy "
        "(`task sandbox`). If the branch has merged, `git -C "
        f"{primary} fetch origin` and re-run `loregarden_doctor`.",
    )
