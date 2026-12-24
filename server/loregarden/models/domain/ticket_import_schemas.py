"""Request and response bodies for importing tickets from files (`ticket_import_service`).

Split out of `schemas` when it reached its size cap: these are one flow, and
nothing else in `schemas` refers to them.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain.work_item_types import WorkItemType
from pydantic import model_validator
from sqlmodel import SQLModel


class TicketImportFile(SQLModel):
    name: str
    content: str


class TicketImportDependencyRef(SQLModel):
    """One `- <ref> (<label>)` line under a source file's `## Dependencies`.

    `resolution` is the server's single answer (D1): the preview endpoint
    classifies every ref and the import endpoint recomputes it from the
    database. It is carried on the item so the client renders it and
    classifies nothing.
    """

    #: The ref verbatim as the file wrote it, spaces included (`adam Sprint 1`).
    ref: str
    #: The parenthetical, or `""` where the line carried none.
    label: str = ""
    #: `in_batch` | `already_here` | `outside_workspace`.
    resolution: str = "outside_workspace"

    @model_validator(mode="before")
    @classmethod
    def _accept_a_bare_ref(cls, value: Any) -> Any:
        """A structured format may write a ref as a bare string (R3).

        Taken here, at the boundary, so the parser hands the whole field to
        this model rather than hand-rolling a shape check over raw JSON. A
        bare string carries no label and must not borrow the ref as one.
        """
        if isinstance(value, str):  # py-org: allow-isinstance
            return {"ref": value}
        return value


class TicketImportItem(SQLModel):
    title: str
    work_item_type: WorkItemType = WorkItemType.TASK
    description: str = ""
    acceptance_criteria: list[str] = []
    priority: int = 3
    milestone: str = ""
    external_id: str = ""
    parent_external_id: str = ""
    parent_ticket_id: str | None = None
    source_format: str = ""
    source_label: str = ""
    preview_markdown: str = ""
    #: Absolute path of the file this item was parsed from; `""` when the
    #: content arrived in the request body rather than from a browsed path.
    source_path: str = ""
    #: The same file relative to `browse_root` when it is under it, otherwise
    #: the absolute path. Never a basename: 56 files in one directory share one.
    source_relative_path: str = ""
    depends_on: list[TicketImportDependencyRef] = []


class TicketImportPreviewRequest(SQLModel):
    workspace_slug: str
    files: list[TicketImportFile]
    mode: str = "smart"  # "smart" or "regular"


class TicketImportPreviewPathsRequest(SQLModel):
    workspace_slug: str
    file_paths: list[str]
    #: The directory being browsed at submit, scope-checked like the files.
    #: `source_relative_path` is computed against it.
    browse_root: str = ""


class TicketImportPreviewResponse(SQLModel):
    # `exclude_none` was here as a ConfigDict key, which Pydantic v2 has no such
    # setting for: it was stored and ignored, and every None field serialized
    # anyway. Removing it changes nothing observable — omitting None from this
    # response would be a deliberate API change, not a typo fix. Found by
    # re-enabling `typeddict-unknown-key` (547).

    tickets: list[TicketImportItem]
    errors: list[str]
    warnings: list[str]
    total: int
    by_type: dict[str, int]
    formats: list[str]
    show_preview: bool
    mode: str = "regular"
    studio_context: dict[str, Any] | None = None
    #: Every dependency line parsed from the batch, however it resolved.
    dependency_line_count: int = 0
    #: The lines that will become edges: `in_batch` + `already_here`.
    edge_count: int = 0
    #: The lines naming something this workspace does not hold.
    outside_workspace_count: int = 0


class TicketImportRequest(SQLModel):
    workspace_slug: str
    tickets: list[TicketImportItem]
    #: Applied only to items carrying no parent of their own — a default, never
    #: an override. Without it `validate_parent_assignment` refuses every
    #: parentless task in a backlog that names no parent anywhere.
    parent_external_id: str = ""


class TicketImportSourceFile(SQLModel):
    """What one source file is now represented by in the workspace."""

    source_path: str
    source_relative_path: str
    ticket_ids: list[str] = []
    external_ids: list[str] = []
    edges_created: int = 0
    #: `"<source_relative_path> → <ref>"` for each line that produced no edge.
    unresolved_refs: list[str] = []
    #: Every item parsed from the file was created AND every ref that resolved
    #: inside the workspace became an edge. Not "no errors", which reads true
    #: for a file whose ticket landed and whose edge silently did not.
    complete: bool = False
    #: `""` when complete, otherwise one sentence naming what is missing.
    incomplete_reason: str = ""


class TicketImportResult(SQLModel):
    created_count: int
    ticket_ids: list[str]
    errors: list[str]
    edges_created: int = 0
    unresolved_refs: list[str] = []
    #: One entry per source file, source-filename ascending.
    source_files: list[TicketImportSourceFile] = []
