/**
 * What a width constraint may NOT change about the import batch-defaults rows —
 * lg-carry-product-3310, criteria R2, R6, R9, R10, R12.
 *
 * The fix itself is one CSS rule, and a stylesheet cannot be wrong about these:
 * what breaks them is a *different* fix. The wrong one that reads as right is
 * shortening the option labels — the box stops overflowing, the probe reports
 * clean, and the operator can no longer tell two `lg-carry-product-33xx` items
 * apart. R2 says the option lists are unchanged "the same options, the same
 * order, the same text", so these assertions run against the real
 * `buildImportBatchParentOptions` rather than a fixture of labels, and a diff
 * that touches it fails here before any browser is opened.
 *
 * These tests pass today, which is correct and is the point: they are the
 * standing half of the criteria, and the halves that are not built yet are
 * measured in `importBatchDefaultsWidth.test.ts` (the rule) and
 * `scripts/probe-import-confirm-overflow.mjs` (the boxes). jsdom lays nothing
 * out, so nothing here asserts a width.
 */
import { render, screen, within } from "@testing-library/react";

import type { TicketImportItem, TicketSummary } from "../../api/client";
import {
  buildImportBatchParentOptions,
  buildImportMilestoneOptions,
} from "../../lib/importTicketPreview";
import { ImportBatchDefaults, type ImportBatchDefaultsProps } from "../ImportBatchDefaults";

/** Titles at the length the live workspace holds — the 217-character labels the defect is driven by. */
const LONG_TITLE =
  "A timing claim is a ratio against a baseline measured in the same run, and a configuration that " +
  "cannot take effect gets a fresh process before the next assertion is allowed to read it";

function ticket(overrides: Partial<TicketSummary> = {}): TicketSummary {
  return {
    id: "t-1",
    external_id: "lg-adopt-from-2353",
    title: LONG_TITLE,
    work_item_type: "capability",
    milestone: "m-1",
    ...overrides,
  } as unknown as TicketSummary;
}

function draft(overrides: Partial<TicketImportItem> = {}): TicketImportItem {
  return {
    title: "Card Model",
    work_item_type: "task",
    description: "",
    acceptance_criteria: [],
    priority: 3,
    milestone: "",
    external_id: "TC-1.1",
    parent_external_id: "",
    parent_ticket_id: null,
    source_format: "md",
    source_label: "TC-1.1-card-model.md",
    ...overrides,
  } as unknown as TicketImportItem;
}

const EXISTING: TicketSummary[] = [
  ticket(),
  ticket({ id: "t-2", external_id: "lg-carry-product-3281", title: `Another ${LONG_TITLE}` }),
  ticket({
    id: "t-3",
    external_id: "lg-milestone-that-782",
    title: LONG_TITLE,
    work_item_type: "milestone",
  }),
];

/** 56 parentless items, the corpus the defect was found on. */
const DRAFTS: TicketImportItem[] = Array.from({ length: 56 }, (_, i) =>
  draft({ external_id: `TC-${i}`, source_label: `TC-${i}.md` }),
);

function renderDefaults(overrides: Partial<ImportBatchDefaultsProps> = {}) {
  const props: ImportBatchDefaultsProps = {
    disabled: false,
    optionsLoading: false,
    existingTickets: EXISTING,
    draftTickets: DRAFTS,
    milestoneOptions: buildImportMilestoneOptions(EXISTING, DRAFTS),
    parentOptions: buildImportBatchParentOptions(EXISTING, DRAFTS),
    parentRequired: true,
    parentlessCount: DRAFTS.length,
    bulkMilestoneId: "",
    onBulkMilestoneChange: jest.fn(),
    onApplyBulkMilestone: jest.fn(),
    batchParentId: "",
    onBatchParentChange: jest.fn(),
    onQuickCreateMilestone: jest.fn(),
    onQuickCreateFeature: jest.fn(),
    onQuickCreateCapability: jest.fn(),
    ...overrides,
  };
  return render(<ImportBatchDefaults {...props} />);
}

/** The two batch selects, by the label each is associated with (R12). */
function batchSelects() {
  return {
    milestone: screen.getByLabelText("Assign milestone to all") as HTMLSelectElement,
    parent: screen.getByLabelText("Parent for items with none") as HTMLSelectElement,
  };
}

describe("the option lists a width fix may not shorten (R2)", () => {
  it("offers the full label, untruncated, as the option's own text", () => {
    // The wrong fix that reads as right. If a diff shortens the labels instead
    // of constraining the box, the overflow is gone and the operator can no
    // longer tell two `lg-carry-product-33xx` items apart. The truncation is a
    // paint-time ellipsis on a box, not a shorter string, and the full label
    // stays recoverable by opening the list.
    renderDefaults();
    const { parent } = batchSelects();
    const texts = [...parent.options].map((option) => option.text);
    expect(texts).toContain(`lg-adopt-from-2353 · ${LONG_TITLE}`);
    expect(texts.some((text) => text.includes("…") || text.includes("..."))).toBe(false);
  });

  it("keeps the `external_id · title` shape, so the leading id identifies the option", () => {
    // R6 truncates at the END for this reason: the first ~21 characters name
    // the item and the tail is prose nobody chooses on. A fix that moved the id
    // to the end would make the ellipsis hide the only part that identifies it.
    renderDefaults();
    const { parent } = batchSelects();
    for (const option of [...parent.options].slice(1)) {
      expect({ text: option.text, shaped: /^\S+ · /.test(option.text) }).toEqual({
        text: option.text,
        shaped: true,
      });
    }
  });

  it("keeps the option order `buildImportBatchParentOptions` sorts them into", () => {
    renderDefaults();
    const { parent } = batchSelects();
    const rendered = [...parent.options].slice(1).map((option) => option.value);
    expect(rendered).toEqual(buildImportBatchParentOptions(EXISTING, DRAFTS).map((o) => o.external_id));
  });
});

describe("the loading state (R9)", () => {
  it("shows both placeholders verbatim and disables the controls, with no spinner", () => {
    renderDefaults({ optionsLoading: true });
    const { milestone, parent } = batchSelects();
    expect(milestone).toBeDisabled();
    expect(parent).toBeDisabled();
    expect(milestone.options[0]?.text).toBe("Loading milestones…");
    expect(parent.options[0]?.text).toBe("Loading work items…");
    // The placeholder option IS the wait. A skeleton or a spinner here would be
    // a second answer to the same question, and would resize as it went.
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(document.querySelector(".skeleton")).toBeNull();
  });

  it("disables `Apply to all` while loading and leaves Cancel's siblings alone", () => {
    renderDefaults({ optionsLoading: true });
    expect(screen.getByRole("button", { name: "Apply to all" })).toBeDisabled();
    // The quick-creates stay live while the options load: they are how the
    // operator answers an empty list, and nothing they do needs the query.
    expect(screen.getByRole("button", { name: "+ Milestone" })).toBeEnabled();
  });
});

describe("the empty state (R10)", () => {
  it("says what is missing and names the way out, not an error", () => {
    renderDefaults({ parentOptions: [], milestoneOptions: [] });
    const { milestone, parent } = batchSelects();
    expect(parent.options[0]?.text).toBe("Nothing here can be their parent yet — create one");
    expect(milestone.options[0]?.text).toBe("Choose milestone…");
    // The way out the copy names has to be beside it. A constraint that pushed
    // the quick-creates off the row would leave the sentence pointing at
    // nothing — which is what R10's last clause refuses.
    expect(screen.getByRole("button", { name: "+ Capability" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "+ Feature" })).toBeInTheDocument();
  });

  it("is not dressed as the error state", () => {
    // R11: a failed options query renders as this exact sentence today
    // (ImportTicketsConfirmModal.tsx:148, `?? []`). Recorded as a non-blocking
    // finding, not fixed here — so the one thing this change must not do is
    // make the empty state read like a failure.
    renderDefaults({ parentOptions: [], milestoneOptions: [] });
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("button", { name: /retry/i })).toBeNull();
  });
});

describe("keyboard, focus and the accessible name (R12)", () => {
  it("keeps each select reachable by its own label, in DOM order", () => {
    renderDefaults();
    const { milestone, parent } = batchSelects();
    // `getByLabelText` above already proves the `<label htmlFor>` association;
    // this pins the order Tab visits them in.
    const order = [...document.querySelectorAll("select, button, input")].filter(
      (el) => el === milestone || el === parent,
    );
    expect(order).toEqual([milestone, parent]);
  });

  it("leaves the truncated value as the select's own text, with no title attribute", () => {
    // R6: `ts_text_overflow_check.cjs` only suggests a `title` in its message
    // strings and does not require one, and at 390 CSS px there is no hover to
    // serve. The value staying the select's own text is also what keeps a
    // screen reader reading the whole option despite the visual ellipsis — a
    // wrapper span or an aria-label naming a shortened string would not.
    renderDefaults();
    const { milestone, parent } = batchSelects();
    for (const select of [milestone, parent]) {
      expect(select.getAttribute("title")).toBeNull();
      expect(select.getAttribute("aria-label")).toBeNull();
      expect(select.tabIndex).toBe(0);
    }
  });

  it("announces the list state on the select itself, not a wrapper", () => {
    renderDefaults();
    const { parent } = batchSelects();
    expect(parent.getAttribute("aria-expanded")).toBe("false");
    expect(parent.getAttribute("aria-haspopup")).toBe("listbox");
  });
});

describe("in flight (R12)", () => {
  it("disables every control in the block while the import runs", () => {
    renderDefaults({ disabled: true });
    const { milestone, parent } = batchSelects();
    expect(milestone).toBeDisabled();
    expect(parent).toBeDisabled();
    expect(screen.getByRole("button", { name: "Apply to all" })).toBeDisabled();
    for (const label of ["+ Milestone", "+ Capability", "+ Feature"]) {
      expect(screen.getByRole("button", { name: label })).toBeDisabled();
    }
  });

  it("refuses `Apply to all` until a milestone is chosen", () => {
    renderDefaults({ bulkMilestoneId: "" });
    expect(screen.getByRole("button", { name: "Apply to all" })).toBeDisabled();
  });

  it("offers it once one is", () => {
    // The other direction: a guard that disabled the button unconditionally
    // would satisfy the case above and ship a dead control.
    renderDefaults({ bulkMilestoneId: "lg-milestone-that-782" });
    expect(screen.getByRole("button", { name: "Apply to all" })).toBeEnabled();
  });
});

describe("the hint beside the parent row", () => {
  it("names how many items the default answers for", () => {
    // R6's question — "what single parent can I give all of these without
    // touching a card" — is answered by the select and this sentence together,
    // and R1's overflow is what made the sentence unreadable at 390px.
    const { container } = renderDefaults();
    const hint = within(container).getByText(/56 items carry no parent/);
    expect(hint).toBeInTheDocument();
  });
});
