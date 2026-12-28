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
    """A publish of the tree rooted at ``root_id`` is running in process ``server_pid``.

    Also the landing lock: the row is taken conditionally
    (`tree_publish_claims.write_claim`), so a second landing of one ticket is
    refused rather than cutting a publish commit of its own
    (lg-milestone-that-3350).
    """

    __tablename__ = "tree_publish_claims"

    #: One publish per root at a time, as the scheduler runs them.
    root_id: str = Field(foreign_key="tickets.id", primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id")
    #: The server process running it; a row whose process is not this one was
    #: left by a process that ended mid-publish.
    server_pid: int
    started_at: datetime = Field(default_factory=utcnow)
    #: What `publish/<branch>` held when this publish read it, just before it
    #: cut. The discriminator for "this landing can no longer ship": a healthy
    #: landing in flight holds a cut that is neither the publish tip nor the PR
    #: head, because nothing is pushed until the verification passes, so only
    #: the value the landing itself RECORDED can tell the two apart.
    #:
    #: Three states, and all three are needed. A sha: the ref held that commit.
    #: ``""``: the ref was genuinely absent, which every first publish of a tree
    #: finds, and which is as comparable as a sha. None: the read FAILED, or has
    #: not happened yet — nothing can be concluded from it, and a detector that
    #: read it as ``""`` named every healthy landing on a tree that had
    #: published before, after one `ls-remote` blip (lg-milestone-that-3350).
    leased_publish_sha: str | None = Field(default=None, nullable=True)
    #: The commit this publish cut and is verifying (`squash_onto`), "" until it
    #: has cut one. Finding it on the publish ref means this landing's own push
    #: won, not that it lost.
    cut_sha: str = Field(default="")
