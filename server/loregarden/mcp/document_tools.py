"""MCP tools for documents on a ticket, and for reading any artifact back.

Three tools, registered in `tool_registry.EXTENDED_TOOLS` rather than in the
`execute_tool` chain: none needs the run and ticket context the chain resolves.

- `loregarden_write_document` stores a markdown document on any ticket —
  initiative and milestone included — without an orchestration run.
- `loregarden_list_artifacts` lists what a ticket and its ancestors carry.
- `loregarden_read_artifact` returns one artifact in full — withholding a
  document's BODY while its anchor state is not FRESH, and naming the state
  instead (lg-code-knowledge-1189). This is the agent read path; the reader
  serves a person the body either way, because only an operator can re-anchor.

A fourth tool is declared here too — `loregarden_reanchor_document` — but runs
through `DOCUMENT_REANCHOR`
(`services.operations.document_reanchor_operations`), the same operation the
artifact's REST route runs, rather than through `HANDLERS` below.

The logic lives in `services.tickets.ticket_documents`; this module is schema and JSON.
Argument normalizers live beside the other table residents in `tool_args`.
"""

from __future__ import annotations

import json
from typing import Any

from sqlmodel import Session

from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tool_schemas import boolean_prop, enum_string_prop, string_prop, tool_schema
from loregarden.models.domain import Artifact
from loregarden.models.domain.document_anchor_enums import DocumentFreshness
from loregarden.services.document_anchors import freshness
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.tickets.document_delivery import (
    DeliveryFrequency,
    DeliveryMode,
    DeliveryPatch,
)
from loregarden.services.tickets.ticket_documents import (
    DEFAULT_DOCUMENT_KIND,
    MAX_DOCUMENT_CHARS,
    read_artifact,
    write_document,
)

_TICKET_ID = string_prop("Ticket UUID or external id (initiatives and milestones included).")
_WORKSPACE = string_prop("Workspace slug — only needed to disambiguate a legacy external id.")

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.WRITE_DOCUMENT,
        "description": (
            "Store a markdown document on a ticket — architecture, domain model, decision "
            "record, plan, findings — without an orchestration run, so it can live on an "
            "initiative or milestone. Writing the same ticket + kind + title again stores "
            "a new version; every version is kept and the newest wins. Agents working on "
            "any descendant see it through loregarden_list_artifacts. Use this instead of "
            "writing a report .md into a repository."
        ),
        "inputSchema": tool_schema(
            properties={
                "ticket_id": _TICKET_ID,
                "workspace_slug": _WORKSPACE,
                "title": string_prop(
                    "Document title. Also its identity: the same title on the same ticket "
                    "and kind is a new version of this document."
                ),
                "body": string_prop(f"Markdown body, at most {MAX_DOCUMENT_CHARS} characters."),
                "kind": string_prop(
                    f"What the document is, e.g. architecture, decision, plan, finding "
                    f"(default {DEFAULT_DOCUMENT_KIND})."
                ),
                "summary": string_prop("One line shown in listings, so a reader can choose."),
                "critical": boolean_prop(
                    "Whether the document stays in force for a whole stage run: its section "
                    "in the stage prompt tells the agent to re-read it after a context "
                    "compaction. Left out, the previous version's value is kept (false "
                    "for a new document)."
                ),
                "delivery_frequency": enum_string_prop(
                    "first_turn_only: only the fresh stage prompt carries it. every_turn: "
                    "every resumed turn's message restates it too. Left out, the previous "
                    "version's value is kept (first_turn_only for a new document).",
                    [member.value for member in DeliveryFrequency],
                ),
                "delivery_mode": enum_string_prop(
                    "inline: the stage prompt carries the whole body. pointer: its title, "
                    "summary and artifact_id. omit: nothing. Left out, the previous "
                    "version's value is kept (pointer for a new document).",
                    [member.value for member in DeliveryMode],
                ),
            },
            required=["ticket_id", "title", "body"],
        ),
    },
    {
        "name": McpTool.LIST_ARTIFACTS,
        "description": (
            "List the artifacts on a ticket and, by default, on every ancestor up to its "
            "initiative — where the documents describing a ticket's context are kept. "
            "Returns titles, kinds, summaries and ids, not bodies; read one with "
            "loregarden_read_artifact. Read this before inferring a design decision "
            "from code."
        ),
    },
    {
        "name": McpTool.READ_ARTIFACT,
        "description": (
            "Read one artifact in full by id, with is_latest telling you whether a newer "
            "version of the same document exists (and latest_artifact_id to read it)."
        ),
        "inputSchema": tool_schema(
            properties={"artifact_id": string_prop("Artifact id from loregarden_list_artifacts.")},
            required=["artifact_id"],
        ),
    },
    {
        "name": McpTool.REANCHOR_DOCUMENT,
        "description": (
            "Re-derive and store ONE document's anchor set: the content hash of every "
            "source file its own prose cites. One artifact per call — there is no bulk "
            "form and no selector, because a command that marks every document fresh at "
            "once is a stamp with no witness at scale. The anchor list is derived from "
            "the body's citations and cannot be supplied. Refused while the body has not "
            "changed and no reason is recorded, and refused outright while any already-"
            "anchored source file has been deleted, which is resolved only by editing "
            "the document so it no longer derives from that file."
        ),
        # Runs through DOCUMENT_REANCHOR (services.operations.document_reanchor_operations):
        # its input schema is generated from that operation's args model, below.
    },
]


def _ticket(session: Session, arguments: dict[str, Any]):
    return OrchestrationCallbackService(session).resolve_ticket(
        ticket_id=arguments["ticket_id"],
        workspace_slug=arguments.get("workspace_slug") or None,
    )


def write_document_tool(session: Session, arguments: dict[str, Any]) -> str:
    ticket = _ticket(session, arguments)
    written = write_document(
        session,
        ticket,
        title=arguments["title"],
        body=arguments["body"],
        kind=arguments.get("kind") or DEFAULT_DOCUMENT_KIND,
        summary=arguments.get("summary") or "",
        delivery=DeliveryPatch(
            critical=arguments.get("critical"),
            frequency=arguments.get("delivery_frequency"),
            mode=arguments.get("delivery_mode"),
        ),
    )
    return json.dumps(
        {
            "ok": True,
            "artifact_id": written.artifact.id,
            "ticket": ticket.external_id,
            "kind": written.artifact.kind,
            "title": written.artifact.title,
            "version": written.version,
            "supersedes": written.supersedes,
            "delivery": json.loads(written.artifact.content_json)["delivery"],
        },
        indent=2,
    )


def read_artifact_tool(session: Session, arguments: dict[str, Any]) -> str:
    """One artifact in full — unless it is a document that is not FRESH.

    THIS is the agent read path (lg-code-knowledge-1189 AC7), and the refusal
    belongs here rather than in `ticket_documents.read_artifact` or
    `document_body`: a person reads a document's body through those too, and the
    operator is the only party who can re-anchor one. Refusing them would make
    the whole retrofitted corpus unreadable and therefore unfixable.

    The refusal is a VALUE and never an exception. This runs inside stage-prompt
    assembly for every stage of every ticket, so an exception here is a total
    outage rather than a failed check — and it never returns an empty body,
    which would be indistinguishable from a document that has none.
    """
    payload = read_artifact(session, arguments["artifact_id"])
    artifact = session.get(Artifact, arguments["artifact_id"])
    # Documents only. A log, a diff or a test result derives from no source
    # file, so it has no anchor set to be stale against and withholding one
    # would empty every evidence read in the product.
    if artifact is None or not freshness.is_document(artifact):
        return json.dumps(payload, indent=2)
    status = freshness.state_for(session, artifact, freshness.repo_root_for_read())
    # `as_wire` and not a fourth hand-built spelling: a copy here dropped
    # `drifts` and `foreign_citations`, so the agent reading a withheld
    # document could not see WHICH source had moved or which citation wanted
    # attesting — the two things that say what to do about it.
    payload["freshness"] = freshness.as_wire(status)
    if status.state is not DocumentFreshness.FRESH:
        payload["content"] = {
            "withheld": (
                f"This document's body is not served to an agent while its anchor state is "
                f"{status.state.value}: it may no longer describe the sources it was "
                f"derived from. {status.reason}"
            ),
            "state": status.state.value,
            "remedy": (
                "An operator re-anchors it per document with loregarden_reanchor_document, "
                "or reads it in the Loregarden reader, where the body is still served."
            ),
        }
    return json.dumps(payload, indent=2)


HANDLERS = {
    McpTool.WRITE_DOCUMENT.value: write_document_tool,
    McpTool.READ_ARTIFACT.value: read_artifact_tool,
}
