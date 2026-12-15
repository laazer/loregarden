/**
 * On 2026-12-15 the Drive thread held 49 "This thread has continued 3 times in
 * a row…" notices in a row: a wall to scroll past before anything said to the
 * operator. A run of plain notices now reads as one row: the newest in full,
 * the earlier ones behind one toggle.
 */

import { fireEvent, render, screen, within } from "@testing-library/react";

import { useChatTurnThinking, type ChatTurnThinking } from "../../../hooks/useChatTurnThinking";
import type { ChatMessageView } from "../../chat/chatUtils";
import { groupNoticeRuns } from "../../chat/noticeRuns";
import { StudioChatMessages } from "../StudioChat";

jest.mock("../../../hooks/useChatTurnThinking", () => ({ useChatTurnThinking: jest.fn() }));

const IDLE_TURN: ChatTurnThinking = { content: "", answer: "", activity: "", plans: [], isStreaming: false };

beforeEach(() => {
  jest.mocked(useChatTurnThinking).mockReturnValue(IDLE_TURN);
});

function notice(id: string, command: string): ChatMessageView {
  return {
    id,
    role: "system",
    content: `This thread has continued 3 times in a row from background work. ${command} finished but another turn was not started — ask again, or watch /tmp/${id}.log.`,
  };
}

const QUESTION: ChatMessageView = {
  id: "q1",
  role: "system",
  content: "",
  parts: [{ primitive: "qa", title: "Raise max_parallel?", items: [{ id: "n", question: "To what?" }] }],
} as ChatMessageView;

const RUN = [notice("n1", "git push one"), notice("n2", "git push two"), notice("n3", "merge-queue wait three")];

function renderThread(messages: ChatMessageView[]) {
  return render(<StudioChatMessages messages={messages} onPrimitiveSubmit={jest.fn()} />);
}

it("draws a run of notices as one row: the newest in full, the earlier ones behind a toggle", () => {
  const { container } = renderThread([{ id: "u1", role: "user", content: "go" }, ...RUN]);

  expect(screen.getByText(/merge-queue wait three finished/)).toBeInTheDocument();
  expect(screen.queryByText(/git push one finished/)).not.toBeInTheDocument();
  expect(screen.queryByText(/git push two finished/)).not.toBeInTheDocument();
  const toggle = screen.getByRole("button", { name: "2 earlier notices from Loregarden" });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(container.querySelectorAll(".lg-notice-run")).toHaveLength(1);
});

it("opens and closes the earlier notices from the keyboard, each drawn as a lone notice is", () => {
  renderThread(RUN);
  const toggle = screen.getByRole("button", { name: "2 earlier notices from Loregarden" });

  toggle.focus();
  fireEvent.click(toggle);

  expect(toggle).toHaveAttribute("aria-expanded", "true");
  expect(toggle).toHaveAccessibleName("Hide 2 earlier notices");
  const earlier = document.getElementById(toggle.getAttribute("aria-controls")!)!;
  expect(within(earlier).getByText(/git push one finished/)).toBeInTheDocument();
  expect(within(earlier).getByText(/git push two finished/)).toBeInTheDocument();
  expect(earlier.querySelector('[data-message-id="n1"]')).not.toBeNull();
  expect(document.activeElement).toBe(toggle);

  fireEvent.click(toggle);
  expect(screen.queryByText(/git push one finished/)).not.toBeInTheDocument();
});

it("leaves a lone notice as it was", () => {
  renderThread([notice("n1", "git push one"), { id: "a1", role: "assistant", content: "Pushed." }]);

  expect(screen.getByText(/git push one finished/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /earlier notice/ })).not.toBeInTheDocument();
});

it("never folds a question card away: a system message with a card breaks the run", () => {
  expect(groupNoticeRuns([...RUN.slice(0, 2), QUESTION, RUN[2]]).map((item) => item.kind)).toEqual([
    "notices",
    "message",
    "message",
  ]);
});

it("keeps a wake and the agent's own turns out of a run", () => {
  const wake = { ...notice("w1", "x"), wake: { id: "wk" } } as unknown as ChatMessageView;
  const reply: ChatMessageView = { id: "a1", role: "assistant", content: "done" };

  expect(groupNoticeRuns([RUN[0], wake, RUN[1], reply, RUN[2]]).map((item) => item.kind)).toEqual([
    "message",
    "message",
    "message",
    "message",
    "message",
  ]);
});
