import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";

import { chatWaitApi, type ChatWaitLog } from "../../../api/chatWaitApi";
import type { ChatWait } from "../../../lib/chatWait";
import { ChatWaitLogButton } from "../ChatWaitLogDialog";
import { ChatWaitStatus } from "../ChatWaitStatus";

jest.mock("../../../api/chatWaitApi", () => {
  const actual = jest.requireActual("../../../api/chatWaitApi");
  return { ...actual, chatWaitApi: { log: jest.fn() } };
});

const mockLog = chatWaitApi.log as jest.MockedFunction<typeof chatWaitApi.log>;

const WAIT: ChatWait = {
  id: "wait-1",
  command: "git push -u origin HEAD:refs/heads/fix/thing",
  log_path: "/tmp/lg-wait/push.log",
  registered_at: "2026-12-14T18:00:00Z",
  deadline: "2026-12-14T20:00:00Z",
  log_line: "pre-push server-tests [3/5]",
  landing: null,
};

function log(extra: Partial<ChatWaitLog> = {}): ChatWaitLog {
  return {
    wait_id: WAIT.id,
    log_path: WAIT.log_path,
    status: "outstanding",
    exists: true,
    size_bytes: 120,
    truncated: false,
    text: "capacity: waiting — 2 ahead\npre-push server-tests [3/5]\n",
    ...extra,
  };
}

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ChatWaitStatus wait={WAIT} logAction={<ChatWaitLogButton wait={WAIT} />} />
    </QueryClientProvider>,
  );
}

describe("ChatWaitStatus log modal", () => {
  beforeEach(() => jest.resetAllMocks());

  it("reads nothing until the log is opened", () => {
    renderCard();

    expect(screen.getByRole("button", { name: "Open log" })).toBeInTheDocument();
    expect(mockLog).not.toHaveBeenCalled();
  });

  it("opens the wait's own log in a dialog and closes it", async () => {
    mockLog.mockResolvedValue(log());
    renderCard();

    fireEvent.click(screen.getByRole("button", { name: "Open log" }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("heading", { name: "Log" })).toBeInTheDocument();
    expect(await within(dialog).findByLabelText("Log output")).toHaveTextContent(
      "capacity: waiting — 2 ahead pre-push server-tests [3/5]",
    );
    expect(within(dialog).getByText(/updates every 3s/)).toBeInTheDocument();
    expect(mockLog).toHaveBeenCalledWith("wait-1");

    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    await screen.findByRole("button", { name: "Open log" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("says when the log has not been written yet", async () => {
    mockLog.mockResolvedValue(log({ exists: false, size_bytes: 0, text: "" }));
    renderCard();

    fireEvent.click(screen.getByRole("button", { name: "Open log" }));

    expect(await screen.findByText(/Nothing written yet/)).toBeInTheDocument();
  });

  it("says a long log is shown from its end", async () => {
    mockLog.mockResolvedValue(log({ truncated: true, size_bytes: 4 * 1024 * 1024 }));
    renderCard();

    fireEvent.click(screen.getByRole("button", { name: "Open log" }));

    expect(await screen.findByText(/Showing the end of 4.0 MB/)).toBeInTheDocument();
  });

  it("shows why the log could not be read", async () => {
    mockLog.mockRejectedValue(new Error("Could not read /tmp/lg-wait/push.log: Permission denied"));
    renderCard();

    fireEvent.click(screen.getByRole("button", { name: "Open log" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("The log didn’t load");
  });
});
