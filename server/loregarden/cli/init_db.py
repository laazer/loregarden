"""Create a fresh SQLite database and seed bootstrap data."""

from __future__ import annotations

import argparse
from pathlib import Path

from loregarden.config import settings
from loregarden.db.shared_database_guard import assert_may_migrate
from loregarden.services.path_resolve import resolve_sqlite_path


def sqlite_db_path() -> Path:
    from loregarden.config import Settings

    cfg = Settings()
    return resolve_sqlite_path(cfg.database_url, cfg.repo_root)


def remove_sqlite_files(db_path: Path) -> list[Path]:
    removed: list[Path] = []
    for candidate in (
        db_path,
        Path(f"{db_path}-wal"),
        Path(f"{db_path}-shm"),
        Path(f"{db_path}-journal"),
    ):
        if candidate.is_file():
            candidate.unlink()
            removed.append(candidate)
    return removed


def _initialize(*, empty: bool) -> str:
    """Recreate the database from scratch and report what happened."""
    db_path = sqlite_db_path()
    _refuse_before_removing_anything(db_path)
    removed = remove_sqlite_files(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    from loregarden.db.session import engine, init_db
    from loregarden.services.seed import seed_database
    from sqlmodel import Session

    init_db()
    if not empty:
        with Session(engine) as session:
            seed_database(session)

    try:
        display = db_path.relative_to(settings.repo_root)
    except ValueError:
        # silent-ok: the db simply lives outside the repo; print the absolute path
        display = db_path
    lines = [f"removed {len(removed)} existing file(s)"] if removed else []
    lines.append(f"initialized {display}")
    lines.append("schema only (--empty)" if empty else "seeded bootstrap data")
    return "\n".join(lines)


def _refuse_before_removing_anything(db_path: Path) -> None:
    """Ask the migration guard BEFORE `remove_sqlite_files`, not after.

    The guard also sits in `init_db`, which this calls at :43 — but the removal
    happens first, so a guard reached only there deletes the live control-plane
    database and *then* refuses to recreate it: strictly worse than the hole it
    closes (lg-carry-product-824, R5).

    Every registered id is passed as `pending` because a file about to be
    deleted has everything pending by definition. Asking with what the existing
    file has not yet applied would pass whenever the unshipped migration happens
    to be unapplied, and silently delete live the moment it is already applied —
    which is exactly the state a parked primary's own earlier run leaves behind.

    Read off the `migrations` module rather than bound at import, so the ids and
    the code root are the ones in force when `db init` runs.
    """
    from loregarden.db import migrations

    assert_may_migrate(
        db_path,
        [mid for mid, _ in migrations.MIGRATIONS],
        code_root=migrations.CODE_ROOT,
    )


def _run(args: argparse.Namespace) -> str:
    return _initialize(empty=args.empty)


def register(sub: argparse._SubParsersAction) -> None:
    """Add `db init` to the root CLI's `db` group."""
    parser = sub.add_parser(
        "init",
        help="Recreate the SQLite database from scratch — DELETES the existing file.",
    )
    parser.add_argument(
        "--empty",
        action="store_true",
        help="Create schema only; do not seed bootstrap workspaces/tickets.",
    )
    parser.set_defaults(run=_run)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Initialize a clean Loregarden SQLite database.")
    parser.add_argument(
        "--empty",
        action="store_true",
        help="Create schema only; do not seed bootstrap workspaces/tickets.",
    )
    args = parser.parse_args(argv)
    print(_initialize(empty=args.empty))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
