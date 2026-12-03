/**
 * Plan payloads for the Appetite band and its two dialogs.
 *
 * Every builder here defaults to the state PRODUCTION IS IN, not the state that
 * is easiest to assert: no appetite, and — once one is set — a baseline whose
 * estimate totals are `null` because pieces carry no estimate. Measured
 * read-only on the live database, 0 of 3510 tickets carry `estimate_low_cycles`
 * and 235 of the 742 pieces with agent runs (32%) have at least one run with no
 * usage. A fixture that led with a numeric range would test a state the system
 * has never been in.
 *
 * `lg-cycles-one-2852` AC6-AC10.
 *
 * The type names mirror the server's payload models one-for-one —
 * `AppetiteView`, `BaselineView`, `BaselinePreview` in
 * `models/domain/initiative_schemas.py`, where `BaselineView` extends
 * `BaselinePreview` with `version`, `accepted_at` and `pieces_added_since`.
 * No renaming on the way across: a translation layer is a second place for the
 * two to disagree about "is this inside the appetite".
 */

import type { AppetiteView, BaselinePreview, BaselineView, InitiativePlan } from "../../../../api/initiativeApi";

/** The measured maximum: the largest live initiative covers 256 pieces in its subtree. */
export const LARGEST_SUBTREE = 256;

/** The measured maximum `initiative_members` list. */
export const LARGEST_MEMBER_LIST = 97;

export function appetite(over: Partial<AppetiteView> = {}): AppetiteView {
  return {
    cycles: 20,
    version: 1,
    original_cycles: 20,
    original_version: 1,
    source: "established",
    note: "",
    frozen_at: null,
    ...over,
  };
}

/** The honest default: pieces carry no estimate, so both bounds are null. */
export function baseline(over: Partial<BaselineView> = {}): BaselineView {
  return {
    version: 1,
    accepted_at: "2026-11-02T09:00:00Z",
    piece_count: 12,
    estimate_low_total: null,
    estimate_high_total: null,
    unestimated_pieces: 12,
    comparable: false,
    exceeds_appetite: false,
    pieces_added_since: 0,
    ...over,
  };
}

export function preview(over: Partial<BaselinePreview> = {}): BaselinePreview {
  return {
    piece_count: 12,
    estimate_low_total: null,
    estimate_high_total: null,
    unestimated_pieces: 12,
    comparable: false,
    exceeds_appetite: false,
    ...over,
  };
}

/**
 * A plan payload carrying only what the band reads.
 *
 * Cast rather than spelled in full: `InitiativePlan` has two dozen scheduling
 * fields the band never touches, and listing them here would make this fixture
 * drift every time the schedule changes.
 */
export function plan(over: Partial<InitiativePlan> = {}): InitiativePlan {
  return {
    id: "init-1",
    external_id: "init-planning-that-7",
    title: "Initiative planning",
    cycles_spent: 0,
    appetite: null,
    baseline: null,
    baseline_preview: null,
    milestones: [],
    nodes: [],
    paces: [],
    critical_path: [],
    cyclic: [],
    lanes: [],
    pending_proposal: null,
    unforecast_milestones: 0,
    ...over,
  } as unknown as InitiativePlan;
}
