import { fireEvent, render, screen } from "@testing-library/react";

import { InfoLabel } from "../InfoLabel";

const button = () => screen.getByRole("button", { name: "About this page" });

beforeEach(() => {
  render(<InfoLabel label="About this page">What it is for</InfoLabel>);
});

it("shows its text only while pointed at", () => {
  expect(screen.queryByText("What it is for")).not.toBeInTheDocument();
  fireEvent.mouseEnter(button().parentElement!);
  expect(button()).toHaveAccessibleDescription("What it is for");
  fireEvent.mouseLeave(button().parentElement!);
  expect(screen.queryByText("What it is for")).not.toBeInTheDocument();
});

it("stays open after a click until Escape or a click elsewhere", () => {
  fireEvent.click(button());
  fireEvent.mouseLeave(button().parentElement!);
  expect(button()).toHaveAttribute("aria-expanded", "true");
  fireEvent.keyDown(document, { key: "Escape" });
  expect(button()).toHaveAttribute("aria-expanded", "false");

  fireEvent.click(button());
  fireEvent.mouseDown(document.body);
  expect(screen.queryByText("What it is for")).not.toBeInTheDocument();
});

it("shows on keyboard focus, and a second click closes it", () => {
  fireEvent.focus(button());
  expect(button()).toHaveAccessibleDescription("What it is for");
  fireEvent.blur(button());
  expect(button()).toHaveAttribute("aria-expanded", "false");

  fireEvent.focus(button());
  fireEvent.click(button());
  fireEvent.click(button());
  expect(button()).toHaveAttribute("aria-expanded", "false");
});
