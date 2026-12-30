"""Tell an agent that writes code which checks run once it reports, so it runs them first.

A stage's transition gate and the commit hook both run after the agent has
reported `pass`, so what either refuses costs another whole run. In the 30 days
to 2026-12-30 the commit hook alone turned back work with `registry-checks` in
24 events and `py-complexity` in 12, and neither was named in any prompt.

The gate commands are read from the workspace's profile and the ticket's
workflow (`collect_gate_commands`), the list the gate itself runs, rather than
copied into role files. The hook is run whole rather than named job by job, for
the same reason. Nothing here enforces anything: the gate and the hook still do.
"""

from __future__ import annotations

import logging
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

_INTRO = (
    "Once you report `pass`, these run on your work, and a failure sends the stage back for "
    "another whole run. Run them yourself after your last edit, from the repository root, and "
    "fix what they report. Never skip or silence one. Failing tests a test-design stage wrote "
    "on purpose are not a failure here."
)
_HOOK = (
    "**The commit hook.** `git add -A && git hook run --ignore-missing pre-commit`. Its "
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
        commands = _gate_commands(session, ticket, workspace, repo_root, run, stages)
    except ProfileUnreadableError:
        logger.warning(
            "%s: orchestration profile unreadable; its gate commands are not in the prompt",
            ticket.external_id,
            exc_info=True,
        )
        return "\n".join([*lines, f"2. {_UNREADABLE}"])
    if commands:
        lines.append("2. **The stage's gate**, each command as it will run:")
        lines += [f"   - `{command}`" for command in commands]
    return "\n".join(lines)


def _gate_commands(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    repo_root: Path,
    run: AgentRun,
    stages: list[WorkflowStageDef],
) -> list[str]:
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
    templates = collect_gate_commands(
        resolve_orchestration_profile(workspace),
        from_stage=run.stage_key,
        to_stage=following,
        stage_def=ordered[at] if at is not None else None,
        workflow_commands=workflow_gate_commands_for(session, ticket),
    )
    return [format_gate_command(each, context) for each in templates if each.strip()]
