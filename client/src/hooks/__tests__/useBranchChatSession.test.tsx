import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";

import { useBranchChatSession } from "../useBranchChatSession";
import { fetchBranchChat, sendBranchChatMessage, stopBranchChatTurn } from "../../lib/branchTriageApi";
import { sendCardAnswer } from "../../lib/chatSession";

jest.mock("../../lib/branchTriageApi", () => ({
  fetchBranchChat: jest.fn(),
  sendBranchChatMessage: jest.fn(),
  stopBranchChatTurn: jest.fn(),
}));

const fetchMock = fetchBranchChat as jest.MockedFunction<typeof fetchBranchChat>;
const stopMock = stopBranchChatTurn as jest.MockedFunction<typeof stopBranchChatTurn>;
const sendMock = sendBranchChatMessage as jest.MockedFunction<typeof sendBranchChatMessage>;

function snapshot(run_status: "idle" | "running") {
  return {
    workspace_id: "ws",
    branch: "feature/hung",
    linked_ticket_id: null,
    linked_ticket_external_id: null,
    messages: [],
    runtime: {
      cli_adapter: "default",
      claude_model: "",
      cursor_model: "",
      codex_model: "",
      lmstudio_base_url: "",
      lmstudio_model: "",
    },
    run_status,
    active_turn_id: run_status === "running" ? "turn-1" : null,
  };
}

function Wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  jest.clearAllMocks();
});

test("a busy branch chat offers a stop, and stopping clears the busy flag", async () => {
  fetchMock.mockResolvedValue(snapshot("running"));
  stopMock.mockResolvedValue(snapshot("idle"));

  const { result } = renderHook(() => useBranchChatSession("loregarden", "feature/hung"), {
    wrapper: Wrapper,
  });

  await waitFor(() => expect(result.current.isBusy).toBe(true));
  // The dock renders its stop control only for a session that supplies one, so
  // the busy state is only escapable if this is defined.
  expect(result.current.stop).toBeDefined();

  // The snapshot the poll would return next is the settled one.
  fetchMock.mockResolvedValue(snapshot("idle"));
  await act(async () => {
    await result.current.stop!();
  });

  expect(stopMock).toHaveBeenCalledWith("loregarden", "feature/hung");
  await waitFor(() => expect(result.current.isBusy).toBe(false));
});

test("a card answered while the branch chat is busy is sent to be kept, not refused", async () => {
  fetchMock.mockResolvedValue(snapshot("running"));
  sendMock.mockResolvedValue({ user_message: { id: "q", role: "user", content: "1", created_at: "" }, active_turn_id: null, status: "kept" });

  const { result } = renderHook(() => useBranchChatSession("loregarden", "feature/hung"), {
    wrapper: Wrapper,
  });
  await waitFor(() => expect(result.current.isBusy).toBe(true));

  await act(async () => {
    await sendCardAnswer(result.current, "1", undefined, { agentName: "Baxter" });
  });

  expect(sendMock).toHaveBeenCalledWith("loregarden", "feature/hung", "1", true);
});

test("the branch composer's own send does not ask to be kept", async () => {
  fetchMock.mockResolvedValue(snapshot("idle"));
  sendMock.mockResolvedValue({ user_message: { id: "u", role: "user", content: "hi", created_at: "" }, active_turn_id: "t", status: "queued" });

  const { result } = renderHook(() => useBranchChatSession("loregarden", "feature/hung"), {
    wrapper: Wrapper,
  });
  await waitFor(() => expect(result.current.isLoading).toBe(false));

  await act(async () => {
    await result.current.send("hi");
  });

  expect(sendMock).toHaveBeenCalledWith("loregarden", "feature/hung", "hi", false);
});
