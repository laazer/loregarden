/**
 * The new-initiative form: its appetite field, its modal, and its milestone list.
 *
 * lg-milestone-that-2215 gave `.initiative-create-picked-list` a class, a name
 * and a tab stop, because it is a bounded `overflow: auto` <ul> whose rows are
 * plain <li> text with the form's controls elsewhere — so past about seven
 * ticked milestones the rest could only be reached with a mouse.
 *
 * lg-cycles-one-2852 AC11 adds the appetite, because an initiative carries one
 * from the moment it is established. That takes the form from two fields to
 * three, which ENDS its standing reason for being inline ("creating one is two
 * fields") and trips `ts_ux_states_check.cjs` check 9 on the changed lines. So
 * it moves into `ModalShell` — satisfied, not waived — and the tests below pin
 * both halves: the list's keyboard path still works, and the modal is real.
 */

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { CreateInitiativeForm } from "../CreateInitiativeForm";
import type { InitiativeMilestone } from "../../../api/initiativeApi";

function milestone(id: string, title: string): InitiativeMilestone {
  return {
    id,
    title,
    workspace_slug: "loregarden",
    member: false,
    home_milestone: "",
  } as unknown as InitiativeMilestone;
}

const PICKED = [
  milestone("m1", "Reachable scrolling regions"),
  milestone("m2", "Merge queue durability"),
  milestone("m3", "Memory graph exports"),
];

const REGION = "Milestones this initiative will attach";

function renderForm(
  milestones: InitiativeMilestone[],
  props: { isSaving?: boolean; onCreate?: jest.Mock } = {},
) {
  const onCancel = jest.fn();
  const onCreate = props.onCreate ?? jest.fn().mockResolvedValue(undefined);
  render(
    <CreateInitiativeForm
      open
      milestones={milestones}
      isSaving={props.isSaving ?? false}
      onCreate={onCreate}
      onCancel={onCancel}
    />,
  );
  return { onCancel, onCreate };
}

async function fillRequired(appetite = "6") {
  await userEvent.type(screen.getByLabelText("Title"), "Initiative planning");
  await userEvent.clear(screen.getByLabelText("Appetite (cycles)"));
  await userEvent.type(screen.getByLabelText("Appetite (cycles)"), appetite);
}

describe("the attached-milestone list's keyboard path", () => {
  it("is a list, named, and a tab stop stepping on to Cancel — AC3", async () => {
    renderForm(PICKED);

    // `getByRole("list")`, not "group": a <ul> keeps its native `list` role,
    // so it still announces "list, 3 items".
    const list = screen.getByRole("list", { name: REGION });
    expect(list).toHaveAttribute("tabindex", "0");
    expect(list).toHaveClass("scroll-focus-ring");

    // The form's actions FOLLOW the list, so Tab forward is the step this
    // surface offers, and `Cancel` is the first of them.
    list.focus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
  });

  it("renders no labelled list when nothing is ticked — AC8", () => {
    renderForm([]);

    // Zero rows puts one line in its place, saying how to get one, rather
    // than a named box over nothing.
    expect(screen.queryByRole("list", { name: REGION })).toBeNull();
    expect(screen.getByText(/Tick milestones below to attach them/)).toBeInTheDocument();
  });

  it("lets Escape from inside the list still cancel the form — AC9", () => {
    const { onCancel } = renderForm(PICKED);

    const list = screen.getByRole("list", { name: REGION });
    list.focus();
    fireEvent.keyDown(list, { key: "Escape" });
    // The form handles Escape on itself; a region that consumed the key would
    // leave the operator unable to back out from inside the list.
    expect(onCancel).toHaveBeenCalled();
  });
});

describe("the appetite field, and the modal three fields require — AC11", () => {
  it("renders in a modal with three fields", () => {
    renderForm(PICKED);

    // Three fields is a form, and a form opens in a ModalShell: the page keeps
    // answering its question with records while the editing has one focus trap,
    // one Escape and one footer.
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(screen.getByText("New initiative")).toBeInTheDocument();
    expect(screen.getByLabelText("Title")).toBeInTheDocument();
    expect(screen.getByLabelText("Description")).toBeInTheDocument();
    expect(screen.getByLabelText("Appetite (cycles)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create initiative" })).toBeInTheDocument();
  });

  it("requires an appetite", async () => {
    const { onCreate } = renderForm([]);

    await userEvent.type(screen.getByLabelText("Title"), "No appetite");
    await userEvent.click(screen.getByRole("button", { name: "Create initiative" }));

    // An initiative carries its appetite from the moment it is established, and
    // the blueprint cannot be accepted without one — so the form will not create
    // an initiative that is born unable to be baselined.
    expect(onCreate).not.toHaveBeenCalled();
  });

  it("refuses an appetite below 1 inline", async () => {
    const { onCreate } = renderForm([]);

    await fillRequired("0");
    await userEvent.click(screen.getByRole("button", { name: "Create initiative" }));

    expect(onCreate).not.toHaveBeenCalled();
    expect(screen.getByText(/at least 1/i)).toBeInTheDocument();
  });

  it("sends the appetite with the title and description", async () => {
    const { onCreate } = renderForm([]);

    await fillRequired("6");
    await userEvent.click(screen.getByRole("button", { name: "Create initiative" }));

    await waitFor(() =>
      expect(onCreate).toHaveBeenCalledWith(
        expect.objectContaining({ title: "Initiative planning", appetiteCycles: 6 }),
      ),
    );
  });

  it("keeps the milestone list and states the count it will attach", () => {
    renderForm(PICKED);

    // Measured: 84 milestones are unattached on the live database, so the picker
    // stays the scrollable labelled list it is today with the page's tick state
    // — never an 84-option <select>.
    expect(screen.getByRole("list", { name: REGION })).toBeInTheDocument();
    expect(screen.getByText(/Attaches 3 milestones/)).toBeInTheDocument();
    expect(screen.queryByRole("combobox")).toBeNull();
  });

  it("disables its submit in flight so a second click creates one initiative", () => {
    renderForm(PICKED, { isSaving: true });

    expect(screen.getByRole("button", { name: "Creating…" })).toBeDisabled();
  });

  it("reports a failed appetite write naming what was created", async () => {
    const onCreate = jest.fn().mockResolvedValue({
      created: "Initiative planning",
      appetiteFailed: "the appetite could not be saved",
    });
    renderForm([], { onCreate });

    await fillRequired("6");
    await userEvent.click(screen.getByRole("button", { name: "Create initiative" }));

    // The initiative exists and its appetite does not. Surfaced the way a failed
    // milestone attach already is — naming what was created and what did not
    // stick — never swallowed, or the operator believes they set one.
    expect(await screen.findByText(/Initiative planning/)).toBeInTheDocument();
    expect(await screen.findByText(/appetite could not be saved/)).toBeInTheDocument();
  });

  it("returns focus to the New initiative topbar button on close", async () => {
    const opener = document.createElement("button");
    opener.textContent = "New initiative";
    document.body.append(opener);
    opener.focus();

    const { rerender } = render(
      <CreateInitiativeForm
        open
        milestones={[]}
        isSaving={false}
        onCreate={jest.fn().mockResolvedValue(undefined)}
        onCancel={jest.fn()}
      />,
    );
    await waitFor(() => expect(screen.getByLabelText("Title")).toHaveFocus());

    rerender(
      <CreateInitiativeForm
        open={false}
        milestones={[]}
        isSaving={false}
        onCreate={jest.fn().mockResolvedValue(undefined)}
        onCancel={jest.fn()}
      />,
    );

    await waitFor(() => expect(opener).toHaveFocus());
    opener.remove();
  });
});
