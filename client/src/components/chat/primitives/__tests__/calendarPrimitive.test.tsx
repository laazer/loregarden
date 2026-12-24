import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";

import { CalendarPrimitive } from "../CalendarPrimitive";

/** The chat calendar's day agenda and week schedule, and the kinds it draws. */

function wrap(ui: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe("Calendar day agenda", () => {
  it("renders a readable agenda for the day view", () => {
    wrap(
      <CalendarPrimitive
        part={{
          primitive: "calendar",
          view: "day",
          focus_date: "2026-07-29T12:00:00-04:00",
          title: "Today",
          events: [
            {
              id: "1",
              title: "MCP Gateway completion",
              starts_at: "2026-07-29T09:00:00-04:00",
              ends_at: "2026-07-29T09:45:00-04:00",
              kind: "run",
              ticket_id: "f1c1a0cc-9641-4e88-9b3b-7e3b474958db",
              description: "in progress · implement",
            },
            {
              id: "2",
              title: "Planner review",
              starts_at: "2026-07-29T14:30:00-04:00",
              kind: "plan",
            },
          ],
        }}
      />,
    );
    expect(screen.getByText("Wednesday")).toBeInTheDocument();
    expect(screen.getByText("July 29, 2026")).toBeInTheDocument();
    expect(screen.getByText("2 events")).toBeInTheDocument();
    expect(screen.getByText("MCP Gateway completion")).toBeInTheDocument();
    expect(screen.getByText("in progress · implement")).toBeInTheDocument();
    expect(screen.getByText("run")).toBeInTheDocument();
    expect(screen.getByText("45m")).toBeInTheDocument();
  });

  it("shows a wake date as its own kind, on its bare date, with the wait's reason", () => {
    wrap(
      <CalendarPrimitive
        part={{
          primitive: "calendar",
          view: "day",
          focus_date: "2027-01-18",
          events: [
            {
              id: "wake-w1",
              title: "Wakes · lg-adopt-from-3458",
              starts_at: "2027-01-18",
              kind: "wake",
              ticket_id: "t1",
              description: "The 30-day window closes",
            },
          ],
        }}
      />,
    );
    const item = screen.getByText("Wakes · lg-adopt-from-3458").closest("li, article, div[class*='agenda-item']");
    expect(item).toHaveClass("lg-primitive-calendar-agenda-item--wake");
    expect(screen.getByText("The 30-day window closes")).toBeInTheDocument();
    expect(screen.getByText("wake")).toBeInTheDocument();
  });

  it("reads a bare focus_date as a local calendar day, not UTC midnight", () => {
    wrap(
      <CalendarPrimitive
        part={{
          primitive: "calendar",
          view: "day",
          focus_date: "2026-07-29",
          events: [],
        }}
      />,
    );
    expect(screen.getByText("July 29, 2026")).toBeInTheDocument();
  });
});

describe("Calendar week schedule", () => {
  it("groups timed events into readable day lanes", () => {
    wrap(
      <CalendarPrimitive
        part={{
          primitive: "calendar",
          view: "week",
          focus_date: "2026-07-29",
          title: "This week",
          events: [
            {
              id: "mon",
              title: "Implementation run",
              starts_at: "2026-07-27T09:00:00-04:00",
              kind: "run",
              description: "frontend · implement",
            },
            {
              id: "wed",
              title: "Quality gate",
              starts_at: "2026-07-29T14:30:00-04:00",
              kind: "scheduled",
            },
          ],
        }}
      />,
    );

    expect(screen.getByLabelText("Week schedule")).toBeInTheDocument();
    expect(screen.getByText("Implementation run")).toBeInTheDocument();
    expect(screen.getByText("Quality gate")).toBeInTheDocument();
    expect(screen.getByText("frontend · implement")).toBeInTheDocument();
    expect(screen.getAllByText("Open")).toHaveLength(5);
  });
});
