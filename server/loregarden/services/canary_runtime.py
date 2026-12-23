"""The model and effort a nightly canary's stages run on.

A canary exercises the plumbing (dispatch, worktree, handoffs, gates), not the
judgment of the model: on 2026-12-11..18 a canary spent 3-15M tokens, mostly on
claude-opus-5, to write one line. So its feature ticket carries its own
orchestration runtime pin, written in the transaction that creates it
(`nightly_canary._create_tickets`). The ticket tier outranks the stage, agent
and workspace pins (`cli_settings.resolve_model_for_adapter`), and only the
canary's ticket holds it: a real ticket's model is never consulted or changed.
An environment pin (`LOREGARDEN_CLAUDE_MODEL`) still wins, as it does for
every run.
"""

from __future__ import annotations

import json

from loregarden.config import settings
from loregarden.services.cli_settings import EFFORT_PIN_ADAPTERS, INHERIT_ADAPTER


def canary_runtime_json() -> str:
    """The canary feature's `orchestration_runtime_json`, from the canary settings.

    The adapter is left to the workspace: the canary should run the provider a
    real ticket would, on its cheapest tier. An empty setting inherits. No Codex
    model is pinned: Codex lists its models per account, so the canary runs the
    workspace's own, which was checked against that list when it was saved
    (`codex_model_availability.require_available_codex_model`).
    """
    pins = {
        "cli_adapter": INHERIT_ADAPTER,
        "claude_model": settings.nightly_canary_claude_model.strip(),
    }
    for adapter in sorted(EFFORT_PIN_ADAPTERS):
        pins[f"{adapter}_effort"] = settings.nightly_canary_effort
    return json.dumps(pins, sort_keys=True)
