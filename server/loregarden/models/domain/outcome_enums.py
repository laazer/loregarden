"""The observed outcome ladder, and why a run has no rung (lg-verdict-outcome-137).

Two vocabularies, one module, because they are the two halves of one answer:
`OutcomeRung` says how a run ended when the control plane could tell, and
`UndeterminedReason` says why it could not. A row carries exactly one of them.

They live here rather than in `enums.py` (1438 lines against a 1500 cap) and
rather than beside the derivation in `services/observed_outcome`, because
`agent_runs` needs both as column types and `models/` must not import
`services/`. `memory_enums.py` is the precedent for the sibling module.

`OutcomeRung` was the memory layer's own learning-flavoured enum in
`memory_enums` until this ticket, when the ladder stopped being that layer's
private answer and became the run's. **The four string values are unchanged**
by the rename, which is of the symbol only: they are persisted in
`learning_applications.outcome` (14,533 live rows) and now in
`agent_runs.observed_outcome`.
"""

from __future__ import annotations

from enum import Enum


class OutcomeRung(str, Enum):
    """How a finished run actually ended, observed rather than self-reported.

    Derived from what the control plane recorded about the run — gate
    evaluations, reroute ledgers, block classifications — and never from what
    the run's agent said about itself. Ordered best to worst; when a run earns
    several, the worst one is its rung.
    """

    CLEAN_PASS = "clean_pass"
    PASSED_AFTER_AUTOFIX = "passed_after_autofix"
    REROUTED = "rerouted"
    BLOCKED = "blocked"


class UndeterminedReason(str, Enum):
    """Why a graded run carries no rung — a reason, never a null rung.

    Both facts used to be one `Settlement(settled=True, rung=None)`, which read
    as "settled, nothing to say" at two sites that meant different things. A
    reader cannot tell "we did not measure this run" from "we measured and
    nothing recorded explains it", and the second is the population worth
    reporting on (sibling lg-verdict-outcome-3008).
    """

    #: Nothing about the run is measurable: it was cancelled, never started, or
    #: belongs to no ticket, so there is no window to read signals in.
    NOTHING_TO_MEASURE = "nothing_to_measure"
    #: The run is terminal, did not succeed, and no later signal can arrive —
    #: yet nothing recorded in its window explains how it ended.
    NO_SIGNAL_IN_WINDOW = "no_signal_in_window"
