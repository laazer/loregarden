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


__all__ = ["CanaryFailurePoint", "CanaryStatus"]
