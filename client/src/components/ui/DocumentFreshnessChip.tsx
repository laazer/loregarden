/**
 * How a derived document stands against the sources it derives from: the state
 * and the anchor age, in ONE chip.
 *
 * Design decisions D1, D4, D5 and D6 (artifact
 * e4e79202-e8be-427a-a1aa-2e427a3c8e06, lg-code-knowledge-1189). It exists
 * because of the surveyed reference's defect 6: the published site rendered
 * neither the anchor date nor the hash list, so a reader could not tell a page
 * anchored yesterday from one anchored against deleted files.
 *
 * Three rules this file is held to:
 *
 * 1. **One component, three surfaces.** The Outputs table's Title cell, the
 *    reader header and the plan review's document table all render THIS, beside
 *    the title it qualifies. A badge the user must navigate to is a badge nobody
 *    sees, and three surfaces each spelling their own `Drifted` drift apart on
 *    the next change — which is how `statusTone.ts` came to exist.
 * 2. **No tone of its own.** The five states map onto StatusTone's existing six.
 *    A sixth vocabulary beside it would be the mistake `statusTone` was written
 *    to end, and it is the kind of thing a later chip adds quietly.
 * 3. **Never toned by age.** A chip that went amber at thirty days would make a
 *    clock the most visible definition of staleness in the product, which is the
 *    thing this ticket rejects: a timestamp only tells you the clock moved. The
 *    measured median document is 52 days old, so an age tint would colour most
 *    of the corpus and mean nothing.
 *
 * `unanchored` renders QUIETLY — the idle outline, no toast, no header count,
 * no sort priority (and no age only where there is no anchoring to date). It is 1,930 of 1,930 documents on day one, so it is
 * the common case; a mark that shouts on every row teaches the operator within
 * a week to stop reading the mark, which is defect 6 wearing the fix's own hat.
 */

import type { DocumentFreshness, DocumentFreshnessState } from "../../api/types";
import type { StatusTone } from "../../lib/statusTone";
import { formatRelativeAge } from "../../lib/timestamps";

import { StatusChip } from "./StatusChip";

/**
 * D1: five states, five distinct words. Folding two onto one ("Stale") would
 * satisfy any test that only reads the tone, and would be the reference's defect
 * 5 arriving as the fix — a deleted file and an unavailable detector reading the
 * same.
 */
const WORDS: Record<DocumentFreshnessState, string> = {
  fresh: "Fresh",
  drifted: "Drifted",
  unanchored: "Not anchored",
  source_gone: "Source gone",
  detector_unavailable: "Cannot check",
};

/** D4: the mapping onto the existing vocabulary. Nothing is added to it. */
const TONES: Record<DocumentFreshnessState, StatusTone> = {
  fresh: "done",
  drifted: "wait",
  unanchored: "idle",
  source_gone: "bad",
  detector_unavailable: "you",
};

/** What each state means, on hover, where the row has no space to say it.
 *
 * `unanchored` says only that the anchor set does not establish the document's
 * sources, and NOT which of the roads into that state was taken: there are
 * several — never anchored at all, an anchor set missing a source the body
 * cites, an unattested FOREIGN citation, an AMBIGUOUS one, a stored list that
 * cannot be read — and the server already names the one that happened in
 * `reason`. A hardcoded cause here was asserted over every road and
 * contradicted the server inside one tooltip: "Never anchored. 2 citation(s)
 * resolve to no file tracked here…" on a document anchored eleven minutes
 * earlier, beside a reader subtitle printing its anchoring timestamp. */
const TITLES: Record<DocumentFreshnessState, string> = {
  fresh: "Every source this document derives from still holds the content it was anchored to.",
  drifted: "A source this document derives from has changed since it was anchored.",
  unanchored: "This document's anchor set does not establish the sources it derives from.",
  source_gone: "A source this document derives from no longer exists.",
  detector_unavailable: "The anchor check could not run, so nothing was compared.",
};

/** The ONE road into `unanchored` with no anchoring row, and the only one that
 *  can honestly say this. It is also the only one with no age to render. */
const NEVER_ANCHORED = "Never anchored.";

export interface DocumentFreshnessChipProps {
  /**
   * What rode in on the artifact row. `undefined` is a real case and not a bug:
   * a row the server said nothing about reads `Not anchored`, because an ABSENT
   * chip is indistinguishable from a surface that forgot to render one — which
   * is precisely the defect this chip answers.
   */
  freshness: DocumentFreshness | undefined;
  className?: string;
}

export function DocumentFreshnessChip({ freshness, className }: DocumentFreshnessChipProps) {
  const state: DocumentFreshnessState = freshness?.state ?? "unanchored";
  // Keyed on whether there IS an anchoring, not on the state word. "There is no
  // anchoring for an age to be the age of" is true of a document that was never
  // anchored and false of every other road into `unanchored`, and suppressing
  // the age for all of them withheld half of what D1 puts in this component
  // from a document whose anchoring timestamp the reader prints two lines away.
  const neverAnchored = !freshness?.anchored_at;
  const age = neverAnchored ? "" : formatRelativeAge(freshness?.anchored_at);
  const meaning = neverAnchored && state === "unanchored" ? NEVER_ANCHORED : TITLES[state];
  return (
    <StatusChip
      tone={TONES[state]}
      label={age ? `${WORDS[state]} · ${age}` : WORDS[state]}
      title={freshness?.reason ? `${meaning} ${freshness.reason}` : meaning}
      className={className}
    />
  );
}
