import { fireEvent, render, screen } from "@testing-library/react";

import type { HistoryLine } from "../../../utils/ticketHistory";
import { BetweenVisits, VisitHistory } from "../TimelineHistory";

function line(id: string, overrides: Partial<HistoryLine> = {}): HistoryLine {
  return { id, at: "2026-09-04T10:00:00Z", type: "GateEvaluated", text: `line ${id}`, tone: "normal", ...overrides };
}

describe("VisitHistory", () => {
  it("renders nothing for a visit nothing was decided about", () => {
    const { container } = render(<VisitHistory lines={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("puts a line's detail behind a disclosure a keyboard can open", () => {
    render(<VisitHistory lines={[line("r", { type: "OrchestratorDecision", detail: "491 landed on main." })]} />);
    const disclosure = screen.getByText("491 landed on main.").closest("details");
    expect(disclosure).not.toBeNull();
    expect(disclosure).not.toHaveAttribute("open");
    expect(disclosure?.querySelector("summary")).toHaveTextContent("line r");
  });

  it("folds a paragraph-long line into a disclosure instead of filling the visit", () => {
    const text = `waits for ${Array.from({ length: 30 }, (_, i) => `lg-x-${i}`).join(", ")} to land`;
    render(<VisitHistory lines={[line("h", { text })]} />);
    expect(screen.getByText(text).tagName).toBe("SUMMARY");
  });

  it("marks a failed line and a could-not-run line apart", () => {
    render(<VisitHistory lines={[line("f", { tone: "failed" }), line("u", { tone: "unavailable" })]} />);
    expect(screen.getByText("line f").closest("li")).toHaveClass("tl-history-row--failed");
    expect(screen.getByText("line u").closest("li")).toHaveClass("tl-history-row--unavailable");
  });
});

describe("BetweenVisits", () => {
  it("shows three lines and opens the rest on request", () => {
    render(
      <ol>
        <BetweenVisits lines={["a", "b", "c", "d", "e"].map((id) => line(id))} />
      </ol>,
    );
    expect(screen.getAllByText(/^line /)).toHaveLength(3);
    fireEvent.click(screen.getByRole("button", { name: "2 more" }));
    expect(screen.getAllByText(/^line /)).toHaveLength(5);
    expect(screen.queryByRole("button", { name: /more/ })).not.toBeInTheDocument();
  });
});
