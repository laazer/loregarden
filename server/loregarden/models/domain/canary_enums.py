"""Vocabulary for the nightly workspace canary (`services.nightly_canary`)."""

from __future__ import annotations

from enum import StrEnum


class CanaryStatus(StrEnum):
    """Where one night's canary for one workspace is."""

    #: Its ticket is queued or running through the workflow.
    RUNNING = "running"
    #: It reached the terminal stage; its tickets are (or are being) purged.
    PASSED = "passed"
    #: It stopped short; `CanaryFailurePoint` says where.
    FAILED = "failed"
    #: No canary started for the night: the server was not running at any
    #: point between its start and the next night's (or the canary was off for
    #: the workspace then). Recorded when the next canary starts.
    MISSED = "missed"
    #: Not run: the workspace's pipeline inputs (`canary_fingerprint`) are the
    #: same as at its last passing canary, which is recent enough
    #: (`nightly_canary_max_skip_days`). The night is accounted for at no cost;
    #: `cause` names the pass it rests on.
    SKIPPED = "skipped"
    #: It stopped on infrastructure, not on the pipeline (a provider's usage
    #: limit or error, the network, a server restart), and again after its one
    #: retry (`canary_transient`). Not a failure card: the doctor reports one
    #: finding per cause across every workspace it hit. `cause` names it.
    TRANSIENT = "transient"


class CanaryFailurePoint(StrEnum):
    """Where a canary stopped. A workflow stage is named in `failed_stage`."""

    NONE = ""
    #: The workspace readiness preflight (`workspace_readiness.workspace_gaps`)
    #: refused before any ticket was created.
    READINESS = "readiness"
    #: The canary could not be set up: its tickets were not created, or the
    #: workspace runs tickets in its shared checkout, so there is no throwaway
    #: worktree to run it in.
    SETUP = "setup"
    #: Its ticket could not be queued.
    DISPATCH = "dispatch"
    #: A workflow stage blocked, parked for a person, or closed the ticket.
    STAGE = "stage"
    #: Still unfinished when its time ran out.
    TIMEOUT = "timeout"


class CanarySwitch(StrEnum):
    """Whether this server starts a workspace's nightly canary, and if not, which switch says so."""

    ON = "on"
    #: The server-wide switch is off (`services.canary_settings`): no workspace gets one.
    OFF_EVERYWHERE = "off_everywhere"
    #: The workspace's orchestration profile sets `canary.enabled: false`.
    OFF_FOR_WORKSPACE = "off_for_workspace"
    #: A sandbox server never starts one: it runs on a copy of the database,
    #: but a queued run would work in the real repositories.
    SANDBOX = "sandbox"


class CanarySwitchSource(StrEnum):
    """Where the server-wide canary switch's value came from (`services.canary_settings`)."""

    #: An operator set it in Settings; the `canary_settings` row holds it.
    STORED = "stored"
    #: Nobody has; `settings.nightly_canary_enabled` (the environment) decides.
    SERVER_DEFAULT = "server_default"


__all__ = ["CanaryFailurePoint", "CanaryStatus", "CanarySwitch", "CanarySwitchSource"]
