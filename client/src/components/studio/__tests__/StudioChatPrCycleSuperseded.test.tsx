/**
 * A PR-cycle card a later push of the same branch replaced collapses.
 *
 * Measured on the live database (2026-12-14): one Drive thread held 25 cards
 * for one branch, most offering Repair for a pre-push failure later pushes had
 * already moved past. The card cannot see the cards after it, so the thread
 * works it out; this goes through `StudioChatMessages`, so a test of the card
 * alone cannot pass with the thread wired to nothing.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { mergeQueueApi } from "../../../api/mergeQueueApi";
import { useChatTurnThinking } from "../../../hooks/useChatTurnThinking";
import type { ChatMessageView } from "../../chat/chatUtils";
import type { PrCyclePart } from "../../chat/primitives/types";
import { StudioChatMessages } from "../StudioChat";

jest.mock("../../../hooks/useChatTurnThinking", () => ({ useChatTurnThinking: jest.fn() }));
jest.mock("../../../api/mergeQueueApi", () => {
  const actual = jest.requireActual("../../../api/mergeQueueApi");
  return { ...actual, mergeQueueApi: { ...actual.mergeQueueApi, prCycle: jest.fn() } };
});

beforeEach(() => {
  jest.mocked(useChatTurnThinking).mockReturnValue({
    content: "",
    answer: "",
    activity: "",
    plans: [],
    isStreaming: false,
  });
  jest.mocked(mergeQueueApi.prCycle).mockReturnValue(new Promise(() => {}));
});

function push(branch: string, prePush: PrCyclePart["pre_push"]): PrCyclePart {
  return { primitive: "pr_cycle", workspace_slug: "loregarden", branch, pre_push: prePush };
}

function assistant(id: string, parts: PrCyclePart[]): ChatMessageView {
  return { id, role: "assistant", content: "", parts };
}

it("collapses every card for a branch but its newest", () => {
  const messages = [
    assistant("m1", [push("chat/drive", "failed")]),
    assistant("m2", [push("chat/drive", "failed")]),
    assistant("m3", [push("chat/other", "failed")]),
    assistant("m4", [push("chat/drive", "failed")]),
  ];
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <StudioChatMessages messages={messages} onPrimitiveSubmit={jest.fn()} />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  expect(screen.getAllByText("Superseded")).toHaveLength(2);
  expect(screen.getAllByRole("button", { name: "Show" })).toHaveLength(2);
  // The newest card for chat/drive, and the only one for chat/other, stay open.
  expect(screen.getAllByRole("button", { name: "Repair" })).toHaveLength(2);
});
