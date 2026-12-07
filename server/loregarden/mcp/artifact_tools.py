"""`loregarden_attach_evidence`. `loregarden_attach_artifact` is the `artifact_attach` operation."""

from __future__ import annotations

import json
from typing import Any

from sqlmodel import Session

from loregarden.agents.registry import get_agent
from loregarden.models.domain import AgentRun
from loregarden.services.artifact_content import parse_content_object
from loregarden.services.evidence import ARTIFACT_KIND as EVIDENCE_ARTIFACT_KIND
from loregarden.services.evidence import (
    EVIDENCE_KINDS,
    EVIDENCE_META_KEY,
    FULL_SUITE_EVIDENCE_KIND,
    STATIC_GATES_EVIDENCE_KIND,
    full_suite_refusal,
    resolve_head_sha,
)
from loregarden.services.review_kit import ingest_review_kit


def attach_evidence(
    session: Session, svc, ticket, arguments: dict[str, Any], *, run_id: str | None
) -> str:
    """Record proof of behaviour, stamped with the commit it proves."""
    evidence_kind = arguments["evidence_kind"]
    if evidence_kind == STATIC_GATES_EVIDENCE_KIND:
        raise ValueError(
            f"{STATIC_GATES_EVIDENCE_KIND} is recorded by the orchestrator from the transition "
            "gate it ran, never attached by a run."
        )
    if evidence_kind not in EVIDENCE_KINDS:
        raise ValueError(
            f"Unknown evidence_kind '{evidence_kind}'. Valid kinds: {', '.join(EVIDENCE_KINDS)}"
        )
    # Who may record the kind is decided here, like the sha below: a run
    # choosing its own kind could claim a full suite it never ran.
    if evidence_kind == FULL_SUITE_EVIDENCE_KIND:
        run = session.get(AgentRun, run_id) if run_id else None
        refusal = full_suite_refusal(
            _run_skill(run) if run is not None else "",
            stage_key=run.stage_key if run is not None else "",
        )
        if refusal:
            raise ValueError(refusal)
    raw = parse_content_object(arguments.get("content_json"))
    if EVIDENCE_META_KEY in raw:
        raise ValueError(
            f"content_json may not carry {EVIDENCE_META_KEY!r}: the control plane writes it, "
            "to say what it observed."
        )
    # A `review` block's screenshots are copied in here, before the artifact
    # exists, so a refused kit leaves no row pointing at missing captures.
    content = ingest_review_kit(ticket.id, raw)
    # Stamped here, not taken from the agent: an agent choosing its own sha can
    # claim proof against a commit its work predates.
    artifact = svc.attach_artifact(
        ticket,
        kind=EVIDENCE_ARTIFACT_KIND,
        title=arguments.get("title", ""),
        content=content,
        evidence_kind=evidence_kind,
        commit_sha=resolve_head_sha(session, ticket),
        run_id=run_id,
    )
    return json.dumps(
        {"ok": True, "artifact_id": artifact.id, "commit_sha": artifact.commit_sha}, indent=2
    )


def _run_skill(run: AgentRun) -> str:
    """The skill a run was given: its own, else its agent's default (as the prompt chose it)."""
    own = (run.skill_name or "").strip()
    if own:
        return own
    agent = get_agent(run.agent_id) or {}
    return (agent.get("default_skill") or "").strip()
