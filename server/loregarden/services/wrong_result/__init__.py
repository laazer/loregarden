"""Wrong results as data: the record an agent files during any run, and the roll-up.

One correctness defect in work the pipeline COMPLETED, filed as a typed record
rather than a free-text checkpoint or a hand-made ticket. `schemas` holds
everything refused on shape alone, `record` the write (identity, resolution, the
one amendment), `rollup` the initiative's view and the reading computed from it.

**Why this is not friction, and why neither absorbs the other.** The next hand
will ask, so the answer is here rather than in a commit message.
`services/friction/` records EFFORT: every place planning needed a person, a
workaround or hand-written glue. This records OUTCOME: work that ran smoothly,
needed nobody, landed on main, and is wrong. That run generates no friction, so
it writes no friction record; it completes, so it counts as progress — and an
initiative with only the first instrument reads as succeeding. The whole ticket
exists because the friction count could not see a wrong result. So counting
wrong results and counting friction loops are two queries over two tables,
neither reading the other's rows, and neither vocabulary gains a member for the
other's sake: no `DiscoveredBy` member is a `FrictionRole`, no `FrictionExit` is
a discovery route, and none is added. The only thing taken across is
`ticket_ids_in_plan_graph` — one definition of "under this initiative", so the
two counts cannot be scoped differently — and `services/friction/` is not edited
at all.

It is also not the intervention ledger. `services/intervention_metric.py` is the
DERIVED twin, computed from `approvals` and `blocks` rows on a
why-did-the-plane-pause axis; its vocabulary names what stopped the run. A wrong
result is an agent's observation that finished work was incorrect, which no
approvals row has or could have.

And it is NOT a "finding". That word already means three things here
(`FindingDecision` in `models/domain/discovery_tables.py` for code-review
findings, `monitor_finding`, and the `finding` artifact kind), and
`services/friction/__init__.py` forbids a fourth. This thing is named
`wrong_result` everywhere — table, package, tool — precisely so the fourth
meaning is never created.

**Recording one moves nothing.** A filing is evidence, not a workflow
transition: it leaves the tickets row count, the ticket's state, its revision,
its `workflow_stage_key` and every `CriterionSettlement` row for that ticket
unchanged, and emits no state-change event. The prohibition is enforced by what
this package does not import, not by a promise — see `record`'s docstring.
"""

from __future__ import annotations

from loregarden.services.wrong_result.record import record_wrong_result, result_key_for
from loregarden.services.wrong_result.rollup import outcome_rollup, read_outcome
from loregarden.services.wrong_result.schemas import WrongResultRecord, parse_wrong_result

__all__ = [
    "WrongResultRecord",
    "outcome_rollup",
    "parse_wrong_result",
    "read_outcome",
    "record_wrong_result",
    "result_key_for",
]
