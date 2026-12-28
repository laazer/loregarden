import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";

import { api } from "../../api/client";
import { sendCardAnswer } from "../../lib/chatSession";
import { useTicketChatSession } from "../useTicketChatSession";

jest.mock("../../api/client", () => ({
  api: { sendTriageMessage: jest.fn(), stopTriageTurn: jest.fn() },
}));
jest.mock("../useTriageSession", () => ({
  useTriageSession: () => ({
    triage: { data: { messages: [], run_status: "running", active_run_id: "run-1" } },
    isBusy: true,
  }),
}));
jest.mock("../useTicketAsides", () => ({ useTicketAsides: () => ({ asideMessages: [] }) }));

const sendMock = api.sendTriageMessage as jest.MockedFunction<typeof api.sendTriageMessage>;

function Wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  jest.clearAllMocks();
  sendMock.mockResolvedValue({
    user_message: { id: "q", role: "user", content: "1", created_at: "", queued: true },
    run_id: null,
    status: "kept",
  });
});

test("a card answered while ticket triage is busy is sent to be kept, not refused", async () => {
  const { result } = renderHook(() => useTicketChatSession("ticket-1"), { wrapper: Wrapper });

  await act(async () => {
    await sendCardAnswer(result.current, "1", "card-1", { agentName: "Baxter" });
  });

  expect(sendMock).toHaveBeenCalledWith("ticket-1", "1", {
    auto_approve: false,
    answers_question: "card-1",
    queue_if_busy: true,
  });
});
