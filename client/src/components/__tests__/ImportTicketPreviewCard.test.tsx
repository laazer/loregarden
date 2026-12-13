/**
 * UI-EDGES-SHOWN and UI-PROVENANCE: what one preview card says about the
 * source file behind it, and about each dependency line parsed from it.
 *
 * The collapse rule (UI-VOLUME) and the needs-attention filter (UI-ACTION,
 * UI-ATTENTION) are decided by the stack, not the card, and are tested in
 * `ImportTicketsConfirmModal.test.tsx`. What belongs here is what a card
 * renders once it is open.
 */
import { render, screen, within } from "@testing-library/react";

import type { TicketImportItem } from "../../api/client";
import { ImportTicketPreviewCard } from "../ImportTicketPreviewCard";

/**
 * The preview item as the server will send it (R10): `depends_on`,
 * `source_path` and `source_relative_path` are not on `TicketImportItem` yet,
 * so the fixture is widened here. Drop the cast once `api/types.ts` carries
 * them — the test asserts rendered text either way.
 */
function item(overrides: Record<string, unknown> = {}): TicketImportItem {
  return {
    title: "Card Model",
    work_item_type: "task",
    description: "## Context\n\nDefine the core Card model.",
    acceptance_criteria: ["Card model created"],
    priority: 3,
    milestone: "",
    external_id: "TC-1.1",
    parent_external_id: "",
    parent_ticket_id: null,
    source_format: "md",
    source_label: "TC-1.1-card-model.md",
    source_path: "/Users/x/workspace/loremaker/backlog/sprint-1/TC-1.1-card-model.md",
    source_relative_path: "sprint-1/TC-1.1-card-model.md",
    depends_on: [],
    ...overrides,
  } as unknown as TicketImportItem;
}

function renderCard(ticket: TicketImportItem, total = 1) {
  return render(
    <ImportTicketPreviewCard
      ticket={ticket}
      index={0}
      total={total}
      milestoneOptions={[]}
      existingTickets={[]}
      batchTickets={[ticket]}
      onChange={() => {}}
      onQuickCreateMilestone={() => {}}
      onQuickCreateCapability={() => {}}
      onQuickCreateFeature={() => {}}
    />,
  );
}

/** The field block whose label is `label`, so a value is read in its own row. */
function field(label: string): HTMLElement {
  const node = screen.getByText(label).parentElement;
  if (!node) throw new Error(`no field block for ${label}`);
  return node;
}

describe("UI-PROVENANCE — the source file a card came from", () => {
  it("shows the path relative to the browsed root, not the basename", () => {
    renderCard(item());
    expect(field("Source file")).toHaveTextContent("sprint-1/TC-1.1-card-model.md");
  });

  it("does not fall back to the basename when a relative path is available", () => {
    // The whole point of R4: 56 files in one directory all share a basename,
    // so a basename answers nothing about which file a card is.
    renderCard(item({ source_relative_path: "backlog/sprint-1/TC-1.1-card-model.md" }));
    const block = field("Source file");
    expect(block).toHaveTextContent("backlog/sprint-1/TC-1.1-card-model.md");
    expect(block.textContent).not.toBe("Source fileTC-1.1-card-model.md");
  });

  it("carries the absolute path as the field's title", () => {
    renderCard(item());
    expect(
      within(field("Source file")).getByTitle(
        "/Users/x/workspace/loremaker/backlog/sprint-1/TC-1.1-card-model.md",
      ),
    ).toBeInTheDocument();
  });
});

describe("UI-EDGES-SHOWN — one row per dependency line", () => {
  const WITH_REFS = item({
    depends_on: [
      { ref: "TC-1.2", label: "CardTemplate model", resolution: "in_batch" },
      { ref: "TC-1.3", label: "card block types", resolution: "already_here" },
      { ref: "adam Sprint 1", label: "user model for creator_id FK", resolution: "outside_workspace" },
    ],
  });

  it("lists every parsed line, one row each, in source order", () => {
    renderCard(WITH_REFS);
    // Source order, not sorted and not grouped by resolution: the card shows
    // the file's own list, and an operator compares it against the file.
    const refs = screen.getAllByText(/^(TC-1\.2|TC-1\.3|adam Sprint 1)$/);
    expect(refs.map((node) => node.textContent)).toEqual(["TC-1.2", "TC-1.3", "adam Sprint 1"]);
  });

  it("shows the referenced id in a count-pill with its label beside it", () => {
    renderCard(WITH_REFS);
    const pill = screen.getByText("TC-1.2");
    expect(pill).toHaveClass("count-pill");
    expect(pill.closest("li, tr, div")).toHaveTextContent("CardTemplate model");
  });

  it("reads `In this batch` where the ref resolves to another item in the import", () => {
    renderCard(WITH_REFS);
    expect(screen.getByText("In this batch")).toBeInTheDocument();
  });

  it("reads `Already here` where the ref resolves to an existing workspace ticket", () => {
    renderCard(WITH_REFS);
    expect(screen.getByText("Already here")).toBeInTheDocument();
  });

  it("reads `Outside this workspace` where the ref resolves to neither", () => {
    renderCard(WITH_REFS);
    expect(screen.getByText("Outside this workspace")).toBeInTheDocument();
  });

  it("renders each state as a StatusChip with a distinct tone", () => {
    // A chip is never colour alone, and three states sharing one tone would
    // make `Already here` and `Outside this workspace` indistinguishable to
    // anyone reading the shape rather than the word.
    renderCard(WITH_REFS);
    const tones = ["In this batch", "Already here", "Outside this workspace"].map((label) => {
      const chip = screen.getByText(label).closest(".status-chip");
      expect(chip).not.toBeNull();
      return chip?.getAttribute("data-tone");
    });
    expect(new Set(tones).size).toBe(3);
    expect(tones.every(Boolean)).toBe(true);
  });

  it("takes the resolution from the server and never recomputes it", () => {
    // D1. The card is given no workspace ticket list here, so a client-side
    // resolver would have to render `Outside this workspace` for `TC-1.3`.
    renderCard(
      item({ depends_on: [{ ref: "TC-1.3", label: "", resolution: "already_here" }] }),
    );
    expect(screen.getByText("Already here")).toBeInTheDocument();
    expect(screen.queryByText("Outside this workspace")).not.toBeInTheDocument();
  });

  it("renders a line that carries no label without inventing one", () => {
    renderCard(item({ depends_on: [{ ref: "TC-1.2", label: "", resolution: "in_batch" }] }));
    const row = screen.getByText("TC-1.2").closest("li, tr, div");
    expect(row).toHaveTextContent("TC-1.2");
    expect(row).not.toHaveTextContent("TC-1.2 (TC-1.2)");
  });

  it("renders a ref containing spaces as one pill, not several", () => {
    // 42 of the corpus's 82 lines name a multi-word marker.
    renderCard(
      item({
        depends_on: [{ ref: "adam Sprint 1", label: "user model", resolution: "outside_workspace" }],
      }),
    );
    expect(screen.getByText("adam Sprint 1")).toHaveClass("count-pill");
    expect(screen.queryByText("adam")).not.toBeInTheDocument();
  });
});

describe("UI-EDGES-BOUNDS — the preview does not edit dependency lines", () => {
  it("offers no control that would add, remove or retarget a ref", () => {
    renderCard(
      item({
        depends_on: [
          { ref: "TC-1.2", label: "CardTemplate model", resolution: "in_batch" },
          { ref: "adam Sprint 1", label: "user model", resolution: "outside_workspace" },
        ],
      }),
    );
    // Edges are edited afterwards on the created ticket's own Dependencies
    // card, which confirms before removing one. Two writers for one relation
    // is what this forbids.
    for (const label of ["TC-1.2", "adam Sprint 1"]) {
      const row = screen.getByText(label).closest("li, tr, div");
      expect(within(row as HTMLElement).queryByRole("button")).toBeNull();
      expect(within(row as HTMLElement).queryByRole("textbox")).toBeNull();
      expect(within(row as HTMLElement).queryByRole("combobox")).toBeNull();
    }
  });

  it("shows no dependency section at all when the file declared none", () => {
    // Seven of the 56 files declare `None`; an empty list with a heading is a
    // row that says nothing.
    renderCard(item({ depends_on: [] }));
    expect(screen.queryByText("In this batch")).not.toBeInTheDocument();
    expect(screen.queryByText("Outside this workspace")).not.toBeInTheDocument();
  });
});
