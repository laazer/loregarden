"""Fixtures shared by the asserted-not-proven suites (spec `6d686e57`).

Two suites need the same well-formed claim and the same ticket: one pins the
record's validation and lifecycle, the other pins the enumeration and the PR
section. A second copy of this payload would drift, and a drifted copy still
passes its own assertions.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from loregarden.models.domain import (
    Artifact,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from sqlmodel import Session

#: A BEHAVIOUR claim with every required field answered. The owed artifact is a
#: resolvable `path.py::test_name`, as R2 requires of every document-shaped kind.
BEHAVIOUR_CLAIM: dict[str, Any] = {
    "claim": "the worktree reaper never removes a checkout with uncommitted work",
    "member_kind": "behaviour",
    "qualifies_because": "observed once while drafting; no checked-in test exercises it",
    "owed_artifact": "server/tests/test_worktree_lifecycle.py::test_reaper_keeps_dirty_checkouts",
    "fallback": "refuse every removal and report the cost to the operator — named, not built",
    "upstream_id": "lg-code-knowledge-1055",
    "citation": "WG §.lefthook/scripts/workspace-gates.sh:34",
}

#: A CODE_SITE claim: the owed artifact is the marked line, and the ceiling is
#: the quantity that lets the member be closed rather than only accumulate.
CODE_SITE_CLAIM: dict[str, Any] = {
    "claim": "the artifact listing loads every row of a ticket before it filters",
    "member_kind": "code_site",
    "qualifies_because": "a knowingly insufficient read, marked at the site with ceiling:",
    "owed_artifact": "server/loregarden/services/ticket_documents.py:196",
    "fallback": "page the read and merge per page — named, not built",
    "upstream_id": "lg-code-knowledge-1055",
    "citation": "TD §services/ticket_documents.py:196",
    "ceiling": "500 artifacts on one ticket",
    "ceiling_quantity": 500.0,
    "ceiling_unit": "artifacts",
    "upgrade_path": "paginate the read and merge per page",
}

#: A DRAFTED_DEFAULT claim: frozen, and challenged by an artifact class in
#: backticks, never by a role (AC7 is verbatim on that point).
DRAFTED_DEFAULT_CLAIM: dict[str, Any] = {
    "claim": "the enumerate cap of 200 members is the right ceiling for this class",
    "member_kind": "drafted_default",
    "qualifies_because": "a drafted number the parent does not pin; registered and frozen",
    "owed_artifact": "server/tests/test_asserted_not_proven_listing.py::test_the_cap_is_stated",
    "fallback": "raise the cap and paginate instead — named, not built",
    "upstream_id": "lg-code-knowledge-1055",
    "citation": "UXD §AC12(c)",
    "frozen": True,
    "challenger": "`spec-review`",
}

#: A DOCUMENT_DEFECT claim: a defect in a document this one depends on, routed
#: to a ticket rather than silently absorbed (AC9).
DOCUMENT_DEFECT_CLAIM: dict[str, Any] = {
    "claim": "the plan names the workspace-gate list CHECKERS; it is GATES",
    "member_kind": "document_defect",
    "qualifies_because": "a defect in a document this spec depends on, found while drafting",
    "owed_artifact": "server/tests/test_ceiling_marker_gate.py::test_the_gate_is_in_the_workspace_gates_list",
    "fallback": "read the list from the dispatcher at gate time — named, not built",
    "upstream_id": "lg-code-knowledge-1055",
    "citation": "PLAN §step 0",
    "routed_ticket": "lg-code-knowledge-1055",
}


def claim_values(base: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
    """A copy of ``base`` (BEHAVIOUR by default) with ``overrides`` applied."""
    values = dict(base if base is not None else BEHAVIOUR_CLAIM)
    values.update(overrides)
    return values


def make_workspace(session: Session, repo_path: str) -> Workspace:
    workspace = Workspace(slug=f"anp-{uuid4().hex[:8]}", name="ANP", repo_path=repo_path)
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


def make_ticket(
    session: Session,
    workspace: Workspace,
    *,
    title: str = "A capability that believes something without proof",
    state: TicketState = TicketState.IN_PROGRESS,
    number: int = 1,
) -> Ticket:
    ticket = Ticket(
        external_id=f"{workspace.slug}-{number}",
        ticket_number=number,
        workspace_id=workspace.id,
        title=title,
        work_item_type=WorkItemType.CAPABILITY,
        state=state,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def artifact_payload(session: Session, artifact_id: str) -> dict[str, Any]:
    artifact = session.get(Artifact, artifact_id)
    assert artifact is not None, f"no artifact {artifact_id}"
    return json.loads(artifact.content_json or "{}")
