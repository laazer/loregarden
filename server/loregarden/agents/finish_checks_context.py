"""Tell an agent that writes code which checks run once it reports, so it runs them first.

A stage's transition gate and the commit hook both run after the agent has
reported `pass`, so what either refuses costs another whole run. In the 30 days
to 2026-12-30 the commit hook alone turned back work with `registry-checks` in
24 events and `py-complexity` in 12, and neither was named in any prompt.

The gate commands are read from the workspace's profile and the ticket's
workflow (`collect_gate_commands`), the list the gate itself runs, rather than
copied into role files. The hook is run whole rather than named job by job, for
the same reason. Showing them was not enough (39 gate failures leaving implement in
those 30 days were each another run), so the stage-report `Stop` hook runs the same
list on a claimed pass (`stage_report_checks`), read from `stage_gate_checks` here.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from loregarden.agents.registry import DEBUGGER_AGENT_ID, IMPLEMENTER_AGENTS
from loregarden.models.domain import AgentRun, Ticket, WorkflowStageDef, Workspace
from loregarden.services.gates.gate_runner import (
    build_gate_context,
    collect_gate_commands,
    format_gate_command,
)
from loregarden.services.gates.workflow_gates import workflow_gate_commands_for
from loregarden.services.orchestration_profile import (
    ProfileUnreadableError,
    resolve_orchestration_profile,
)
from sqlmodel import Session

logger = logging.getLogger(__name__)

HEADING = "## Checks that run after you report"

#: The agents whose runs leave code for the hook and the gate to judge.
CODE_WRITING_AGENTS = IMPLEMENTER_AGENTS | {"test_designer", DEBUGGER_AGENT_ID}

HOOK_COMMAND = "git hook run --ignore-missing pre-commit"


@dataclass(frozen=True)
class GateCheck:
    """One of the stage gate's commands as it will run, and how long it may take."""

    command: str
    timeout: int


_INTRO = (
    "When you report `pass`, these run on your work, and your turn does not end while one "
    "fails. Run them yourself after your last edit, from the repository root, and "
    "fix what they report. Never skip or silence one. Failing tests a test-design stage wrote "
    "on purpose are not a failure here."
)
_HOOK = (
    f"**The commit hook.** `git add -A && {HOOK_COMMAND}`. Its "
    "checks read the staged diff, so work you have not staged passes unseen. Do not commit: "
    "the stage does that."
)
_UNREADABLE = (
    "**The stage's gate.** Its commands could not be read from the workspace's orchestration "
    "profile, so they are not listed here; that is not the same as there being none."
)


def build_finish_checks_context(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    repo_root: Path,
    run: AgentRun,
    stages: list[WorkflowStageDef],
) -> str:
    """The block for ``run``, or "" for an agent that does not write code."""
    if run.agent_id not in CODE_WRITING_AGENTS:
        return ""
    lines = [_INTRO, "", f"1. {_HOOK}"]
    try:
        checks = stage_gate_checks(session, ticket, workspace, repo_root, run, stages)
    except ProfileUnreadableError:
        logger.warning(
            "%s: orchestration profile unreadable; its gate commands are not in the prompt",
            ticket.external_id,
            exc_info=True,
        )
        return "\n".join([*lines, f"2. {_UNREADABLE}"])
    if checks:
        lines.append("2. **The stage's gate**, each command as it will run:")
        lines += [f"   - `{check.command}`" for check in checks]
    return "\n".join(lines)


def stage_gate_checks(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    repo_root: Path,
    run: AgentRun,
    stages: list[WorkflowStageDef],
) -> list[GateCheck]:
    """What the gate runs as ``run``'s stage hands over, in its order.

    Raises ``ProfileUnreadableError`` when the workspace's profile cannot be read.
    """
    ordered = sorted(stages, key=lambda stage: stage.order)
    keys = [stage.key for stage in ordered]
    at = keys.index(run.stage_key) if run.stage_key in keys else None
    following = keys[at + 1] if at is not None and at + 1 < len(keys) else ""
    context = build_gate_context(
        workspace=workspace,
        ticket=ticket,
        from_stage=run.stage_key,
        to_stage=following,
        repo_root=repo_root,
        session=session,
    )
    profile = resolve_orchestration_profile(workspace)
    templates = collect_gate_commands(
        profile,
        from_stage=run.stage_key,
        to_stage=following,
        stage_def=ordered[at] if at is not None else None,
        workflow_commands=workflow_gate_commands_for(session, ticket),
    )
    return [
        GateCheck(format_gate_command(each, context), profile.gates.timeout_for(each))
        for each in templates
        if each.strip()
    ]
