"""The workspace a REST route's ``{slug}`` names, or the 404 every route answers."""

from fastapi import HTTPException
from loregarden.models.domain import Workspace
from sqlmodel import Session, select


def workspace_or_404(session: Session, slug: str) -> Workspace:
    """One lookup, so every route under ``/workspaces/{slug}`` refuses an unknown
    slug with the same status and wording."""
    workspace = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if not workspace:
        raise HTTPException(404, "Workspace not found")
    return workspace
