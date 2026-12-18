"""The record that a tree publish is running, kept so a restart cannot lose it.

A tree publish runs on a thread of the server process for up to half an hour
(land verification, then the push's pre-push suite). Its only other trace was
an in-memory set, so a reload that ended the process ended the publish with no
line logged and nothing left to say it had been running: on 2026-12-18 at
00:08:33Z a reload cut `lg-carry-product-817`'s publish mid land-verify, and its
PR stayed on the old head until a person landed the ticket again.

A row here lives from the moment the publish thread starts until it returns,
however it returns. The reload watcher counts this process's rows as work in
flight; a boot finds the rows a dead process left and publishes those trees
again (`tree_publish_scheduler.resume_interrupted_publishes`).
"""

from __future__ import annotations

from datetime import datetime

from loregarden.models.domain.enums import utcnow
from sqlmodel import Field, SQLModel

__all__ = ["TreePublishClaim"]


class TreePublishClaim(SQLModel, table=True):
    """A publish of the tree rooted at ``root_id`` is running in process ``server_pid``."""

    __tablename__ = "tree_publish_claims"

    #: One publish per root at a time, as the scheduler runs them.
    root_id: str = Field(foreign_key="tickets.id", primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id")
    #: The server process running it; a row whose process is not this one was
    #: left by a process that ended mid-publish.
    server_pid: int
    started_at: datetime = Field(default_factory=utcnow)
