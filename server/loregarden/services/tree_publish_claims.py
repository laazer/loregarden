"""Reading and writing `TreePublishClaim` rows: which tree publishes are running, and where.

`tree_publish_scheduler` writes a row when a publish thread starts and deletes it
when the thread returns. Two readers:

- the reload watcher (`self_improve_restart._in_flight_state`) counts this
  process's rows as work a restart would kill, so follow-main holds the reload
  for a publish as it does for a stage;
- the boot (`tree_publish_scheduler.resume_interrupted_publishes`) takes every
  row, each a publish the previous process was running when it ended.
"""

from __future__ import annotations

import os

from loregarden.models.domain import TreePublishClaim
from sqlmodel import Session, col, select


def write_claim(session: Session, root_id: str, workspace_id: str) -> None:
    """Record that this process is publishing ``root_id``'s tree, replacing any older row."""
    existing = session.get(TreePublishClaim, root_id)
    if existing is not None:
        session.delete(existing)
        session.flush()
    session.add(
        TreePublishClaim(root_id=root_id, workspace_id=workspace_id, server_pid=os.getpid())
    )
    session.commit()


def drop_claim(session: Session, root_id: str) -> None:
    """Forget this process's claim on ``root_id``. Another process's row is left for its boot."""
    claim = session.get(TreePublishClaim, root_id)
    if claim is not None and claim.server_pid == os.getpid():
        session.delete(claim)
        session.commit()


def claims_here(session: Session) -> list[TreePublishClaim]:
    """The publishes running in this process, oldest first."""
    return list(
        session.exec(
            select(TreePublishClaim)
            .where(TreePublishClaim.server_pid == os.getpid())
            .order_by(col(TreePublishClaim.started_at))
        ).all()
    )


def all_claims(session: Session) -> list[TreePublishClaim]:
    """Every row, oldest first. At boot, before anything can publish, each is one a
    previous process left: a publish a restart cut short. The pid is not compared,
    since a new process can be handed the dead one's pid."""
    return list(
        session.exec(select(TreePublishClaim).order_by(col(TreePublishClaim.started_at))).all()
    )
