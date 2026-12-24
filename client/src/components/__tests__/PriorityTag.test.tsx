import { render, screen } from "@testing-library/react";

import { PriorityTag } from "../PriorityTag";

describe("PriorityTag", () => {
  it.each([
    [1, "p1", "Priority P1 — High"],
    [2, "p2", "Priority P2 — Medium"],
    [3, "p3", "Priority P3 — Low"],
  ])("draws priority %i as its number in a leaf, and names it to a screen reader", (priority, tone, label) => {
    render(<PriorityTag priority={priority} />);
    const tag = screen.getByLabelText(label);
    expect(tag).toHaveTextContent(new RegExp(`^${priority}$`));
    expect(tag).toHaveClass("prio", `prio--${tone}`);
  });

  it("reads an unknown or missing priority as P3, the default", () => {
    render(<PriorityTag priority={undefined} />);
    expect(screen.getByLabelText("Priority P3 — Low")).toHaveTextContent(/^3$/);
  });
});
