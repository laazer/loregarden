import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { useChatTurnThinking } from "../../../../hooks/useChatTurnThinking";
import { StudioChatMessages } from "../../../studio/StudioChat";
import type { ChatMessageView } from "../../chatUtils";
import type { PrCyclePart, QAPart } from "../types";

jest.mock("../../../../hooks/useChatTurnThinking", () => ({ useChatTurnThinking: jest.fn() }));

const FAILED_PUSH: PrCyclePart = {
  primitive: "pr_cycle",
  workspace_slug: "loregarden",
  branch: "chat/lets-reorganize-the-home-page",
  pre_push: "failed",
  pre_push_detail: "PR UX section",
};

const QUESTION: QAPart = {
  primitive: "qa",
  title: "Which first?",
  items: [{ id: "next", question: "Which first?", options: [{ label: "Restart" }, { label: "Wait" }] }],
};

function renderThread(messages: ChatMessageView[], onPrimitiveSubmit: jest.Mock) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <StudioChatMessages messages={messages} onPrimitiveSubmit={onPrimitiveSubmit} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.mocked(useChatTurnThinking).mockReturnValue({ content: "", answer: "", activity: "", plans: [], isStreaming: false });
});

it("a PR cycle's Repair is an ordinary message, not an answer to the message the card came in", async () => {
  const onPrimitiveSubmit = jest.fn().mockResolvedValue(undefined);
  renderThread(
    [
      { id: "u1", role: "user", content: "push and open a pr" },
      { id: "sys-1", role: "system", content: "Published", parts: [FAILED_PUSH] },
    ],
    onPrimitiveSubmit,
  );

  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Repair" }));
  });

  expect(onPrimitiveSubmit).toHaveBeenCalledTimes(1);
  expect(onPrimitiveSubmit.mock.calls[0][0]).toContain("PR UX section");
  expect(onPrimitiveSubmit.mock.calls[0][1]?.answersQuestion).toBeUndefined();
});

it("in a message holding both, only the question card's reply names the message", async () => {
  const onPrimitiveSubmit = jest.fn().mockResolvedValue(undefined);
  renderThread(
    [
      { id: "u1", role: "user", content: "push and open a pr" },
      { id: "a1", role: "assistant", content: "", parts: [FAILED_PUSH, QUESTION] },
    ],
    onPrimitiveSubmit,
  );

  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Repair" }));
  });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: /^Wait/ }));
  });

  const [repair, answer] = onPrimitiveSubmit.mock.calls;
  expect(repair[1]?.answersQuestion).toBeUndefined();
  expect(answer[1]).toEqual({ answersQuestion: "a1" });
});
