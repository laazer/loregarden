# Fixing a bad state

A fix for a bad state (a row, a ticket, a card, a stage that should not be the
way it is) has four jobs, and a fix that does one of them is a quarter of a fix:

1. **Existing.** Repair the rows already in the state, on the live database (a
   migration, or a repair at boot), or show with a read-only query and its count
   that there are none.
2. **Re-entry.** Register an invariant in `services/invariant_registry.py`: a
   detector, a repair, and its re-entry policy. Define the `Invariant(...)` beside
   its detector or in its family's module (`block_invariants`, `landing_invariants`,
   `workflow_invariants`, ...) and add it to `INVARIANTS` there; that list is the
   registration. The reconcile pass runs it on a timer. `DEFECT` means a writer is supposed to make the state unreachable, so
   any violation that entered after the guard landed (`since`) is recorded as an
   `invariant_reentered` finding and escalated to a bug at the first ticket.
   `EXPECTED` means the world enters it legitimately (a PR merged by hand), so
   violations are just repaired. A sweep that repairs and returns a count nobody
   reads cannot tell a guard failing from a guard working; that is what this replaces.
   When only a person can resolve a violation (work to commit or discard), register it
   report-only (`repair=None` plus `unrepaired_action`): every violation is then reported
   on every pass, backlog as `invariant_unrepaired`, because nothing else will clear it.
3. **Prevention.** The guard at every writer, and a test proving it, named as the
   invariant's `prevented_by`. Prefer a test that enumerates the writers
   (`test_block_settlement` is the model) over one that exercises one path.
   The PR names it as `path/to/test_x.py::test_name`, or, for a client fix, a jest
   test as `client/src/.../__tests__/file.test.ts::"its exact name"`. The check
   finds that literal name in an `it`/`test` call; a name built at runtime (a
   `${…}` template, `.each`) or a skipped test fails, so name it literally.
   `prevented_by` stays a pytest test: a server invariant's guard is a server writer.
4. **Learning.** Why the state was reachable, as a rule the next change can use.

**Client fixes and re-entry.** Invariants run server-side on the reconcile timer, and
nothing on the client is their equivalent. If the client wrote the bad state through
the API, it is a row: register the invariant against the row like any other. If it
lives only in the browser (a store, `localStorage`, the URL), answer
`no detector: browser-local state the server never sees`; Existing is then usually
"none persisted", and the jest test carries the weight.

What checks it:

| Where | What | Kind |
|---|---|---|
| `test_invariants.py` | every invariant scheduled once, named by external id, `DEFECT` ones pointing at a test that exists; repair converges on the prod-shape scenario | script |
| Bug ticket's spec stage | a pass with no `loregarden_record_fix_coverage` record is sent back; the record writes the learning to memory | script |
| Tree PR | `publish_tree` writes a `## Fix coverage` block per landed bug from those records | script |
| `PR fix coverage` check + `PreToolUse` precheck | a `fix:` PR, or any PR carrying the section, states the four answers; the invariant must be registered and the test must exist in the checkout | script |
| Architecture review | class or instance, every writer guarded, backlog repaired on live, policy honest, learning a rule | LLM |
| `absorb-adapt` | recurring `invariant_reentered` findings and learnings, clustered into new invariants or gates | LLM |
| `fix-churn` | an honest audit (size against use, fixes against features, invariant growth) that deletes unused machinery first, then replaces a family of bad states still fixed one at a time with one lever: a transition table, a property or crash-point test, a dispatch refusal | LLM |

A fix that leaves nothing persisted (a crash, a wrong label, a typo) says
`**Not a state bug:** <reason>` instead; a state the code cannot read back says
`no detector: <reason>` for re-entry. Both are claims a reviewer checks, like `silent-ok:`.
