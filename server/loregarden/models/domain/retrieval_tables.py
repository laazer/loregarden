"""What one run asked the code index for, and the documents it was given.

The other half of the budget's record is on the run itself:
`AgentRun.tree_scans_json` holds the searches that went around the index.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import uuid4

from loregarden.models.domain.enums import str_enum_column, utcnow
from sqlmodel import Field, SQLModel


class RetrievalStep(StrEnum):
    #: Resolved a name to candidates; opened no file and cost nothing.
    INDEX = "index"
    #: Asked for whole documents, and was charged for each one returned.
    READ = "read"


class RunRetrieval(SQLModel, table=True):
    """One call to `loregarden_find_code` by a supervised run."""

    __tablename__ = "run_retrievals"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    run_id: str = Field(foreign_key="agent_runs.id", index=True)
    step: RetrievalStep = Field(sa_column=str_enum_column(RetrievalStep))
    #: The name looked up, or the paths returned as a JSON list.
    detail: str = ""
    #: Documents returned, which is what the call cost.
    documents_granted: int = 0
    #: Readable documents asked for that the budget cut. Above zero is a run
    #: that wanted more than its budget.
    documents_refused: int = 0
    #: The budget in force, so a later change to it does not re-judge this row.
    budget: int
    created_at: datetime = Field(default_factory=utcnow, index=True)


__all__ = ["RetrievalStep", "RunRetrieval"]
