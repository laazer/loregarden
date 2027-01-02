/**
 * The batch-level parent, and the folded blocker list it makes readable.
 *
 * R7: `TicketImportRequest.parent_external_id` is a default for items carrying
 * no parent of their own. The client half of that is deciding, before Import is
 * pressed, which items it would answer for — which is a question about work
 * item TYPES, not just ids: a capability answers for a task and refuses a
 * feature, and one id standing in for the wrong type is a 400 the whole batch
 * dies on rather than a per-item refusal.
 */

import type { TicketImportItem, TicketSummary } from "../../api/client";
import { foldRepeatedImportNotes, groupImportBlockers } from "../importPreviewStack";
import {
  buildImportBatchParentOptions,
  importBatchParentSatisfies,
  importDraftIssues,
  type ImportBatchParent,
  validateImportDraft,
} from "../importTicketPreview";
import { REPEATED } from "../usabilityCheck";

function summary(overrides: Partial<TicketSummary> & Pick<TicketSummary, "external_id">): TicketSummary {
  return {
    id: overrides.external_id,
    title: "Container",
    state: "backlog",
    priority: 3,
    workspace_slug: "loregarden",
    workflow_stage_key: "planning",
    work_item_type: "capability",
    ...overrides,
  } as TicketSummary;
}

const task = (name: string, parent = ""): TicketImportItem => ({
  title: name,
  work_item_type: "task",
  source_label: name,
  parent_external_id: parent,
  acceptance_criteria: ["It works"],
});

const CAPABILITY: ImportBatchParent = {
  external_id: "lg-cap-1",
  work_item_type: "capability",
  label: "lg-cap-1 · Cards",
};

describe("importBatchParentSatisfies", () => {
  it("answers a task's parent requirement with a capability", () => {
    expect(importBatchParentSatisfies(task("a"), CAPABILITY)).toBe(true);
  });

  it("refuses a type that cannot be that item's parent", () => {
    // A capability under a capability is what `validate_parent_assignment`
    // refuses server-side, and it refuses the whole batch mid-import — so the
    // client must not read the default as satisfying this item.
    const capability: TicketImportItem = { title: "c", work_item_type: "capability" };
    expect(importBatchParentSatisfies(capability, CAPABILITY)).toBe(false);
  });

  it("is false with no default, and false for a blank id", () => {
    expect(importBatchParentSatisfies(task("a"), null)).toBe(false);
    expect(importBatchParentSatisfies(task("a"), { ...CAPABILITY, external_id: "  " })).toBe(false);
  });
});

describe("buildImportBatchParentOptions", () => {
  const existing = [
    summary({ external_id: "lg-cap-1", title: "Cards", work_item_type: "capability" }),
    summary({ external_id: "lg-feat-1", title: "Shell", work_item_type: "feature" }),
    summary({ external_id: "lg-m-1", title: "MVP", work_item_type: "milestone" }),
  ];

  it("offers only the types this batch's items require", () => {
    const options = buildImportBatchParentOptions(existing, [task("a"), task("b")]);
    expect(options.map((option) => option.external_id)).toEqual(["lg-cap-1"]);
  });

  it("offers nothing when no item requires a parent", () => {
    const milestone: TicketImportItem = { title: "m", work_item_type: "milestone" };
    expect(buildImportBatchParentOptions(existing, [milestone])).toEqual([]);
  });

  it("keeps the list steady as parents are assigned", () => {
    // Keyed on what the items REQUIRE, not on what they are still missing: a
    // list that shrank as each card was filled in would drop the operator's own
    // selection out from under them halfway through 56 of them.
    const before = buildImportBatchParentOptions(existing, [task("a"), task("b")]);
    const after = buildImportBatchParentOptions(existing, [task("a", "lg-cap-1"), task("b", "lg-cap-1")]);
    expect(after).toEqual(before);
  });

  it("includes a container this batch will itself create, marked as new", () => {
    const quick: TicketImportItem = {
      title: "Ported",
      work_item_type: "capability",
      external_id: "c-ported",
      source_format: "quick",
    };
    const options = buildImportBatchParentOptions([], [task("a"), quick]);
    expect(options).toHaveLength(1);
    expect(options[0].label).toBe("c-ported · Ported (new)");
  });
});

describe("validateImportDraft with a batch default", () => {
  const corpus = Array.from({ length: 56 }, (_, n) => task(`TC-${n}.md`));

  it("holds every parentless item when there is no default", () => {
    expect(validateImportDraft(corpus)).toHaveLength(56);
  });

  it("clears all 56 with one default of the right type", () => {
    expect(validateImportDraft(corpus, CAPABILITY)).toEqual([]);
  });

  it("still holds an item the default cannot parent", () => {
    const feature: TicketImportItem = { title: "f", work_item_type: "feature", source_label: "f.md", acceptance_criteria: ["It works"] };
    expect(validateImportDraft([...corpus, feature], CAPABILITY)).toEqual([
      "f.md: assign a parent work item before importing",
    ]);
  });

  it("does not let the default excuse a missing title", () => {
    const untitled = { ...task("blank.md"), title: "" };
    expect(validateImportDraft([untitled], CAPABILITY)).toEqual(["blank.md: title is required"]);
  });
});

describe("groupImportBlockers", () => {
  const parentIssues = (count: number) =>
    importDraftIssues(Array.from({ length: count }, (_, n) => task(`TC-${n}.md`)));

  it("names every issue in full at the threshold", () => {
    const rows = groupImportBlockers(parentIssues(REPEATED));
    expect(rows).toHaveLength(REPEATED);
    expect(rows[0]).toBe("TC-0.md: assign a parent work item before importing");
  });

  it("folds one sentence repeated past the threshold into a single counted row", () => {
    const rows = groupImportBlockers(parentIssues(REPEATED + 1));
    expect(rows).toEqual([
      `${REPEATED + 1} items — assign a parent work item before importing: ` +
        `TC-0.md, TC-1.md, TC-2.md and ${REPEATED - 2} more`,
    ]);
  });

  it("keeps distinct reasons apart, and names a lone item rather than counting it", () => {
    const untitled = { ...task("blank.md"), title: "" };
    const rows = groupImportBlockers(importDraftIssues([...Array.from({ length: REPEATED }, (_, n) => task(`TC-${n}.md`)), untitled]));
    expect(rows).toHaveLength(2);
    expect(rows).toContain("blank.md: title is required");
    expect(rows.some((row) => row.startsWith(`${REPEATED + 1} items —`))).toBe(true);
  });
});

describe("foldRepeatedImportNotes", () => {
  /**
   * A parse-time note, which is the only kind the preview's `warnings` can now
   * carry: lg-carry-product-3281 deleted the per-item parent warning, because
   * it was computed once at preview time and a draft edit could falsify it.
   * This fixture used to be built from that sentence and stayed green while
   * pinning a line nothing emits — the fold is sentence-agnostic, so what it
   * folds is a fixture choice, and the choice must not teach a dead channel.
   */
  const parseNote = (count: number) =>
    Array.from({ length: count }, (_, n) => `TC-${n}.md: declares no description`);

  it("leaves a short list of notes exactly as the server wrote them", () => {
    const notes = parseNote(3);
    expect(foldRepeatedImportNotes(notes)).toEqual(notes);
  });

  it("folds one sentence repeated past the threshold", () => {
    // The corpus's own volume: 56 copies of one line in the Notes field, which
    // now renders un-gated and so may sit above a live Import button.
    const rows = foldRepeatedImportNotes(parseNote(56));
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatch(/^56 items — declares no description/);
    expect(rows[0]).toContain("and 53 more");
  });

  it("keeps a note carrying no label verbatim rather than folding it away", () => {
    const rows = foldRepeatedImportNotes([...parseNote(56), "Two files declare no title"]);
    expect(rows).toContain("Two files declare no title");
  });
});
