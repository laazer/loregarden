import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";

import { ImportTicketsFlow } from "../ImportTicketsFlow";

const mockApi = {
  previewTicketImportPaths: jest.fn(),
  createBaxterChatSession: jest.fn(),
  uploadBaxterChatAttachment: jest.fn(),
  sendBaxterChatMessage: jest.fn(),
  createTicketStudioSession: jest.fn(),
};
jest.mock("../../../api/client", () => {
  const actual = jest.requireActual("../../../api/client");
  return { ...actual, get api() { return mockApi; } };
});

const mockNavigateToChatSession = jest.fn();
jest.mock("../../../lib/useAppNavigation", () => ({
  ...jest.requireActual("../../../lib/useAppNavigation"),
  navigateToChatSession: (...args: unknown[]) => mockNavigateToChatSession(...args),
}));

/* The picker browses the server's files; choosing them in smart mode is this test's. */
jest.mock("../../ImportTicketsModal", () => ({
  ImportTicketsModal: ({
    open,
    errorMessage,
    onContinue,
  }: {
    open: boolean;
    errorMessage?: string;
    onContinue: (paths: string[], mode: string, browseRoot: string) => void;
  }) =>
    open ? (
      <>
        <input aria-label="pick files" onFocus={() => onContinue(["a.md", "b.md"], "smart", "/repo")} />
        {errorMessage ? <p role="alert">{errorMessage}</p> : null}
      </>
    ) : null,
}));

const TICKETS = [
  { title: "First", work_item_type: "milestone", source_label: "a.md" },
  { title: "Second", work_item_type: "feature", source_label: "b.md" },
];

/** jsdom's File has no `text()`; FileReader reads it the way a browser would. */
function readText(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(file);
  });
}

function start() {
  const onClose = jest.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ImportTicketsFlow workspaceSlug="loregarden" browsePath="." onClose={onClose} />
    </QueryClientProvider>,
  );
  screen.getByLabelText("pick files").focus();
  return { onClose };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.previewTicketImportPaths.mockResolvedValue({ tickets: TICKETS, errors: [] });
  mockApi.createBaxterChatSession.mockResolvedValue({ id: "chat-1" });
  mockApi.uploadBaxterChatAttachment.mockResolvedValue({ id: "att-1" });
  mockApi.sendBaxterChatMessage.mockResolvedValue({ id: "chat-1" });
});

it("opens a Baxter chat in the workspace that hands it the items to propose as a plan", async () => {
  const { onClose } = start();

  await waitFor(() => expect(mockNavigateToChatSession).toHaveBeenCalledWith("loregarden", "chat-1"));
  expect(onClose).toHaveBeenCalled();
  expect(mockApi.createBaxterChatSession).toHaveBeenCalledWith("loregarden", "Smart import (2 tickets)");
  const [, , file] = mockApi.uploadBaxterChatAttachment.mock.calls[0] as [string, string, File];
  expect(file.name).toBe("imported-tickets.json");
  expect(JSON.parse(await readText(file))).toEqual(TICKETS);
  const [scope, chatId, content, , attachments] = mockApi.sendBaxterChatMessage.mock.calls[0];
  expect([scope, chatId, attachments]).toEqual(["loregarden", "chat-1", ["att-1"]]);
  expect(content).toContain("loregarden_propose_ticket_plan");
  expect(mockApi.createTicketStudioSession).not.toHaveBeenCalled();
});

it("stays on the picker naming why when the files hold no tickets", async () => {
  mockApi.previewTicketImportPaths.mockResolvedValue({ tickets: [], errors: ["a.md: no front matter"] });
  const { onClose } = start();

  expect(await screen.findByRole("alert")).toHaveTextContent("a.md: no front matter");
  expect(mockApi.createBaxterChatSession).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();
});
