/**
 * @jest-environment-options {"timezone": "America/Los_Angeles"}
 */
/**
 * lg-living-map-3462 — a wait given as a bare date lands on that calendar day
 * in the operator's zone, on the grid the chat calendar also renders.
 *
 * The file runs west of UTC (the docblock above; see slowTestEnvironment.cjs),
 * where a bare date read as UTC midnight would land on the day before.
 */

import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { WaitingCalendar } from "../WaitingCalendar";
import type { WaitingRow } from "../../../api/waitingApi";

function dated(id: string, wakeOn: string | null, wakeAt: string): WaitingRow {
  return {
    key: `wait-${id}`,
    source: "wait",
    ticket: { id: `t-${id}`, external_id: `lg-${id}`, title: `ticket ${id}` },
    text: `reason ${id}`,
    wait: {
      id,
      kind: "date",
      reason: `reason ${id}`,
      wake_at: wakeAt,
      wake_on: wakeOn,
      waits_for: null,
      pull_request: null,
      created_at: "2026-12-22T00:00:00+00:00",
      overdue: false,
    },
  };
}

function renderCalendar(rows: WaitingRow[]) {
  render(
    <MemoryRouter>
      <WaitingCalendar rows={rows} workspaceSlug="loregarden" onChanged={jest.fn()} />
    </MemoryRouter>,
  );
}

function cell(label: RegExp) {
  return screen.getByRole("gridcell", { name: label });
}

it("runs west of UTC", () => {
  // Guards the test below: in UTC it would pass with the bug it pins.
  expect(new Date(2099, 0, 18).getTimezoneOffset()).toBeGreaterThan(0);
});

it("puts a date-only wait on its own day, not the day before", () => {
  renderCalendar([dated("a", "2099-01-18", "2099-01-18T00:00:00+00:00")]);

  expect(within(cell(/^Sunday, January 18/)).getByText("lg-a")).toBeInTheDocument();
  expect(within(cell(/^Saturday, January 17/)).queryByText("lg-a")).toBeNull();
  expect(cell(/^Sunday, January 18/)).toHaveAccessibleName(/1 wait$/);
});

it("puts a wait with a time of day on the local day of that instant", () => {
  // 03:00 UTC on the 18th is the evening of the 17th in Los Angeles.
  renderCalendar([dated("b", null, "2099-01-18T03:00:00+00:00")]);

  expect(within(cell(/^Saturday, January 17/)).getByText("lg-b")).toBeInTheDocument();
});

it("moves by arrow keys and opens a day's list with Enter", () => {
  renderCalendar([dated("a", "2099-01-18", "2099-01-18T00:00:00+00:00")]);
  const start = cell(/^Sunday, January 18/);
  act(() => start.focus());

  fireEvent.keyDown(start, { key: "ArrowRight" });
  expect(cell(/^Monday, January 19/)).toHaveFocus();
  fireEvent.keyDown(document.activeElement!, { key: "ArrowLeft" });
  expect(start).toHaveFocus();

  fireEvent.keyDown(start, { key: "Enter" });

  expect(start).toHaveAttribute("aria-selected", "true");
  const list = screen.getByRole("heading", { name: "Sunday, January 18" }).parentElement!;
  expect(within(list).getByRole("button", { name: "Wake now" })).toBeInTheDocument();
});
