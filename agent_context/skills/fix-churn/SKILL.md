---
name: fix-churn
description: An honest audit of a codebase that spends its effort repairing itself — answer "is this good work, and what would you delete first?" with numbers, not adjectives, then cut, then put one structural lever on each defect family that stays, and re-measure. Use when asked for a blunt assessment, when fix commits outnumber features, when tickets keep stalling, or when the invariant count keeps climbing. Not for one ticket's bug; repeated friction that is not yet a family is absorb-adapt.
---

# Fix-churn — be the blunt reviewer, then do the cut

Answer the question a reviewer with nothing to lose would ask: **is this good
work, and which 40% would you delete first?** Every claim carries its number.
Say what is good once; say what is wrong without softening; mark what you did
not measure. Flattery and hedging cost the reader the decision.

1. **Measure size, use and churn** (`references/audit.md`, `references/measure.md`):
   lines per area against rows in its tables; files bunched just under a size cap
   (a gate gamed, not a seam found); rules against the code (banned patterns
   still present, waivers); instruction weight every turn pays; fix vs feature vs
   refactor commits; fixes on recent fixes; invariant growth; open vs done backlog.
2. **Give the verdict.** What is good, briefly. Then each problem with its
   number and what it costs. Trace every row in a bucket before quoting its
   count, and check a filter's convention (`NULL` vs `''`) before trusting a zero.
3. **Delete first, in tiers:** features whose tables are empty or nearly so;
   flat modules that do one job under many names, merged into one owner; the
   machines that refill the backlog faster than it drains. Name what to keep.
4. **For what stays and still churns, one lever per family**
   (`references/levers.md`): a transition table, a property or crash-point test,
   a refusal before dispatch or at write time; a mechanical step goes to `vulcan`.
   Each defect a lever finds gets a strict-xfail repro and a ticket.
5. **Land it and re-measure.** One PR per change through the merge queue, judged
   on net lines removed where it cuts. Re-run step 1 later; if the tree grew
   after a verdict to shrink it, that is the finding.

Rules: diagnose, don't re-roll. Do every part of the ask. Read command output
whole. Register an invariant only for a state a named writer reaches and nothing
repairs. Never run the full server suite locally; the merge queue does.
