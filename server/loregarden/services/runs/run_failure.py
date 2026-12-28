"""Every failed agent run says why it failed, written at one point.

`AgentRun.failure_kind` arrived (migration `20261013_agent_run_failure_kind`)
with one writer, the integration merge turn, and nothing making the other
thirteen places that fail a run fill it in. Two thirds of failed runs then
carried no kind, which hid how often runs die of the harness (a usage limit, a
checkout that could not take its target, a reaped parent) rather than of the
work. `run_state.transition` is the one place a run's status is set, and it
sets the kind with FAILED from `classify_run_failure`; `test_run_state` fails
any other writer, and the `run_failure_kind` invariant repairs and reports a row
that slips past.

The vocabulary is `BlockKind`, classified by `block_classification` plus the
few messages only a run's failure carries (a checkout before the agent
started, a CLI that could not reach its provider). Imports nothing from the
orchestration modules, so those can import it.
"""

from __future__ import annotations

import re

from loregarden.models.domain import BlockKind
from loregarden.services.block_classification import classify_block_message, is_checkout_conflict
from loregarden.services.cli_auth_errors import is_cli_auth_failure, missing_adapter_binary
from loregarden.services.provider_errors import model_unavailable
from loregarden.services.runs.run_errors import RECOVERED_FROM_STDOUT_PREFIX
from loregarden.services.usage_limits import detect_usage_limit

#: How a stage's run reports the checkout that failed before the agent started
#: (`agents/executors/cli.py`, `services/parallel_stage.py`). The prefix is
#: what tells a harness failure from the agent's own.
CHECKOUT_FAILED_PREFIX = "Failed to checkout branch: "

#: How the executor (`agents/executors/cli.py`) reports a run it failed before
#: any agent was spawned. Each one is the control plane's own refusal — an agent
#: the registry lost, a workspace row or repository that is not there, a CLI the
#: OS would not start — so the work was never tried, and a repair *agent* turn
#: cannot clear any of them. They read as WORK until lg-workflow-integrity-3044
#: (32 blocks on a missing tinkercg checkout, 13 on a path too long to spawn),
#: and each earned a repair turn that failed the same way. The executor builds
#: its text from these, so the wording and the classifier cannot drift.
UNKNOWN_AGENT_PREFIX = "Unknown agent: "
UNKNOWN_WORKSPACE_PREFIX = "Unknown workspace for ticket: "
WORKSPACE_MISSING_PREFIX = "Workspace repo path does not exist: "
SPAWN_FAILED_PREFIX = "Failed to spawn agent CLI: "
#: A skill the stage names that is not registered, or a CLI invocation that
#: cannot be resolved (an adapter or model the configuration does not have).
RUN_SETUP_FAILED_PREFIX = "Could not set up the agent run: "
PRE_SPAWN_FAILURE_PREFIXES = (
    CHECKOUT_FAILED_PREFIX,
    UNKNOWN_AGENT_PREFIX,
    UNKNOWN_WORKSPACE_PREFIX,
    WORKSPACE_MISSING_PREFIX,
    SPAWN_FAILED_PREFIX,
    RUN_SETUP_FAILED_PREFIX,
)

#: How a run reads when its executor raised instead of settling it
#: (`agents/executors/raised_run.settled_on_raise`). The control plane failed,
#: not the work: whatever the agent did or did not do, nothing judged it.
EXECUTOR_RAISED_PREFIX = "The executor raised before settling this run: "
#: Failures whose text opens by saying the control plane, not the agent, failed.
_HARNESS_PREFIXES = (*PRE_SPAWN_FAILURE_PREFIXES, EXECUTOR_RAISED_PREFIX)

#: An integration branch refreshed from its target over conflicts
#: (`'integration/x' cannot take 'main': merge conflicts in …`). The ticket
#: branch's own wording is `is_checkout_conflict`; this one names no "before
#: starting", so block classification does not read it, and runs must.
_TARGET_CONFLICT = re.compile(r"cannot take '[^']+': merge conflicts", re.IGNORECASE)


def is_target_conflict(message: str) -> bool:
    """Whether a run failed on its tree's integration branch, not on its own branch.

    The two clear differently: this one by a merge into the integration branch
    (`integration_conflict_hold`), the other by one into the ticket's branch
    (`ticket_merge_turn`).
    """
    return bool(_TARGET_CONFLICT.search(message or ""))


#: A CLI that could not authenticate. A person's hands: a login to refresh.
_CREDENTIAL_SIGNATURES = (
    "saved login in the macos keychain",
    "keychain item already exists",
)

#: Failures of the CLI or its provider, before or instead of the work: the
#: run never got to try. Lowercase; matched as substrings.
_RUN_HARNESS_SIGNATURES = (
    "api error: 5",  # a provider 5xx: "API Error: 529 Overloaded"
    "retriableerror",
    "interrupted by a server restart",
    "invalid mcp configuration",
    "no prompt provided",
    "bun could not find a file",
    "killed as a presumed hang",
)


def states_a_usage_limit(message: str) -> bool:
    """Whether a failed run's reason is its provider refusing on a plan or quota window.

    Asked of `usage_limits`, which owns the providers' refusal vocabulary, not of
    the few phrases `block_classification` lists: Claude's "You've hit your weekly
    limit · resets Dec 17 at 5pm" matched none of those, so on 2026-12-14 six
    canary runs read as WORK, `classify_refusal` skipped them as not the
    provider's, and each ticket blocked instead of moving down the fallback
    chain. A reason recovered from stdout quotes the CLI's last line, which can
    be the agent's own prose, so it counts only with a reset window stated, the
    rule `run_usage_limit` applies to stdout.
    """
    limit = detect_usage_limit(message or "")
    if limit is None:
        return False
    return bool(limit.reset_text) or not (message or "").startswith(RECOVERED_FROM_STDOUT_PREFIX)


def classify_run_failure(text: str) -> BlockKind:
    """The kind a failed run's own failure text supports."""
    message = text or ""
    lowered = message.lower()
    if is_checkout_conflict(message) or is_target_conflict(message):
        return BlockKind.CONFLICT
    if lowered.startswith(tuple(prefix.lower() for prefix in _HARNESS_PREFIXES)):
        return BlockKind.HARNESS
    if any(sig in lowered for sig in _CREDENTIAL_SIGNATURES) or is_cli_auth_failure(message):
        return BlockKind.HUMAN_ACTION
    if model_unavailable("", message):
        # The account's plan refused the model: a person picks another model or
        # plan. Nine of these read as WORK on 2026-12-03 and earned repair turns
        # that the same refusal ended.
        return BlockKind.HUMAN_ACTION
    if states_a_usage_limit(message):
        # The window passing is the fix, not a repair turn: the fallback chain
        # moves the stage on, or the usage-limit wait parks it.
        return BlockKind.HARNESS
    if missing_adapter_binary(message):
        # The CLI was never spawned, so the work was never tried. This read as
        # WORK and earned a repair turn that could not start either.
        return BlockKind.HARNESS
    if any(sig in lowered for sig in _RUN_HARNESS_SIGNATURES):
        return BlockKind.HARNESS
    return classify_block_message(message)
