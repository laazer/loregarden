"""What git automation applies to one ticket.

Two layers: the workspace's orchestration profile sets the policy, and a
ticket may override individual keys. The override stores only the keys that
differ, so a ticket that opted out of auto-merge last week still picks up a
workspace that has since turned on PRs.

The distinction that makes this worth a module: an empty override means
"inherit", which is not the same as an override where every flag is false.
Storing the full config per ticket would freeze that ticket's policy at the
moment someone touched one switch.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from loregarden.core.json_payload import parse_object
from loregarden.models.domain import Ticket, Workspace
from loregarden.services.orchestration_profile import (
    GitAutomationConfig,
    resolve_orchestration_profile,
)
from loregarden.services.repo_default_branch import default_branch
from loregarden.services.workspace_paths import resolve_workspace_root

logger = logging.getLogger(__name__)

#: Keys that are fields of the config and still may not be overridden per
#: ticket. `base_branch` is the whole set: a ticket that could name its own base
#: gave one repository two answers — the tree's publish base and the ticket's own
#: PR base already disagreed — and it could walk through the `target == base`
#: guard that decides whether a landing happens at all
#: (lg-milestone-that-1228). It stays a field of the model, holding the
#: workspace profile's value; only the override layer stops carrying it.
NOT_OVERRIDABLE = frozenset({"base_branch"})

#: Keys a ticket is allowed to override. Anything else in the stored JSON is
#: ignored rather than trusted — the column is written by the API and by
#: agents, and an unknown key means a stale client, not a new feature.
#:
#: Written as a subtraction on purpose: a field added to the model is overridable
#: by default, and only the deliberate exclusions above are spelled out. A
#: hand-listed literal here is what made `base_branch` overridable in the first
#: place, because it was derived from the model and nobody decided it.
OVERRIDABLE = frozenset(GitAutomationConfig.model_fields) - NOT_OVERRIDABLE


def base_branch(workspace: Workspace) -> str:
    """The branch everything in this workspace is cut from and lands onto.

    One answer, and the workspace profile's. Takes no ticket: a ticket parameter
    is the defect this accessor exists to close, because it is what let two
    callers resolve two different bases for one repository.

    A profile that does not name one gets the repository's own default branch
    (`profile_git`), not the schema's `"main"`.
    """
    return profile_git(workspace).base_branch


def declared_base_branch(workspace: Workspace) -> str | None:
    """The base the workspace's own profile names, or `None` if it names none.

    For a caller that must tell "the profile said so" apart from "nothing said
    so and a repository was asked" without asking a repository itself —
    `base_branch`/`profile_git` always answer with a branch, detecting one from
    the checkout when the profile is silent, which is the wrong answer for a
    caller that may run no git subprocess at all.
    """
    git = resolve_orchestration_profile(workspace).git
    if "base_branch" in git.model_fields_set:
        return git.base_branch
    return None


def profile_git(workspace: Workspace) -> GitAutomationConfig:
    """The workspace profile's git policy, with its base branch resolved.

    `base_branch` is taken as written only when the profile sets it; otherwise
    it is the default branch of the workspace's repository. Every reader of the
    workspace's git policy goes through here, so the base a tree is cut from,
    the base it publishes to and the base the settings pane shows are one answer.
    """
    git = resolve_orchestration_profile(workspace).git
    if "base_branch" in git.model_fields_set:
        return git
    detected = default_branch(resolve_workspace_root(workspace))
    return git.model_copy(update={"base_branch": detected})


def _warn_about_dropped(override: dict[str, Any]) -> None:
    """Say which excluded keys were thrown away, once, and where they belong.

    Driven by `NOT_OVERRIDABLE` rather than by the one key it holds today: a
    second exclusion added to that set must be reported too, or it goes back to
    being dropped in silence, which is the behaviour this warning ends.
    Deliberately NOT emitted for a key that is not a field of the config at all —
    that is a stale client's typo, it has always been dropped quietly, and
    warning about it would put one operator message behind every typo.
    """
    dropped = sorted(key for key in override if key in NOT_OVERRIDABLE)
    if not dropped:
        return
    logger.warning(
        "Ignoring per-ticket git override of %s: it is a workspace setting, "
        "configured in the workspace's orchestration profile",
        ", ".join(dropped),
    )


def parse_override(raw: str) -> dict[str, Any]:
    """The ticket's override, as a dict of known keys only."""
    if not raw:
        return {}
    try:
        parsed = parse_object(raw)
    except json.JSONDecodeError:
        logger.warning("Ignoring unparseable ticket git override: %r", raw[:120])
        return {}
    if parsed is None:
        logger.warning("Ignoring non-object ticket git override: %r", raw[:120])
        return {}
    _warn_about_dropped(parsed)
    return {key: value for key, value in parsed.items() if key in OVERRIDABLE}


def serialize_override(override: dict[str, Any]) -> str:
    """Store only known keys, and store nothing at all for an empty override.

    The caller's dict is read, never written: `ticket_manual_edit` holds the body
    it passed in and writes the ticket from it afterwards.
    """
    _warn_about_dropped(override)
    cleaned = {key: value for key, value in override.items() if key in OVERRIDABLE}
    return json.dumps(cleaned, sort_keys=True) if cleaned else ""


def resolve_git_automation(
    workspace: Workspace, ticket: Ticket | None = None
) -> GitAutomationConfig:
    """The effective policy for this ticket in this workspace."""
    base = profile_git(workspace)
    if ticket is None:
        return base

    override = parse_override(ticket.git_automation_json)
    if not override:
        return base

    return GitAutomationConfig.model_validate({**base.model_dump(mode="json"), **override})


def enabled_steps(config: GitAutomationConfig) -> list[str]:
    """The pipeline steps that will actually run, in order.

    Each step depends on the one before it: pushing an uncommitted tree does
    nothing, a PR needs a pushed branch, and auto-merge needs a PR. So the
    sequence stops at the first switch that is off rather than skipping it —
    a config with commit off and open_pr on runs nothing, which is what the
    user asked for even if it is not what they meant.
    """
    steps: list[str] = []
    for name, on in (
        ("commit", config.commit),
        ("push", config.push),
        ("open_pr", config.open_pr),
        ("auto_merge", config.auto_merge),
    ):
        if not on:
            break
        steps.append(name)
    return steps
