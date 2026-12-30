/** What stands in for rows: each state offers only what its type allows. */
import { act, fireEvent, render, screen } from "@testing-library/react";

import { ApiError } from "../../../api/http";
import { AllClear, LoadFailed, NoMatches, NothingYet } from "../GardenState";

const RAW = "sqlite3.OperationalError: database is locked";

describe("LoadFailed", () => {
  it("names what failed and why in words, with the raw message only on request", () => {
    render(<LoadFailed what="Work items" error={new ApiError(500, RAW)} onRetry={jest.fn()} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Work items didn’t load");
    expect(screen.getByText("The server hit an error.")).toBeInTheDocument();
    expect(screen.queryByText(RAW)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /See the error/ }));
    expect(screen.getByText(RAW)).toBeInTheDocument();
  });

  it("retries once per press and keeps focus while it does", async () => {
    let settle = () => {};
    const onRetry = jest.fn(() => new Promise<void>((resolve) => (settle = resolve)));
    render(<LoadFailed what="Work items" error={new TypeError("x")} onRetry={onRetry} />);

    const button = screen.getByRole("button", { name: "Try again" });
    button.focus();
    fireEvent.click(button);
    expect(button).toHaveTextContent("Trying…");
    expect(button).toHaveFocus();
    fireEvent.click(button);
    expect(onRetry).toHaveBeenCalledTimes(1);

    await act(async () => settle());
    expect(button).toHaveTextContent("Try again");
  });
});

it("offers a way to undo a filter, a way to make the first one, and nothing when all is clear", () => {
  const onClear = jest.fn();
  const { container } = render(
    <>
      <NoMatches title="No ticket matches “x”" onClear={onClear} />
      <NothingYet title="No workflows yet" action={<button type="button">New workflow</button>} />
      <AllClear title="Nothing needs you" />
    </>,
  );
  expect(screen.getAllByRole("button").map((button) => button.textContent)).toEqual(["Clear the filter", "New workflow"]);
  fireEvent.click(screen.getByRole("button", { name: "Clear the filter" }));
  expect(onClear).toHaveBeenCalled();
  // Four states, four drawings: none is told apart by its words alone.
  expect([...container.querySelectorAll("svg")].map((svg) => svg.dataset.plant)).toEqual(["hidden", "bare", "grown"]);
});

it("cannot be handed the wrong control", () => {
  // @ts-expect-error a filtered list may not offer to create something
  void (<NoMatches title="x" onClear={() => {}} action={null} />);
  // @ts-expect-error an unmade thing must say how it is made, or that it cannot be
  void (<NothingYet title="x" />);
});
