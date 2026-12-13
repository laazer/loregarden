/**
 * The operator's plan review surface — DECLARED HERE, NOT YET BUILT.
 *
 * This module exists so the props contract the test-design stage fixed is one
 * named thing the whole suite imports, rather than a shape each test file
 * guesses at. The behaviour is specified by criteria UI-QUESTION, UI-ACTION,
 * UI-REAL-DATA and the five UI-STATE-* criteria on lg-carry-product-820, and is
 * pinned by `__tests__/TicketStudioPlanReview*.test.tsx`.
 *
 * The body throws rather than returning a placeholder: a placeholder that
 * rendered an empty table would let a state test pass against a surface that
 * answers nothing, which is the one failure mode a red suite exists to prevent.
 * The implement stage replaces the body; the props below are the agreed names,
 * and moving one of them is a deliberate change made in this file and in the
 * tests together.
 *
 * kept-for: lg-carry-product-820 - test-design fixes this surface's props
 * contract and pins it with __tests__/TicketStudioPlanReview*.test.tsx; the
 * implement stage wires it into TicketStudioPanel.tsx so the app reaches it.
 */

import type {
  TicketStudioCommitLedger,
  TicketStudioDraftItem,
  TicketStudioPlanDocument,
} from "../../api/types";

/** Where the commit is: nothing started, running, or stopped part-way. */
export type PlanCommitState = "idle" | "pending" | "error";

export interface TicketStudioPlanReviewProps {
  /** The draft, in the session's own parent-first order. */
  items: TicketStudioDraftItem[];
  /** The approved document index, rendered as the second table. */
  documents: TicketStudioPlanDocument[];
  /** The workspaces in play, for the grouping and the filter facet. */
  planWorkspaces: string[];
  commitState: PlanCommitState;
  /** Read from the session WHILE a commit runs; null before one starts. */
  ledger: TicketStudioCommitLedger | null;
  /** True while the draft read is in flight. */
  isLoading?: boolean;
  /** A failed draft read, or a failed or interrupted commit. */
  error?: unknown;
  onToggleInclude: (ref: string, include: boolean) => void;
  onOpenItem: (ref: string) => void;
  onCommit: () => void;
  /** Offered only after a commit stopped part-way. */
  onResume?: () => void;
  /** The empty state's one live control. */
  onScope?: () => void;
  /** The filtered-to-nothing state's one live control. */
  onClearFilters?: () => void;
}

export function TicketStudioPlanReview(_props: TicketStudioPlanReviewProps): never {
  throw new Error(
    "TicketStudioPlanReview is not implemented yet (lg-carry-product-820): the test-design stage " +
      "fixed its props contract; the implement stage builds the surface.",
  );
}
