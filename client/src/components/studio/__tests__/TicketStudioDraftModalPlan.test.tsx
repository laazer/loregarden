/**
 * The draft modal, widened to the plan's vocabulary (UI-ACTION).
 *
 * "Editing opens the existing `TicketStudioDraftModal` (`ModalShell`), never
 * inline: title `Draft ticket`, submit `Save draft item`, gaining a workspace
 * `<Select>` over the session's plan workspaces (an unregistered slug still
 * shows, so a stale draft never silently loses its choice) and
 * dependency/relation pickers over the other draft refs plus free-text external
 * ids; the result lands back as the updated row."
 *
 * The modal already exists; this file pins only what this ticket adds, plus the
 * two labels the criterion fixes (the current submit reads "Save to draft").
 * `TicketStudioDraftModal.test.tsx` next door keeps the rest.
 */

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { TicketStudioDraftModal } from "../TicketStudioDraftModal";

import type { TicketStudioDraftItem } from "../../../api/types";

const PLAN_WORKSPACES = ["loregarden", "lore-eden", "loremaker", "tinkercg"];

function item(overrides: Partial<TicketStudioDraftItem> = {}): TicketStudioDraftItem {
  return {
    ref: "f-1",
    work_item_type: "feature",
    parent_ref: null,
    title: "A draft item",
    description: "",
    acceptance_criteria: [],
    priority: 2,
    workspace_slug: "loregarden",
    depends_on: [],
    related_to: [],
    selected: true,
    ...overrides,
  };
}

function renderModal(
  overrides: Partial<React.ComponentProps<typeof TicketStudioDraftModal>> = {},
) {
  const onSave = jest.fn();
  const onClose = jest.fn();
  const subject = overrides.item ?? item();
  const view = render(
    <TicketStudioDraftModal
      item={subject}
      allItems={overrides.allItems ?? [subject, item({ ref: "f-2", title: "Another item" })]}
      workflowOptions={[]}
      planWorkspaces={PLAN_WORKSPACES}
      isOpen
      onClose={onClose}
      onSave={onSave}
      {...overrides}
    />,
  );
  return { ...view, onSave, onClose };
}

describe("the labels the criterion fixes", () => {
  it("titles the modal Draft ticket", () => {
    renderModal();

    expect(screen.getByText("Draft ticket")).toBeTruthy();
  });

  it("labels the submit Save draft item", () => {
    renderModal();

    expect(screen.getByRole("button", { name: "Save draft item" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Save to draft" })).toBeNull();
  });
});

describe("the workspace select", () => {
  it("offers every plan workspace", () => {
    renderModal();

    const select = screen.getByLabelText("Workspace");
    for (const slug of PLAN_WORKSPACES) {
      expect(within(select).getByRole("option", { name: new RegExp(slug) })).toBeTruthy();
    }
  });

  it("shows a slug the plan does not register rather than dropping it", () => {
    // "a stale draft never silently loses its choice" — the same decision the
    // workflow select already makes for an unknown template slug.
    renderModal({ item: item({ workspace_slug: "retired-workspace" }) });

    const select = screen.getByLabelText("Workspace") as HTMLSelectElement;

    expect(select.value).toBe("retired-workspace");
    expect(within(select).getByRole("option", { name: /retired-workspace/ })).toBeTruthy();
  });

  it("offers an explicit no-workspace choice for an initiative item", () => {
    renderModal({ item: item({ work_item_type: "initiative", workspace_slug: "" }) });

    const select = screen.getByLabelText("Workspace") as HTMLSelectElement;

    expect(select.value).toBe("");
  });

  it("lands the chosen workspace back on the saved row", async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal();

    await user.selectOptions(screen.getByLabelText("Workspace"), "tinkercg");
    await user.click(screen.getByRole("button", { name: "Save draft item" }));

    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ workspace_slug: "tinkercg" }));
  });
});

describe("the dependency and relation pickers", () => {
  it("offers the OTHER draft refs, never the item itself", () => {
    renderModal();

    const picker = screen.getByLabelText(/Waits for/i);

    expect(within(picker).queryByRole("option", { name: /^f-1/ })).toBeNull();
    expect(within(picker).getByRole("option", { name: /f-2/ })).toBeTruthy();
  });

  it("takes a free-text external id as well as a draft ref", async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal();

    await user.type(screen.getByLabelText(/Add a dependency by id/i), "lg-carry-product-999");
    await user.click(screen.getByRole("button", { name: /Add dependency/i }));
    await user.click(screen.getByRole("button", { name: "Save draft item" }));

    expect(onSave).toHaveBeenCalledWith(
      expect.objectContaining({ depends_on: ["lg-carry-product-999"] }),
    );
  });

  it("adds a relation the same way, kept separate from the dependencies", async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal();

    await user.selectOptions(screen.getByLabelText(/Relates to/i), "f-2");
    await user.click(screen.getByRole("button", { name: "Save draft item" }));

    expect(onSave).toHaveBeenCalledWith(
      expect.objectContaining({ related_to: ["f-2"], depends_on: [] }),
    );
  });

  it("removes an edge the operator takes back", async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal({ item: item({ depends_on: ["f-2", "lg-carry-product-1"] }) });

    await user.click(screen.getByRole("button", { name: "Remove dependency f-2" }));
    await user.click(screen.getByRole("button", { name: "Save draft item" }));

    expect(onSave).toHaveBeenCalledWith(
      expect.objectContaining({ depends_on: ["lg-carry-product-1"] }),
    );
  });

  it("does not add the same edge twice", async () => {
    const user = userEvent.setup();
    renderModal({ item: item({ depends_on: ["f-2"] }) });

    await user.selectOptions(screen.getByLabelText(/Waits for/i), "f-2");
    // Adding nothing leaves the form clean, so there is nothing to save; the
    // assertion is on the rendered list, not on a call that never happens —
    // `not.toHaveBeenCalledWith` passes when nothing is called at all.
    expect(screen.getAllByText("f-2")).toHaveLength(1);
  });

  it("shows the whole edge list, not the table's two-plus-more", () => {
    // The table truncates at two; the modal is where the full list lives.
    renderModal({ item: item({ depends_on: ["f-2", "lg-1", "lg-2", "lg-3", "lg-4"] }) });

    for (const edge of ["f-2", "lg-1", "lg-2", "lg-3", "lg-4"]) {
      expect(screen.getByText(edge)).toBeTruthy();
    }
    expect(screen.queryByText(/more/)).toBeNull();
  });

  it("leaves save disabled until something actually changes", () => {
    renderModal();

    expect(screen.getByRole("button", { name: "Save draft item" })).toBeDisabled();
  });
});

describe("focus", () => {
  it("moves focus to the title field on open", () => {
    renderModal();

    expect(document.activeElement).toBe(screen.getByPlaceholderText("Ticket title"));
  });

  it("closes on Escape", async () => {
    const user = userEvent.setup();
    const { onClose } = renderModal();

    await user.keyboard("{Escape}");

    expect(onClose).toHaveBeenCalled();
  });
});
