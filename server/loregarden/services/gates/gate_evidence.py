"""A transition-gate evaluation, recorded as commit-stamped evidence.

The transition gate already runs every configured static check at each stage
boundary, but its verdict reached nobody downstream: reviewers re-ran the same
commands by hand (295 of 916 review-class runs in the 30 days to 2026-12-07).
This turns the evaluation the orchestrator watched return into a
`static_gates_green` record a later stage can rely on, the way it already
relies on `full_suite_green`.

What makes it trustworthy, and why each piece is here:

- **Observed, not inferred.** Written only by `record_gate_evaluation`, after
  `run_transition_gates` returned, and it names the context artifact that
  evaluation wrote. A crashed or killed gate never reaches here, whatever files
  it left on disk.
- **Keyed on the commit and the configuration.** The commit is the checkout's
  HEAD, and only for a clean tree (the gate judged exactly that commit). The
  configuration is a digest of the gate list in force, so a stamp recorded
  under one set of gates is not honoured after the set changes
  (`gate_config_digest`).
- **Every attempt has a status.** A failed or unavailable evaluation is
  recorded too, as such: "could not be asked" reads differently from "nobody
  tried", and a stage cannot report a pass over a check recorded against its
  tree as not passing (`stage_verdict._recorded_check_signals`).
"""

from __future__ import annotations

import hashlib
import json
import logging

from loregarden.models.domain import (
    Artifact,
    EvidenceStatus,
    GateOutcome,
    ObservedRunKind,
    Ticket,
)
from loregarden.services.evidence import (
    ARTIFACT_KIND,
    EVIDENCE_META_KEY,
    STATIC_GATES_EVIDENCE_KIND,
    EvidenceMeta,
    ObservedRun,
    non_passing_checks_now,
)
from loregarden.services.orchestration_profile import GatesConfig
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from loregarden.services.worktree_snapshot import read_tree
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: How each gate outcome is recorded. SKIPPED and DISABLED ran no command, and a
#: check that examined nothing is not evidence of anything, so they record none.
_STATUS_BY_OUTCOME: dict[GateOutcome, EvidenceStatus] = {
    GateOutcome.PASSED: EvidenceStatus.ESTABLISHED,
    GateOutcome.FAILED: EvidenceStatus.FAILED,
    GateOutcome.UNAVAILABLE: EvidenceStatus.UNAVAILABLE,
    GateOutcome.TIMEOUT: EvidenceStatus.UNAVAILABLE,
}

_TITLE_VERB: dict[EvidenceStatus, str] = {
    EvidenceStatus.ESTABLISHED: "passed",
    EvidenceStatus.FAILED: "failed",
    EvidenceStatus.UNAVAILABLE: "could not run",
}


def gate_config_digest(gates: GatesConfig) -> str:
    """A digest of what a gate evaluation checks: the profile's commands and script.

    Order-free: the gates stop at the first failure, so the order changes which
    failure is reported first, never whether every command passed. A command
    added, removed or re-flagged changes it.
    """
    configuration = {
        "commands": sorted(command for command in gates.commands if command.strip()),
        "transition_script": gates.transition_script,
    }
    return hashlib.sha256(json.dumps(configuration, sort_keys=True).encode("utf-8")).hexdigest()


def record_gate_evidence(
    session: Session,
    callbacks,
    ticket: Ticket,
    *,
    outcome: GateOutcome,
    config_digest: str,
    commands: tuple[str, ...],
    failing_command: str,
    message: str,
    observed_ref: str,
) -> Artifact | None:
    """Record the evaluation `observed_ref` names as `static_gates_green`, or nothing.

    Nothing when no command was configured (`commands` empty: the evaluation
    stopped before it reached them), for an outcome that ran no command, and for
    a tree that is dirty or could not be read: then no commit describes what the
    gate judged, and a stamp on HEAD would claim proof for a tree it never saw.
    """
    status = _STATUS_BY_OUTCOME.get(outcome)
    if status is None or not commands or not config_digest:
        return None
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        logger.warning(
            "%s: gate %s but the ticket has no workspace; no evidence recorded",
            ticket.external_id,
            outcome.value,
        )
        return None
    tree = read_tree(resolve_ticket_root(session, ticket, workspace))
    if tree.dirty_paths is None or tree.dirty_paths or not tree.head_sha:
        logger.info(
            "%s: gate %s on a tree no commit describes (%s); no evidence recorded",
            ticket.external_id,
            outcome.value,
            "unreadable" if tree.dirty_paths is None else f"{len(tree.dirty_paths)} dirty path(s)",
        )
        return None
    meta = EvidenceMeta(
        status=status,
        observed=ObservedRun(kind=ObservedRunKind.GATE_EVALUATION, ref=observed_ref),
        config_digest=config_digest,
        commands=list(commands),
        reason="" if status is EvidenceStatus.ESTABLISHED else message,
    )
    title = f"Static gates {_TITLE_VERB[status]} at {tree.head_sha[:12]}"
    if failing_command and status is not EvidenceStatus.ESTABLISHED:
        title = f"{title}: {failing_command}"
    # One INSERT and one commit: the row and its status are written together, so
    # no reader ever sees a record without the status that says what it is.
    return callbacks.attach_artifact(
        ticket,
        kind=ARTIFACT_KIND,
        title=title,
        content={
            EVIDENCE_META_KEY: meta.model_dump(mode="json"),
            "command": failing_command,
            "message": message,
        },
        evidence_kind=STATIC_GATES_EVIDENCE_KIND,
        commit_sha=tree.head_sha,
    )


def excuse_failed_gates(session: Session, ticket: Ticket, *, why: str) -> None:
    """Mark the failed gate record at the current tree as not this ticket's to fix.

    The gate lets a ticket past a failure in files it does not own, and the record of
    that failure then refused every later pass on the same tree
    (`stage_verdict._recorded_check_signals`): lg-hive-office-2872 ran verify six times
    on one commit on 2026-12-24. The record stays failed, so nobody reads the gates as
    green; it only stops holding this ticket's passes.
    """
    for record in non_passing_checks_now(session, ticket):
        if (
            record.artifact.evidence_kind != STATIC_GATES_EVIDENCE_KIND
            or record.meta.status is not EvidenceStatus.FAILED
        ):
            continue
        content = json.loads(record.artifact.content_json)
        excused = record.meta.model_copy(update={"excused": why})
        content[EVIDENCE_META_KEY] = excused.model_dump(mode="json")
        record.artifact.content_json = json.dumps(content)
        session.add(record.artifact)
    session.commit()
