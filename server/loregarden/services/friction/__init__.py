"""Friction as data: the record an agent files during any run, and the roll-up.

One loop forcing a person to step in, filed as a typed record rather than a
free-text checkpoint or a hand-made ticket. `schemas` holds everything refused
on shape alone, `record` the write (identity, merge, disagreement), `rollup` the
initiative's view, `evidence` the per-loop read the panel expands into.

**Why this is not the intervention ledger, and why neither absorbs the other.**
The next hand will ask, so the answer is here rather than in a commit message.
`services/intervention_metric.py` is the DERIVED twin: it is computed from
`approvals` and `blocks` rows on a why-did-the-plane-pause axis, and its
vocabulary (`InterventionCause`: GATE, LANDING, HARNESS, …) names what stopped
the run. Friction is an AGENT'S OBSERVATION on a person-role axis — which role a
person was forced into — and it carries an exit ladder, an outside judge and an
improvement metric, none of which an approvals row has or could have. No
`InterventionCause` member is one of the seven roles, and no friction role is
added to it. They stay separate.

It is also not a "finding". That word already means three things here
(`FindingDecision` in `models/domain/discovery_tables.py` for code-review
findings, `monitor_finding`, and the `finding` artifact kind), so this thing is
named `friction` everywhere precisely so the fourth meaning is never created.

Three modules outside this package read it, and a fourth would be a second
answer to one of its two questions: `services/operations/friction_operations.py`
writes, `services/initiative_plan_service.py` rolls up, `api/initiatives.py`
serves the per-loop evidence read. `test_friction_rollup.py` asserts that census.
"""

from __future__ import annotations

from loregarden.services.friction.evidence import evidence_for_loop
from loregarden.services.friction.record import loop_key_for, record_friction
from loregarden.services.friction.rollup import friction_rollup
from loregarden.services.friction.schemas import FrictionRecord, parse_friction

__all__ = [
    "FrictionRecord",
    "evidence_for_loop",
    "friction_rollup",
    "loop_key_for",
    "parse_friction",
    "record_friction",
]
