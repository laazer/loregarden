"""Finding code by name, then reading whole files against the run's budget.

The budget belongs to a run, so a caller the server cannot place on one is
refused rather than given documents nobody counts. It is offered to the runs
Loregarden supervises; a chat or a person's terminal has no budget to spend.
"""

from __future__ import annotations

from pathlib import Path
from typing import Self

from loregarden.models.domain import AgentRun, Workspace
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.retrieval_budget import (
    Candidates,
    Documents,
    RunCheckout,
    find_candidates,
    read_documents,
)
from loregarden.services.workspace_paths import resolve_workspace_root
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlmodel import Session


class CodeQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    query: str = Field(default="", max_length=300)
    """Where is this? A symbol name, a repo-relative path (its outline), or a
    task in a few words. Free: answers with paths and lines, opens no file."""
    read: list[str] = Field(default_factory=list, max_length=20)
    """Repo-relative paths to return whole. Each one returned is charged to the
    run's document budget."""

    @model_validator(mode="after")
    def _one_step(self) -> Self:
        if bool(self.query.strip()) == bool(self.read):
            raise ValueError("pass `query` to find code or `read` to read files, not both")
        return self


def _checkout(session: Session, caller: Caller) -> RunCheckout:
    run = session.get(AgentRun, caller.run_id) if caller.run_id else None
    if run is None:
        raise ValueError(
            "no agent run is named by this call, so there is no document budget to charge; "
            "read the files directly"
        )
    if run.start_repo_path:
        return RunCheckout(run=run, root=Path(run.start_repo_path))
    workspace = session.get(Workspace, run.workspace_id)
    if workspace is None:
        raise ValueError(f"run {run.run_code} names no workspace, so its checkout is unknown")
    return RunCheckout(run=run, root=resolve_workspace_root(workspace))


def _retrieve(session: Session, call: CodeQuery, caller: Caller) -> Candidates | Documents:
    checkout = _checkout(session, caller)
    if call.read:
        return read_documents(session, checkout, call.read)
    return find_candidates(session, checkout, call.query)


RETRIEVAL_OPERATIONS = (
    Operation(
        id=OperationId.CODE_RETRIEVE,
        # A write: every call is recorded on the run it is charged to.
        effect=Effect.WRITE,
        args=CodeQuery,
        handler=_retrieve,
        unavailable_on={
            Transport.REST: "the budget belongs to a supervised run, and no page is one"
        },
    ),
)
