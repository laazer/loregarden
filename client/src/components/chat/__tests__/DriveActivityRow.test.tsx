/**
 * A turn Drive woke the thread for reads as one line, not a full reply: what
 * woke it, how many moves it made, and how the done ledger changed.
 */

import { fireEvent, render, screen, within } from "@testing-library/react";

import type { DriveWake } from "../../../api/driveTypes";
import { useChatTurnThinking, type ChatTurnThinking } from "../../../hooks/useChatTurnThinking";
import { ledgerDelta } from "../../../lib/driveWake";
import { StudioChatMessages } from "../../studio/StudioChat";
import { DriveActivityRow } from "../DriveActivityRow";

jest.mock("../../../hooks/useChatTurnThinking", () => ({ useChatTurnThinking: jest.fn() }));

const IDLE_TURN: ChatTurnThinking = { content: "", answer: "", activity: "", plans: [], isStreaming: false };

const COUNTS = { settled: 162, total: 395, off_main: 38, stuck: 2, ready: 123, finished: false };

function wake(overrides: Partial<DriveWake> = {}): DriveWake {
  return {
    id: "w1",
    trigger: "autopilot_paused",
    conditions: [
      { key: "autopilot_paused:e1", trigger: "autopilot_paused", label: "The autopilot's breaker paused it: 3 blocked" },
      { key: "member_blocked:t1", trigger: "member_blocked", label: "lg-thing-12 is blocked (Thing)" },
    ],
    outcome: "progress",
    moves: ["requeue_ticket lg-thing-12", "set_initiative_autopilot"],
    ledger_before: COUNTS,
    ledger_after: { ...COUNTS, settled: 164, stuck: 1 },
    note: "",
    created_at: new Date().toISOString(),
    settled_at: new Date().toISOString(),
    ...overrides,
  };
}

function summaryOf(container: HTMLElement): HTMLElement {
  return container.querySelector("summary") as HTMLElement;
}

beforeEach(() => {
  jest.mocked(useChatTurnThinking).mockReturnValue(IDLE_TURN);
  Element.prototype.scrollIntoView = jest.fn();
});

describe("DriveActivityRow", () => {
  it("collapses to the trigger, the moves and the ledger delta", () => {
    const { container } = render(
      <DriveActivityRow wake={wake()} content="164 of 395 settled on main." messageId="a1" />,
    );
    const summary = summaryOf(container);
    expect(summary).toHaveTextContent("Baxter woke");
    expect(summary).toHaveTextContent("Autopilot breaker tripped");
    expect(summary).toHaveTextContent("2 moves");
    expect(summary).toHaveTextContent("162 → 164 of 395 on main");
    expect(summary).toHaveTextContent("Moved the ledger");
    expect(container.querySelector("details")).not.toHaveAttribute("open");
  });

  it("opens on the conditions, the moves and the reply", () => {
    const { container } = render(
      <DriveActivityRow wake={wake()} content="164 of 395 settled on main." messageId="a1" />,
    );
    fireEvent.click(summaryOf(container));

    const body = container.querySelector(".lg-drive-row-body") as HTMLElement;
    expect(within(body).getByText("lg-thing-12 is blocked (Thing)")).toBeInTheDocument();
    expect(within(body).getByText("requeue_ticket lg-thing-12")).toBeInTheDocument();
    expect(within(body).getByText("164 of 395 settled on main.")).toBeInTheDocument();
    expect(within(body).getByText("Also: blocked or needs you 2 → 1.")).toBeInTheDocument();
  });

  it("says when the turn moved nothing rather than listing nothing", () => {
    const { container } = render(
      <DriveActivityRow
        wake={wake({ moves: [], outcome: "no_progress", ledger_after: COUNTS })}
        content="Nothing I may move."
        messageId="a1"
      />,
    );
    expect(summaryOf(container)).toHaveTextContent("no moves");
    expect(summaryOf(container)).toHaveTextContent("162 of 395 on main, unchanged");
    expect(screen.getByText(/No write calls recorded/)).toBeInTheDocument();
  });

  it("opens a failed turn on the reply that says why", () => {
    const { container } = render(
      <DriveActivityRow
        wake={wake({ outcome: "failed", moves: [], ledger_after: null })}
        content="Baxter unavailable: no workspace answers"
        messageId="a1"
      />,
    );
    expect(container.querySelector("details")).toHaveAttribute("open");
    expect(summaryOf(container)).toHaveTextContent("Failed");
    expect(screen.getByText("Baxter unavailable: no workspace answers")).toBeInTheDocument();
  });

  it("reads Working while its wake has not settled", () => {
    const { container } = render(
      <DriveActivityRow
        wake={wake({ outcome: "running", ledger_after: null, settled_at: null })}
        content=""
        messageId="a1"
      />,
    );
    expect(summaryOf(container)).toHaveTextContent("Working");
    expect(summaryOf(container)).toHaveTextContent("162 of 395 on main");
    expect(screen.getByText("The turn left no reply.")).toBeInTheDocument();
  });

  it("is reached and opened from the keyboard", () => {
    const { container } = render(
      <DriveActivityRow wake={wake()} content="Done." messageId="a1" />,
    );
    const summary = summaryOf(container);
    summary.focus();
    expect(summary).toHaveFocus();
    // A native disclosure: the summary is the control, so Enter and Space need no handler.
    expect(summary.tagName).toBe("SUMMARY");
    expect(summary.parentElement?.tagName).toBe("DETAILS");
  });
});

describe("a wake that names many conditions", () => {
  it("groups them by trigger, names four and counts the rest", () => {
    const landings = Array.from({ length: 37 }, (_, i) => ({
      key: `landing_stalled:${i}`,
      trigger: "landing_stalled" as const,
      label: `lg-m-${i} is done, no landing recorded`,
    }));
    const { container } = render(
      <DriveActivityRow wake={wake({ conditions: [...landings, wake().conditions[1]] })} content="ok" messageId="a1" />,
    );
    fireEvent.click(summaryOf(container));

    expect(screen.getByText("lg-thing-12 is blocked (Thing)")).toBeInTheDocument();
    expect(screen.getByText(/A landing sat off main \(37\)/)).toBeInTheDocument();
    expect(screen.getByText("lg-m-3 is done, no landing recorded")).toBeInTheDocument();
    expect(screen.queryByText("lg-m-4 is done, no landing recorded")).not.toBeInTheDocument();
    expect(screen.getByText("and 33 more")).toBeInTheDocument();
  });
});

describe("a thread with Drive wakes in it", () => {
  it("draws a woken reply as a row and the operator's turns as messages", () => {
    const { container } = render(
      <StudioChatMessages
        messages={[
          { id: "u1", role: "user", content: "drive this to done" },
          { id: "a1", role: "assistant", content: "Requeued two." },
          { id: "a2", role: "assistant", content: "Breaker reply in full.", wake: wake() },
        ]}
        onPrimitiveSubmit={jest.fn()}
      />,
    );
    const row = container.querySelector('[data-message-id="a2"]') as HTMLElement;
    expect(row).toHaveClass("lg-drive-row");
    expect(row.querySelector("details")).not.toHaveAttribute("open");
    expect(container.querySelectorAll(".lg-drive-row")).toHaveLength(1);
    expect(screen.getByText("Requeued two.")).toBeInTheDocument();
  });
});

describe("ledgerDelta", () => {
  it("names a missing record rather than a zero", () => {
    expect(ledgerDelta(null, null)).toBe("ledger not recorded");
  });
});
