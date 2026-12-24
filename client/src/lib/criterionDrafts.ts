/** The acceptance-criteria editor's rows, and the lists they save as. */

/**
 * The write-time cap, mirrored from `services.acceptance_criteria.MAX_ACCEPTANCE_CRITERIA`.
 *
 * Spelled here once, beside `draftCriteria`, because this is already the module
 * that mirrors the server's `normalize_criteria`, and the readout has to render
 * before any request. `test_ticket_size_guard.py::test_the_client_cap_constant_matches_the_servers`
 * reds if the two drift.
 */
export const MAX_ACCEPTANCE_CRITERIA = 12;

/** One row of the criteria editor. `key` is local and stable across renames.
 *
 * `id` is the criterion's stable server id, or "" for a row added here. It
 * rides along through a rewording, so the save tells the server this is the
 * same criterion in new words (and its old proof reads as stale). */
export interface CriterionDraft {
  key: number;
  text: string;
  checked: boolean;
  id: string;
}

let nextCriterionKey = 0;

export function newCriterionDraft(text = '', checked = false, id = ''): CriterionDraft {
  nextCriterionKey += 1;
  return { key: nextCriterionKey, text, checked, id };
}

/** `ids` pairs with `criteria` by position; a ticket read without them gives "" (new). */
export function criteriaDrafts(criteria: string[], checked: string[], ids: string[] = []): CriterionDraft[] {
  const done = new Set(checked);
  return criteria.map((text, index) => newCriterionDraft(text, done.has(text), ids[index] ?? ''));
}

/** Trimmed, blanks dropped — mirrors the server's normalize_criteria. */
export function draftCriteria(rows: CriterionDraft[]): string[] {
  return rows.map((row) => row.text.trim()).filter((text) => text.length > 0);
}

/** The id of each criterion `draftCriteria` keeps, in the same order. */
export function draftCriterionIds(rows: CriterionDraft[]): string[] {
  return rows.filter((row) => row.text.trim().length > 0).map((row) => row.id);
}

export function draftChecked(rows: CriterionDraft[]): string[] {
  return rows.filter((row) => row.checked).map((row) => row.text.trim()).filter((text) => text.length > 0);
}
