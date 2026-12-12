"""Validated write path for workflow handoff artifacts.

Finishing agents historically hand-wrote ``project_board/checkpoints/<ticket>/
handoff-latest.yaml`` as free-form YAML, with no schema and no catalog at write
time — so they invented item keys the gate rejects, and only found out when the
orchestrator ran the gate much later. This service builds the canonical document from
structured input, stores it (see `handoff_store` for why the database rather than a
committed file), exports the YAML the gate reads to a gitignored scratch tree, then runs
the workspace's *own* handoff gate as the validator and returns its violations so the
agent can self-correct in the same turn.

The frozen catalog stays single-sourced in the workspace gate
(``ci/scripts/gates/handoff_validation_check.py``); loregarden never duplicates it —
it only invokes that gate's ``run()`` in a subprocess for structured validation,
deliberately bypassing ``gate_runner.py`` so no audit-log / gate-results files are
written on a mere authoring attempt.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any, NamedTuple

from loregarden.core.json_payload import as_list, as_object, as_text
from loregarden.models.domain import (
    ArtifactKind,
    ClaimCertainty,
    OrchestratorDecision,
    Ticket,
)
from loregarden.models.domain.enums import HandoffGateSkip
from loregarden.services.evidence import resolve_head_sha
from loregarden.services.git.git_boundary import read_boundary
from loregarden.services.handoff_certainty import standing_of, unresolvable_evidence
from loregarden.services.handoff_committed_work import uncommitted_ticket_work
from loregarden.services.handoff_feed import HandoffItemStatus
from loregarden.services.handoff_pairs import template_runs_pair
from loregarden.services.handoff_requirements import (
    GATE_MODULE_RELPATH,
    HandoffShortfall,
    RequiredItemView,
    handoff_shortfalls,
    required_catalog_keys,
)
from loregarden.services.handoff_store import (
    HANDOFF_SCRATCH_SUBDIR,
    build_handoff_doc,
    export_for_gate,
    store_handoff,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.runs.run_worktree_commit import orchestrator_commits_stage_end
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session

logger = logging.getLogger(__name__)

GATE_PACKAGE_ROOT = "ci/scripts"
VALIDATION_TIMEOUT_SECONDS = 60
VALID_STATUSES = frozenset({"complete", "incomplete", "deferred", "blocked"})

# Imports only the workspace gate module (stdlib + pyyaml) and prints its structured
# result — no gate_runner, so no audit-log / gate-results side effects in the repo.
_VALIDATOR_SRC = (
    "import sys, json\n"
    "sys.path.insert(0, sys.argv[2])\n"
    "from gates.handoff_validation_check import run\n"
    "print(json.dumps(run(json.loads(sys.argv[1]))))\n"
)


class HandoffWriteError(ValueError):
    """Raised for caller-fixable input problems (bad checklist, missing repo)."""


def incomplete_handoff_refusal(
    checklist: list[dict[str, Any]], shortfalls: list[HandoffShortfall]
) -> str:
    """Every item that would hold the stage, and what each needs, in one refusal.

    The verdict holds the stage that wrote a handoff on each of these
    (`handoff_requirements.handoff_shortfalls`, read by
    `stage_verdict._handoff_signals`) and reruns the whole stage. Refusing them
    here costs the author one corrected call in the same turn instead, and
    naming them all at once costs one call, not one per item.
    """
    index = {item["item_key"]: i for i, item in enumerate(checklist)}
    lines = [
        (f"checklist[{index[gap.item_key]}] " if gap.item_key in index else "missing item ")
        + gap.what_it_needs()
        for gap in shortfalls
    ]
    return (
        f"Handoff not stored: {len(shortfalls)} required item(s) would hold this stage "
        f"and rerun it. Fix every one and call again:\n- " + "\n- ".join(lines)
    )


def _refuse_shortfalls(
    session: Session,
    ticket: Ticket,
    from_agent: str,
    to_agent: str,
    checklist: list[dict[str, Any]],
) -> None:
    """Raise, naming them all, when any item would hold the stage that writes this."""
    shortfalls = handoff_shortfalls(
        [RequiredItemView.model_validate(item) for item in checklist],
        required_catalog_keys(session, ticket, from_agent, to_agent),
    )
    if shortfalls:
        raise HandoffWriteError(incomplete_handoff_refusal(checklist, shortfalls))


def _status_and_required(entry: dict[str, Any], *, index: int) -> tuple[HandoffItemStatus, bool]:
    """The item's status and coerced `required` flag.

    Whether the pair holds the stage is `handoff_requirements`' question, asked
    of the whole checklist once it is read (`write_handoff`).
    """
    written = str(entry.get("status", "")).strip()
    if written not in VALID_STATUSES:
        raise HandoffWriteError(
            f"checklist[{index}].status must be one of {sorted(VALID_STATUSES)}, got {written!r}"
        )
    status = HandoffItemStatus(written)
    # `str(True)` is "True", so booleans, 1/0 and the string spellings all read
    # through one path.
    required = str(entry.get("required", True)).strip().lower() in {"1", "true", "yes", "on"}
    return status, required


def _normalize_checklist(raw: Any) -> list[dict[str, Any]]:
    text = as_text(raw)
    if text is not None:
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise HandoffWriteError(f"checklist is not valid JSON: {exc}") from exc
    entries = as_list(raw)
    if not entries:
        raise HandoffWriteError("checklist must be a non-empty list of items")

    items: list[dict[str, Any]] = []
    for i, value in enumerate(entries):
        entry = as_object(value)
        if entry is None:
            raise HandoffWriteError(f"checklist[{i}] must be an object")
        item_key = str(entry.get("item_key", "")).strip()
        label = str(entry.get("item", "")).strip()
        if not item_key:
            raise HandoffWriteError(f"checklist[{i}].item_key is required")
        if not label:
            raise HandoffWriteError(
                f"checklist[{i}].item (label) is required and must match the catalog text for "
                f"{item_key!r}"
            )
        evidence = str(entry.get("evidence", ""))
        status, required = _status_and_required(entry, index=i)

        item: dict[str, Any] = {
            "item_key": item_key,
            "item": label,
            "required": required,
            "status": status.value,
            "evidence": evidence,
            "certainty": _certainty(entry, index=i),
            "evidence_artifact_id": str(entry.get("evidence_artifact_id", "")).strip(),
        }
        evidence_type = str(entry.get("evidence_type", "")).strip()
        if evidence_type:
            item["evidence_type"] = evidence_type
        items.append(item)
    return items


def _certainty(entry: dict[str, Any], *, index: int) -> str:
    """The claim level for one entry, defaulting to the weak one.

    An omitted certainty is INFERRED rather than an error: the field is new, and
    failing every handoff that predates it would take the write path down. What
    is an error is naming a level that does not exist — including `stale`, which
    is derived from the evidence artifact's commit and is not a claim an agent
    may make about its own work.
    """
    raw = str(entry.get("certainty", "")).strip()
    if not raw:
        return ClaimCertainty.INFERRED.value
    try:
        return ClaimCertainty(raw).value
    except ValueError as exc:
        allowed = ", ".join(sorted(c.value for c in ClaimCertainty))
        raise HandoffWriteError(
            f"checklist[{index}].certainty must be one of {allowed}, got {raw!r}"
        ) from exc


class HandoffCounters(NamedTuple):
    """The handoff's counts, derived from its checklist so no agent hand-counts them."""

    #: Required items marked complete with evidence: the workspace gate's own
    #: definition, which it recomputes and must agree with.
    met: int
    #: Required, complete items whose claim still stands (`standing_of(...).proves`).
    proven: int
    total: int


def _counters(session: Session, ticket: Ticket, checklist: list[dict[str, Any]]) -> HandoffCounters:
    """Count the checklist two ways, for the two readers that need different answers.

    `met` is the number the workspace gate checks. The gate recomputes it from the
    exported YAML (`handoff_counter_mismatch`) as a required item that is complete
    with non-empty evidence, and refuses a handoff whose declared figure differs.

    `proven` is the stricter count #157 introduced: a claim that still stands,
    VERIFIED or USER_CONFIRMED and not stale against the current commit. #157 put it
    in `met`, so the gate recounted complete items and refused every handoff whose
    evidence was a path or a statement: 215 runs on 46 blobert tickets, ending in
    blob-sprite-studio-227. The two now live in their own fields.
    """
    head_sha = resolve_head_sha(session, ticket)
    required = [it for it in checklist if it["required"]]
    complete = [it for it in required if it["status"] == "complete"]
    return HandoffCounters(
        met=sum(1 for it in complete if it["evidence"].strip()),
        proven=sum(
            1 for it in complete if standing_of(session, ticket, it, head_sha=head_sha).proves
        ),
        total=len(required),
    )


def _validate_via_workspace_gate(
    repo_root: Path,
    *,
    external_id: str,
    from_agent: str,
    to_agent: str,
    checkpoints_dir: str,
) -> dict[str, Any]:
    """Run the workspace's own handoff gate module against the just-written file.

    Returns a dict with ``ran`` (bool). When ``ran`` is True it also carries
    ``status`` / ``violations`` / ``remediation_hints`` / ``gaps`` from the gate.
    When False it carries ``reason`` and a ``skip`` naming *which* failure it
    was — the caller has to tell a workspace with no gate from a gate that was
    supposed to judge this handoff and could not.
    """
    if not (repo_root / GATE_MODULE_RELPATH).is_file():
        return {
            "ran": False,
            "skip": HandoffGateSkip.ABSENT,
            "reason": f"No handoff gate at {GATE_MODULE_RELPATH}",
        }

    payload = json.dumps(
        {
            "ticket_id": external_id,
            "from_agent": from_agent,
            "to_agent": to_agent,
            "checkpoints_dir": checkpoints_dir,
        }
    )
    try:
        completed = subprocess.run(
            [sys.executable, "-c", _VALIDATOR_SRC, payload, str(repo_root / GATE_PACKAGE_ROOT)],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=VALIDATION_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "ran": False,
            "skip": HandoffGateSkip.TIMED_OUT,
            "reason": f"Gate validation timed out after {VALIDATION_TIMEOUT_SECONDS}s",
        }

    stdout = (completed.stdout or "").strip()
    if completed.returncode == 0 and stdout:
        try:
            result = json.loads(stdout.splitlines()[-1])
        except json.JSONDecodeError:
            return {
                "ran": False,
                "skip": HandoffGateSkip.UNPARSEABLE,
                "reason": f"Gate produced unparseable output: {stdout[:400]}",
            }
        result_object = as_object(result)
        if result_object is None:
            # Valid JSON of the wrong shape — a gate that returns None prints
            # `null`, which parses. Reading `.get` off it raised AttributeError
            # out of this function and out of `write_handoff`, so a gate with a
            # missing return crashed the caller instead of failing closed.
            return {
                "ran": False,
                "skip": HandoffGateSkip.UNPARSEABLE,
                "reason": f"Gate returned {type(result).__name__}, not a result object",
            }
        return {
            "ran": True,
            "status": result_object.get("status", "FAIL"),
            "message": result_object.get("message", ""),
            "violations": result_object.get("violations", []),
            "remediation_hints": result_object.get("remediation_hints", []),
            "gaps": result_object.get("gaps", []),
        }

    stderr = (completed.stderr or "").strip()
    return {
        "ran": False,
        "skip": HandoffGateSkip.ERRORED,
        "reason": f"Gate did not run (exit {completed.returncode}): {stderr[:400]}",
    }


def _record_unvalidated_handoff(
    session: Session,
    *,
    ticket: Ticket,
    artifact_id: str,
    from_agent: str,
    to_agent: str,
    reason: str,
    proven: int,
    total: int,
) -> None:
    """Put an unchecked handoff where a person will see it.

    Filed as its own artifact kind rather than a blocking issue on purpose. Nothing
    was violated — there was no catalog to violate — so blocking the ticket would
    punish a workspace for not having a gate. But a handoff nobody checked is not
    the same as one that passed, and the counters make that concrete: the live
    example on ticket 89 read `required_items_met: 2 of 4` with items marked
    incomplete, written, never validated, and persisting.

    The counters go in the message because they are the part an operator can act
    on without opening anything else.
    """
    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind=ArtifactKind.HANDOFF_NOT_VALIDATED,
        title=f"Handoff not validated — {from_agent} → {to_agent}",
        content={
            "message": (
                f"A handoff was stored for {from_agent} → {to_agent} and no gate checked "
                f"it: {reason}\n\n"
                f"Required items proven: {proven} of {total}. Nothing was violated, because "
                "this workspace has no catalog to violate — but nothing confirmed it "
                "either, and an unvalidated handoff reads as a passed one wherever it is "
                "consumed. Handoff artifact: {artifact}."
            ).format(artifact=artifact_id),
            "run_code": "",
            "agent_id": from_agent,
            "stage_key": ticket.workflow_stage_key or "",
            "command": "",
        },
    )


#: The one workspace-gate verdict loregarden may overrule, and the reason it
#: may: the gate is asking a question loregarden answers with more authority.
#: A frozen pair table in a workspace script says which agent may hand to
#: which; the ticket's own template says which stages actually run in which
#: order, and loregarden is the party executing that order. When the two
#: disagree about a pair the template confirms, the table is stale, not the
#: transition. Every other violation is the gate's to make.
#:
#: Waived from the vocabulary gate because this is the WORKSPACE gate's rule
#: name — blobert's, today — not a value loregarden owns or could enum.
_OVERRULABLE_RULE = "handoff_pair_unknown"  # py-org: allow-string


def _only_violation_is(validation: dict[str, Any], rule: str) -> bool:
    """True when the gate's FAIL rests on exactly one violation, of `rule`.

    Exactly one, on purpose. A FAIL that also carries a catalog violation is a
    real failure that happens to mention the pair; overruling it would discard
    the part the gate was right about.
    """
    violations = validation.get("violations") or []
    return len(violations) == 1 and violations[0].get("rule") == rule


def _template_confirms_pair(
    session: Session, ticket: Ticket, from_agent: str, to_agent: str
) -> bool:
    """Whether this ticket's own stage order hands from `from_agent` to `to_agent`.

    Read from the ticket's workflow INSTANCE — its pinned template version —
    not the latest template, so a ticket mid-run on an older version is judged
    by the stages it actually has. `handoff_pairs` decides which boundaries the
    template has and which agents stand on each side of them.
    """
    _, stages = resolve_ticket_stages(session, ticket)
    return template_runs_pair(stages, from_agent, to_agent)


def write_handoff(
    session: Session,
    *,
    ticket_id: str,
    workspace_slug: str,
    from_agent: str,
    to_agent: str,
    checklist: Any,
) -> dict[str, Any]:
    """Store a ticket's handoff and gate-validate it.

    The handoff is persisted as an artifact row; the YAML the gate reads is exported to
    the gitignored scratch tree, never into the repo's tracked checkpoints. On validation
    FAIL nothing is committed to the database, so a broken authoring attempt never becomes
    the ticket's latest handoff.
    """
    from_agent = str(from_agent).strip()
    to_agent = str(to_agent).strip()
    if not from_agent or not to_agent:
        raise HandoffWriteError("from_agent and to_agent are required")

    normalized = _normalize_checklist(checklist)

    svc = OrchestrationCallbackService(session)
    ticket = svc.resolve_ticket(ticket_id=ticket_id, workspace_slug=workspace_slug)
    workspace = workspace_for_ticket(session, ticket)
    if not workspace:
        raise HandoffWriteError("Workspace not found for ticket")

    workspace_root = resolve_workspace_root(workspace)
    if not workspace_root.is_dir():
        raise HandoffWriteError(f"Workspace repo path does not exist: {workspace_root}")

    _refuse_shortfalls(session, ticket, from_agent, to_agent, normalized)

    dangling = unresolvable_evidence(session, ticket, normalized)
    if dangling:
        # Reported in the gate's own shape so an agent fixes it the same way it
        # fixes a catalog violation — and reported all at once, since one
        # exception per bad item would burn a turn apiece.
        return {
            "artifact_id": "",
            "from_agent": from_agent,
            "to_agent": to_agent,
            "required_items_met": 0,
            "total_required_items": 0,
            "status": "FAIL",
            "message": "Handoff not stored: a VERIFIED claim names no evidence artifact.",
            "violations": [
                {
                    "rule": "handoff_evidence_unresolvable",
                    "message": (
                        f"certainty=verified on {key!r} needs an evidence_artifact_id "
                        f"attached to this ticket"
                    ),
                }
                for key in dangling
            ],
            "remediation_hints": [
                "Attach proof with loregarden_attach_evidence, then use the returned "
                "artifact id as evidence_artifact_id.",
                "Or claim certainty=inferred, which needs no artifact.",
            ],
            "gaps": [],
            "rolled_back": True,
        }

    external_id = ticket.external_id
    counters = _counters(session, ticket, normalized)
    # Read here rather than accepted from the caller: an agent reporting the tree
    # it worked in is the claim, not the evidence for it. The ticket's worktree,
    # not `workspace_root` above — the agent's edits are in the tree the stages ran
    # in, and the gate export below is written there too, since that is the tree
    # the transition gate later runs in (737).
    ticket_root = resolve_ticket_root(session, ticket, workspace)
    boundary = read_boundary(ticket_root)

    # 429. Checked here, before the handoff is stored, because nothing used to
    # commit the work before the next stage read it. Where the orchestrator now
    # commits it when the stage passes, the dirt is reported, not refused: the
    # agent was told to leave it in the tree.
    uncommitted = uncommitted_ticket_work(
        session,
        ticket,
        ticket_root=ticket_root,
        is_ticket_worktree=ticket_root != workspace_root,
        orchestrator_commits=orchestrator_commits_stage_end(session, ticket),
    )
    if uncommitted.blocks_handoff:
        raise HandoffWriteError(uncommitted.message())
    doc = build_handoff_doc(
        external_id=external_id,
        from_agent=from_agent,
        to_agent=to_agent,
        checklist=normalized,
        required_items_met=counters.met,
        total_required_items=counters.total,
        required_items_proven=counters.proven,
        boundary=boundary,
    )

    # Store first, then export: the gate validates what was actually persisted, and a
    # rollback below un-stores it. Flushing without committing keeps the row visible to
    # `export_for_gate` in this session while leaving the transaction abortable.
    artifact = store_handoff(session, ticket=ticket, doc=doc)
    export_for_gate(session, ticket, repo_root=ticket_root)

    validation = _validate_via_workspace_gate(
        ticket_root,
        external_id=external_id,
        from_agent=from_agent,
        to_agent=to_agent,
        checkpoints_dir=HANDOFF_SCRATCH_SUBDIR,
    )
    base: dict[str, Any] = {
        "artifact_id": artifact.id,
        "from_agent": from_agent,
        "to_agent": to_agent,
        "required_items_met": counters.met,
        "required_items_proven": counters.proven,
        "total_required_items": counters.total,
    }

    if not validation["ran"]:
        skip = validation["skip"]
        if skip is not HandoffGateSkip.ABSENT:
            # The gate was there and was supposed to judge this handoff, and did
            # not — it timed out, crashed, or printed something unreadable. Those
            # are operational failures, and storing anyway makes "nobody checked"
            # indistinguishable from "checked and fine" (134). Rolled back on the
            # same path a real FAIL takes, because the handoff is equally unproven.
            session.rollback()
            export_for_gate(session, ticket, repo_root=ticket_root)
            return {
                **base,
                "artifact_id": "",
                "status": "GATE_ERROR",
                "skip": skip.value,
                "message": (
                    f"Handoff not stored: the workspace gate could not judge it "
                    f"({skip.value}). {validation['reason']}"
                ),
                "rolled_back": True,
            }

        # No gate module in this workspace. Structural rather than operational:
        # there is no catalog to have violated, so the handoff stands — but say
        # plainly that nothing checked it, rather than letting "unvalidated" read
        # as "passed" (ticket 88).
        #
        # Saying it to the calling agent is not enough, which is the whole of
        # lg-workflow-integrity-89: the status reached no artifact, event, ticket
        # state or UI, so an operator had no way to learn that a handoff on disk
        # had never been checked. This is now the only branch that still stores
        # an unchecked handoff — 134 rolls the other three back — so it is the
        # only one with something lingering to warn about.
        _record_unvalidated_handoff(
            session,
            ticket=ticket,
            artifact_id=artifact.id,
            from_agent=from_agent,
            to_agent=to_agent,
            reason=str(validation["reason"]),
            proven=counters.proven,
            total=counters.total,
        )
        session.commit()
        return {
            **base,
            "status": "stored_unvalidated",
            "skip": skip.value,
            "message": f"Handoff stored but not gate-validated: {validation['reason']}",
        }

    if validation["status"] == "PASS":
        session.commit()
        return {
            **base,
            "status": "PASS",
            "message": validation.get("message") or "Handoff stored and gate-validated.",
        }

    if _only_violation_is(validation, _OVERRULABLE_RULE) and _template_confirms_pair(
        session, ticket, from_agent, to_agent
    ):
        # The gate does not know this pair; the template does. Loregarden
        # dispatched `from_agent` and is dispatching `to_agent` — it IS the
        # transition — so a frozen list saying otherwise is stale, and the
        # party with less information must not overrule the one executing
        # the order (lg-workflow-integrity-730). Nothing the gate would have
        # checked is lost: on an unknown pair it returns before evaluating the
        # checklist at all. The drift is said out loud rather than absorbed.
        record_orchestrator_decision(
            session,
            ticket,
            decision=OrchestratorDecision.OVERRULED_STALE_GATE,
            stage_key=ticket.workflow_stage_key or "",
            reason=(
                f"Stored the {from_agent} → {to_agent} handoff over the workspace gate: "
                f"its pair table does not know that pair, but this ticket's template "
                f"runs them consecutively. The gate is stale."
            ),
            evidence={"from_agent": from_agent, "to_agent": to_agent, "workspace": workspace.slug},
        )
        session.commit()
        return {
            **base,
            "status": "PASS",
            "message": "Handoff stored. The workspace gate's pair table is stale.",
            "warnings": [
                f"The workspace gate does not know the pair ({from_agent}, {to_agent}); "
                f"this ticket's template runs them consecutively. Update the gate's "
                f"pair table — it has drifted from the workflow."
            ],
        }

    # Validation failed — discard the row so the ticket's latest handoff stays whatever
    # last passed, and re-export so the scratch tree matches the database again.
    session.rollback()
    export_for_gate(session, ticket, repo_root=ticket_root)

    return {
        **base,
        "artifact_id": "",
        "status": "FAIL",
        "message": validation.get("message") or "Handoff failed gate validation; not stored.",
        "violations": validation.get("violations", []),
        "remediation_hints": validation.get("remediation_hints", []),
        "gaps": validation.get("gaps", []),
        "rolled_back": True,
    }
