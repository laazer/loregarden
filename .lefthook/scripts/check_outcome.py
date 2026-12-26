#!/usr/bin/env python3
"""One vocabulary for how a check ended, so four words do not become a fifth copy.

A check — a gate command, a test run, a single test — ends in one of four
states, and this repository already spells that out in three places:

* `GateOutcome` (`server/loregarden/models/domain/gate_enums.py`) splits
  UNAVAILABLE out of FAILED, because a could-not-run handed to the stage's own
  agent costs a timeout, an autofix pass and a whole agent re-run: "no agent
  can install a toolchain it cannot see".
* `judge_test_run.py` resolves a pre-push TEST RUN into four outcomes and exits
  69 for the one it could not run.
* `.lefthook/scripts/workspace-gates.sh` routes the same 69 to a person rather
  than letting a gate pass by not having been built.

This module is the one definition those consumers resolve the words from. It is
deliberately NOT the domain enum: `judge_test_run.py` and
`.github/scripts/suite_timing.py` are hooks and CI scripts that cannot import
`loregarden.models` — every call would pay that import — and a hook's bare
`python3` is 3.9 on macOS. So: standard library only, 3.9 syntax, no state.

`GateOutcome` keeps a pointer here rather than a copy; it is a richer
vocabulary at a different layer (it also carries SKIPPED, DISABLED and TIMEOUT)
and nothing here replaces it.
"""

from __future__ import annotations

from enum import Enum


class CheckOutcome(Enum):
    """How a check ended. Four members, and a fifth is a second answer.

    IN_FLIGHT belongs to a check with a lifecycle — a gate the control plane is
    still running. A finished test run can never record an in-flight test about
    itself, so nothing at the per-test layer writes it.
    """

    PASSED = "passed"
    FAILED = "failed"
    COULD_NOT_RUN = "could_not_run"
    IN_FLIGHT = "in_flight"


#: `sysexits.h` EX_UNAVAILABLE: the check did not run, so it found nothing.
#: Routed to a person, never to the agent whose stage was being checked.
EX_UNAVAILABLE = 69
