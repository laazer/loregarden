"""The two tools of the asserted-not-proven debt class.

`loregarden_record_asserted_not_proven` writes one — record, amend, measure or
close, selected by `operation` — and `loregarden_open_claims` reads the class.
The read tool's response is the ONLY operator-readable surface this class has;
there is no page, and a later stage proposing one goes through ui-design first.

The read tool takes exactly four parameters. A filter nobody decided is a
filter nobody can explain, and the four are what `UXD` settled against the
measured volume.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tool_schemas import (
    boolean_prop,
    enum_string_prop,
    number_prop,
    string_list_prop,
    string_prop,
    tool_schema,
)
from loregarden.models.domain import (
    AssertedClaimStatus,
    AssertedNotProvenKind,
    ClaimOperation,
    ClaimOutcome,
    Ticket,
    Workspace,
)
from loregarden.services.asserted_not_proven.listing import (
    QUESTION,
    open_claims,
    owed_test_resolves,
)
from loregarden.services.asserted_not_proven.record import (
    amend_claim,
    claim_slug,
    close_claim,
    record_measurement,
    register_claim,
)
from loregarden.services.asserted_not_proven.schemas import (
    CODE_SITE_FORM,
    TEST_REF_FORM,
    AssertedNotProvenClaim,
    parse_claim,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workspace_paths import resolve_workspace_root

#: The claim's own fields, as the write tool accepts them. Taken from the model
#: so a field added there cannot be silently unreachable through the tool.
_CLAIM_FIELDS = tuple(AssertedNotProvenClaim.model_fields)

ASSERTED_NOT_PROVEN_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.RECORD_ASSERTED_NOT_PROVEN,
        "description": (
            "Record a claim this ticket believes WITHOUT PROOF, or amend, measure or close "
            "one. Recording is the normal path, not a failure to file: a finding or learning "
            "observed once and not proven belongs here rather than being filed as true or "
            "not filed at all. Every claim names the artifact it is OWED as a resolvable "
            f"pointer ({TEST_REF_FORM} for a behaviour, a drafted default or a document "
            f"defect; {CODE_SITE_FORM} for a code site), the fallback if it turns out false "
            "(named, and explicitly NOT BUILT), its upstream identifier and its citation. "
            "Writes are idempotent on (ticket, claim): an identical payload writes nothing. "
            "Amending or closing a claim whose dependent_documents are unanswered is "
            "REFUSED — updating a dependent document is an implementation obligation "
            "tracked as work, not a convention. Read the class with loregarden_open_claims."
        ),
        "inputSchema": tool_schema(
            properties={
                "ticket_id": string_prop("Ticket UUID or external id."),
                "operation": enum_string_prop(
                    "record (file it), amend (change it), measure (attach a measurement to a "
                    "code site's ceiling) or close (settle it with an outcome).",
                    [member.value for member in ClaimOperation],
                ),
                "claim": string_prop("The statement believed without proof. Its identity."),
                "member_kind": enum_string_prop(
                    "behaviour (observed, untested), code_site (knowingly insufficient, "
                    "marked with `ceiling:`), drafted_default (a drafted number, frozen and "
                    "challenged) or document_defect (a defect in a document this depends on).",
                    [member.value for member in AssertedNotProvenKind],
                ),
                "qualifies_because": string_prop("Why this one joins the class."),
                "owed_artifact": string_prop(
                    f"The resolvable pointer it is owed: {TEST_REF_FORM} or {CODE_SITE_FORM}. "
                    "Never prose — prose goes in owed_description."
                ),
                "owed_description": string_prop(
                    "A measurement or reproduction that is not itself a file. Never a "
                    "substitute for owed_artifact."
                ),
                "owed_environment": string_prop(
                    "The environment the proof needs, if it cannot be proven where we develop."
                ),
                "portable_subset": string_prop(
                    "What was split out of it and landed now. Required with owed_environment."
                ),
                "proven_today": string_prop(
                    "The half of the guarantee proven today. Required with owed_environment."
                ),
                "fallback": string_prop(
                    "Where this goes if the claim turns out false — named, and saying it is "
                    "'not built'."
                ),
                "upstream_id": string_prop(
                    "The identifier the claim keeps from where it was decided."
                ),
                "citation": string_prop("The source locator it is traceable to."),
                "dependent_documents": string_list_prop(
                    "Documents a change to this claim obliges an edit to. Each must be "
                    "answered in dependent_document_answers before an amend or a close."
                ),
                "ceiling": string_prop("code_site: the quantity at which this stops holding."),
                "ceiling_quantity": number_prop("code_site: that quantity as a number."),
                "ceiling_unit": string_prop(
                    "code_site: the unit of that quantity. A measurement in another unit "
                    "cannot close it."
                ),
                "upgrade_path": string_prop("code_site: the path off the shortcut."),
                "frozen": boolean_prop("drafted_default: the number is frozen against change."),
                "challenger": string_prop(
                    "drafted_default: the artifact class or gate that owns challenging it, in "
                    "backticks. A role is refused."
                ),
                "routed_ticket": string_prop(
                    "document_defect: the external id of the ticket the defect was routed to."
                ),
                "dependent_document_answers": string_list_prop(
                    "amend/close: one '<document> :: <answer>' per dependent document, the "
                    "answer being the edit that was made or a ticket external id that resolves."
                ),
                "value": number_prop("measure: the measured value."),
                "unit": string_prop("measure: its unit, which must be the ceiling's unit."),
                "outcome": enum_string_prop(
                    "close: proven (the owed artifact landed), falsified (the named fallback "
                    "now applies, and is still not built) or ceiling_reached.",
                    [member.value for member in ClaimOutcome],
                ),
                "evidence": string_prop(
                    f"close/proven: the {TEST_REF_FORM} that proves it, which must exist."
                ),
            },
            required=["ticket_id", "operation"],
        ),
    },
    {
        "name": McpTool.OPEN_CLAIMS,
        "description": (
            f"Answer one question: {QUESTION} Returns the members of the "
            "asserted-not-proven debt class, grouped by kind with a per-group count, "
            "closable first and then the ones whose ticket landed while their proof never "
            "appeared. Merges claims recorded on tickets with `ceiling:` markers scanned out "
            "of the tree, and says how many files it read. An empty class is not a failure."
        ),
        "inputSchema": tool_schema(
            properties={
                "ticket_id": string_prop("Narrow to one ticket (UUID or external id)."),
                "member_kind": enum_string_prop(
                    "Narrow to one kind.",
                    [member.value for member in AssertedNotProvenKind],
                ),
                "status": enum_string_prop(
                    "open (the default; includes closable), closable, settled, or all.",
                    [member.value for member in AssertedClaimStatus],
                ),
                "workspace_slug": string_prop("Workspace the class is scoped to."),
            },
            required=["workspace_slug"],
        ),
    },
]


def _repo_root(workspace: Workspace | None) -> Path | None:
    """The checkout `closable` and the code-site scan are computed against.

    Through `resolve_workspace_root`, never `Path(workspace.repo_path)`. The
    live `loregarden` row stores `repo_path = "."` — every other workspace is
    absolute — and a relative Path resolves against whatever cwd the caller
    happens to have. Measured from the CLI (cwd `server/`) before this was
    fixed: the scan read 1,691 files of a 3,489-file tree and reported
    `scan_truncated: false`, the exact "a partial scan must not read as the
    complete class" failure R7 exists to prevent; the scanned paths came out
    relative to `server/`, so a code-site member's `path/to/file.py:<line>` did
    not resolve from the repo root; markers under `.lefthook/scripts/` and
    `client/` were never read at all; and no member could ever be `closable`,
    so the enumerate tool's primary ordering never fired.

    None when the workspace names no repository: the answer is then about the
    stored rows alone, and `scanned_files` says zero rather than pretending.
    """
    if workspace is None or not workspace.repo_path:
        return None
    return resolve_workspace_root(workspace)


def _vocabulary(enum, value: str | None, field: str, default):
    """A closed-set argument, refused by name rather than coerced."""
    if value is None:
        return default
    try:
        return enum(value)
    except ValueError as exc:
        allowed = ", ".join(member.value for member in enum)
        raise ValueError(f"{field} {value!r} is not one of: {allowed}") from exc


def _answers(raw: list[str] | None) -> dict[str, str]:
    """`['<document> :: <answer>', ...]` as a mapping.

    A list of pairs rather than an object, because the MCP schemas here are
    flat; an entry with no separator is refused rather than dropped, since a
    dropped answer reads as an unanswered document and sends the author
    chasing an edit they already made.
    """
    answers: dict[str, str] = {}
    for entry in raw or []:
        document, separator, answer = entry.partition("::")
        if not separator:
            raise ValueError(
                f"dependent_document_answers entry {entry!r} has no '::' separator; write it "
                "as '<document> :: <the edit that was made, or a ticket external id>'"
            )
        answers[document.strip()] = answer.strip()
    return answers


def _claim_from(arguments: dict[str, Any], ticket: Ticket) -> AssertedNotProvenClaim:
    given = {name: arguments[name] for name in _CLAIM_FIELDS if arguments.get(name) is not None}
    try:
        return parse_claim(given)
    except ValueError as exc:
        raise ValueError(
            f"Asserted-not-proven claim for {ticket.external_id} not recorded: {exc}"
        ) from exc


def _record_asserted_not_proven(session: Session, arguments: dict[str, Any]) -> str:
    svc = OrchestrationCallbackService(session)
    ticket = svc.resolve_ticket(ticket_id=arguments["ticket_id"])
    operation = _vocabulary(ClaimOperation, arguments.get("operation"), "operation", None)
    if operation is None:
        raise ValueError("operation is required: record, amend, measure or close")
    workspace = workspace_for_ticket(session, ticket)
    written = _dispatch(session, ticket, workspace, operation, arguments)
    return json.dumps(
        {
            "ok": True,
            "artifact_id": written.artifact_id,
            "amended": written.amended,
            "ticket": ticket.external_id,
            "operation": operation.value,
        },
        indent=2,
        default=str,
    )


def _dispatch(
    session: Session,
    ticket: Ticket,
    workspace: Workspace | None,
    operation: ClaimOperation,
    arguments: dict[str, Any],
):
    if operation is ClaimOperation.RECORD:
        return register_claim(session, ticket, _claim_from(arguments, ticket))
    if operation is ClaimOperation.AMEND:
        return amend_claim(
            session,
            ticket,
            _claim_from(arguments, ticket),
            _answers(arguments.get("dependent_document_answers")),
        )
    slug = claim_slug(arguments.get("claim") or "")
    if operation is ClaimOperation.MEASURE:
        return record_measurement(
            session,
            ticket,
            slug,
            value=float(arguments["value"]),
            unit=arguments.get("unit") or "",
        )
    outcome = _vocabulary(ClaimOutcome, arguments.get("outcome"), "outcome", None)
    if outcome is None:
        raise ValueError("closing a claim needs an outcome: proven, falsified or ceiling_reached")
    evidence = arguments.get("evidence") or ""
    return close_claim(
        session,
        ticket,
        slug,
        outcome=outcome,
        evidence=evidence,
        dependent_document_answers=_answers(arguments.get("dependent_document_answers")),
        evidence_exists=owed_test_resolves(_repo_root(workspace), evidence),
    )


def _open_claims(session: Session, arguments: dict[str, Any]) -> str:
    workspace_slug = arguments["workspace_slug"]
    workspace = session.exec(select(Workspace).where(Workspace.slug == workspace_slug)).first()
    ticket_id = arguments.get("ticket_id")
    if ticket_id:
        ticket_id = OrchestrationCallbackService(session).resolve_ticket(ticket_id=ticket_id).id
    response = open_claims(
        session,
        workspace_slug=workspace_slug,
        repo_root=_repo_root(workspace),
        ticket_id=ticket_id,
        member_kind=_vocabulary(
            AssertedNotProvenKind, arguments.get("member_kind"), "member_kind", None
        ),
        status=_vocabulary(
            AssertedClaimStatus, arguments.get("status"), "status", AssertedClaimStatus.OPEN
        ),
    )
    return json.dumps(response, indent=2, default=str)


#: Registered in `tool_registry.EXTENDED_TOOLS`, not `execute_tool`'s chain.
HANDLERS = {
    McpTool.RECORD_ASSERTED_NOT_PROVEN.value: _record_asserted_not_proven,
    McpTool.OPEN_CLAIMS.value: _open_claims,
}
