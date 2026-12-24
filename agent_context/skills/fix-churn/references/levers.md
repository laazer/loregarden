# Levers, by family

One lever per family of defect, not one fix per instance. Each lever below has a
worked example on main; copy its shape.

| The family looks like… | Lever | Worked example |
| --- | --- | --- |
| One column written from many places, each fix adding a guard at one writer | **Transition table:** legal edges in one module, one `transition()` that refuses an illegal edge naming row, edge, caller and legal exits, every writer routed through it, an AST scan test that fails on a direct write | `services/worktree_state.py`, `merge_queue_state.py`, `approval_state.py`, `runs/run_state.py`, `stage_state.py` |
| Stuck states found one sequence at a time | **Property test:** generate sequences of the real events against a real DB and check the invariants after every step; pin each shrunk failure as a replay test | `tests/test_stage_machine_properties.py` (Hypothesis `RuleBasedStateMachine`) |
| State half-written when the server dies | **Crash-point flow:** a real flow, killed before every write, recovered by the server's own boot and reconcile pass, then checked | `tests/crashpoints.py`, `tests/test_crashpoints_*.py` |
| A run dispatched that cannot succeed (quota, missing path, held conflict) | **Refuse before dispatch**, once, with the reason and what lifts it | `runs/provider_dispatch_hold.py`, `integration_conflict_hold.py` |
| A malformed artifact caught after the stage, rerunning the stage | **Refuse at write time** with every shortfall named; keep the after-stage check as the backstop from one shared rule | `handoff_requirements.py` + `handoff_writer.write_handoff` |
| A mechanical step an agent is told to do | Hand to **`vulcan`** | — |
| Friction seen once or twice, not yet a family | Hand to **`absorb-adapt`** | — |

## What a lever's PR carries

- The table or generator, with the evidence for each legal edge (code and live counts).
- Every defect it found: a strict-xfail repro in `test_open_defect_repros.py` and a
  ticket, or the fix in the same PR with the repro moved to the permanent suite.
- A mutation check: revert each guard, its test must fail.
- Runtime: a generated test stays deterministic (derandomized or seeded) and under
  the module setup budget in `tests/slow_test_ceiling.py`.

## The first lever is deletion

Code with no rows behind it is code nobody uses, and it still takes fixes. Before
fixing a family, count the rows its tables hold and the runs that reached it
(read-only). An area whose tables are empty or hold a few dozen rows is deleted
with its tests and its invariants; a family spread over several flat modules is
merged into one owned module, and the PR is judged on net lines removed. Measure
it like any lever: source lines, service-module count and invariant count before
and after. On 2026-12-09 this method named about 35k unused source lines; by
2026-12-17 the tree had grown 33k Python lines and 127 service modules instead.

## When the lever is a freeze instead

If fixes keep landing on files changed in the previous three days, and the
invariant count keeps rising, the machine is growing faster than it is being
made correct. Then the lever is to stop adding machinery: a PR that adds a hold,
card, gate or ledger rule removes or merges another; findings filed mid-run go to
triage, not dispatch. Measure it the same way.
