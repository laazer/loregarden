/**
 * A Baxter thread arrives a page at a time. The top of the thread says how much
 * older history is still on the server and loads the next page on request; a
 * thread with nothing older says nothing.
 */

import { fireEvent, render, screen } from "@testing-library/react";

import { useChatTurnThinking, type ChatTurnThinking } from "../../../hooks/useChatTurnThinking";
import type { ChatMessageView } from "../../chat/chatUtils";
import { StudioChatMessages } from "../StudioChat";

jest.mock("../../../hooks/useChatTurnThinking", () => ({ useChatTurnThinking: jest.fn() }));

const IDLE_TURN: ChatTurnThinking = { content: "", answer: "", activity: "", plans: [], isStreaming: false };

beforeEach(() => {
  jest.mocked(useChatTurnThinking).mockReturnValue(IDLE_TURN);
});

const MESSAGES: ChatMessageView[] = [
  { id: "m51", role: "user", content: "the newest page starts here" },
  { id: "m52", role: "assistant", content: "and ends here" },
];

describe("StudioChatMessages earlier history", () => {
  it("offers the older messages above the oldest loaded turn and loads them on click", () => {
    const load = jest.fn();
    render(<StudioChatMessages messages={MESSAGES} earlierHistory={{ count: 50, loading: false, load }} />);

    const button = screen.getByRole("button", { name: "Load earlier messages (50 more)" });
    const firstTurn = screen.getByText("the newest page starts here");
    expect(button.compareDocumentPosition(firstTurn) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    fireEvent.click(button);
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("says a page is on its way and takes no second click meanwhile", () => {
    const load = jest.fn();
    render(<StudioChatMessages messages={MESSAGES} earlierHistory={{ count: 50, loading: true, load }} />);

    const button = screen.getByRole("button", { name: "Loading earlier messages…" });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("aria-busy", "true");
  });

  it("offers nothing once the thread's first message is loaded", () => {
    render(<StudioChatMessages messages={MESSAGES} />);
    expect(screen.queryByRole("button", { name: /earlier messages/ })).toBeNull();
  });

  it("shows no jump control while the operator is at the newest turn", () => {
    render(<StudioChatMessages messages={MESSAGES} />);
    expect(screen.queryByRole("button", { name: /Jump to latest/ })).toBeNull();
  });
});
