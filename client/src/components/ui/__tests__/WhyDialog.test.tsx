/** The one way a page shows what a program wrote about a failure: on request. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { WhyDialog } from "../WhyDialog";

function open() {
  render(
    <WhyDialog label="Why lg-1 stopped" title="Blocked" subtitle="Rename the editor">
      <p>{"Traceback\n".repeat(200)}</p>
    </WhyDialog>,
  );
  const why = screen.getByRole("button", { name: "Why lg-1 stopped" });
  why.focus();
  fireEvent.click(why);
  return why;
}

describe("WhyDialog", () => {
  it("shows nothing but the button until asked — AC8", () => {
    render(
      <WhyDialog label="Why lg-1 stopped" title="Blocked">
        <p>stderr</p>
      </WhyDialog>,
    );
    expect(screen.getByText("Why")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Full reason" })).toBeNull();
  });

  it("names the dialog by what happened, and its body is a tab stop so a long one scrolls — AC3", async () => {
    open();
    expect(screen.getByRole("dialog", { name: "Blocked" })).toBeInTheDocument();
    const body = screen.getByRole("group", { name: "Full reason" });
    expect(body).toHaveAttribute("tabindex", "0");
    body.focus();
    await userEvent.tab({ shift: true });
    expect(screen.getByRole("button", { name: /close/i })).toHaveFocus();
  });

  it("closes on Escape from inside the body and gives focus back — AC9", async () => {
    const why = open();
    screen.getByRole("group", { name: "Full reason" }).focus();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(why).toHaveFocus();
  });
});
