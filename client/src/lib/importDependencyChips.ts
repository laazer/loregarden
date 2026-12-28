/**
 * How a parsed dependency line reads on a preview card.
 *
 * The three outcomes are decided on the server (D1) and arrive on the item as
 * `resolution`; this module only says what each one is called and which tone
 * it wears. One mapping, so the expanded card's row and the collapsed card's
 * summary chip can never disagree about what `already_here` is called.
 *
 * The tones are deliberately three distinct ones, and deliberately none of the
 * failure tones: a ref naming something outside this workspace is kept and
 * counted, never an error (R8).
 */

import type {
  TicketImportDependencyRef,
  TicketImportDependencyResolution,
} from "../api/client";
import type { ChipStatus } from "./statusTone";

const CHIPS: Record<TicketImportDependencyResolution, ChipStatus> = {
  /** Another item in this same import: the edge lands when the batch lands. */
  in_batch: { tone: "run", label: "In this batch" },
  /** A ticket the workspace already holds: the edge points at live work. */
  already_here: { tone: "done", label: "Already here" },
  /** Neither — kept verbatim in the description, counted, and no edge. */
  outside_workspace: { tone: "idle", label: "Outside this workspace" },
};

/** The chip for one line, falling back to the foreign reading for an unknown word. */
export function dependencyChip(resolution: string | undefined): ChipStatus {
  return CHIPS[resolution as TicketImportDependencyResolution] ?? CHIPS.outside_workspace;
}

/**
 * One chip per distinct STATE, in the order the states first appear.
 *
 * A collapsed card is one row: the busiest file in the corpus carries four
 * in-batch lines, and four identical chips would defeat the collapse the row
 * exists for.
 */
export function distinctDependencyChips(
  dependencies: TicketImportDependencyRef[] | undefined,
): ChipStatus[] {
  const seen = new Set<string>();
  const chips: ChipStatus[] = [];
  for (const dependency of dependencies ?? []) {
    const chip = dependencyChip(dependency.resolution);
    if (seen.has(chip.label)) continue;
    seen.add(chip.label);
    chips.push(chip);
  }
  return chips;
}
