/**
 * The Outcome tab beside Friction on `/initiatives/:initiativeId`.
 *
 * NOT BUILT YET — lg-carry-product-896, implement stage. This module exists so
 * `InitiativeOutcome.test.tsx` resolves its import and the client typecheck can
 * run; everything the panel owes is specified in that suite and in ux_answers
 * `84c2bd07`, and every render test in it fails here by design.
 *
 * The implementer replaces this whole file. Reading the props off
 * `OutcomeRollUp` and rendering nothing would be worse than throwing: a blank
 * panel on an initiative that HAS wrong results reads as a clean bill, which is
 * the exact failure this ticket exists to remove.
 *
 * kept-for: lg-carry-product-896 - the Outcome tab this ticket's implement stage wires into InitiativePlanPage
 */

import type { OutcomeRollUp } from "../../../api/initiativeApi";

interface InitiativeOutcomeProps {
  /** The roll-up computed server-side and carried on the polled plan payload. */
  outcome: OutcomeRollUp;
}

export function InitiativeOutcome(_props: InitiativeOutcomeProps): never {
  throw new Error(
    "InitiativeOutcome is not implemented yet (lg-carry-product-896): the " +
      "Outcome panel is owed by the implement stage. See " +
      "__tests__/InitiativeOutcome.test.tsx for the behaviour it must render.",
  );
}
