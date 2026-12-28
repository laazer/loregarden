"""Reference repos: third-party repos cloned beside a workspace for agents to read."""

from datetime import datetime

from sqlmodel import SQLModel


class ReferenceRepoCreate(SQLModel):
    workspace_slug: str
    url: str
    notes: str = ""


class ReferenceRepoView(SQLModel):
    id: str
    workspace_slug: str
    url: str
    slug: str
    name: str
    local_path: str
    default_branch: str = ""
    head_sha: str = ""
    notes: str = ""
    cloned: bool = False
    last_synced_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
