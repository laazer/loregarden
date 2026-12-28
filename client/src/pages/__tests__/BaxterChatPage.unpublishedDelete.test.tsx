/** BaxterChatPage deleting a thread whose branch holds commits nowhere else. */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { ApiError } from "../../api/client";
import { useUiStore } from "../../state/uiStore";
import {
  fakeChatServer,
  mockedApi,
  renderChatReady,
  resetBaxterChatPage,
  seedThread,
} from "./baxterChatPageHarness";

jest.mock("../../api/client", () => {
  const actual = jest.requireActual("../../api/client");
  return {
    ...actual,
    api: {
      ...actual.api,
      approvals: jest.fn(),
      ticket: jest.fn(),
      ticketTree: jest.fn(),
      tickets: jest.fn(),
      workspaces: jest.fn(),
      initiatives: jest.fn(),
      runtimeOptions: jest.fn(),
      baxterChatSessions: jest.fn(),
      baxterChatSession: jest.fn(),
      createBaxterChatSession: jest.fn(),
      renameBaxterChatSession: jest.fn(),
      deleteBaxterChatSession: jest.fn(),
      setBaxterChatRuntime: jest.fn(),
      sendBaxterChatMessage: jest.fn(),
      stopBaxterChatTurn: jest.fn(),
      uploadBaxterChatAttachment: jest.fn(),
      resolveApproval: jest.fn(),
    },
  };
});

const BRANCH = "chat/seeing-environment-preflight-996a2d7e";

/** The server's answer for a thread with unlanded commits, until it is confirmed. */
function holdUnconfirmedDeletes(threads: Map<string, unknown>) {
  mockedApi.deleteBaxterChatSession.mockImplementation(async (_scope, id, confirmUnpublished) => {
    if (!confirmUnpublished) {
      throw new ApiError(409, `${BRANCH} has 2 commits`, {
        error: "unpublished_commits",
        message: `${BRANCH} has 2 commits`,
        branch: BRANCH,
        commits: 2,
      });
    }
    threads.delete(id);
    return { deleted: id };
  });
}

async function askToDelete(title: string) {
  act(() => useUiStore.getState().setBaxterHistoryOpen(true));
  const archive = await screen.findByRole("complementary", { name: "Chat history" });
  fireEvent.click(await within(archive).findByRole("button", { name: `Delete ${title}` }));
  fireEvent.click(
    within(screen.getByRole("group", { name: `Delete ${title}?` })).getByRole("button", {
      name: "Delete",
    }),
  );
  return screen.findByRole("dialog");
}

describe("BaxterChatPage — deleting a chat with unlanded commits", () => {
  beforeEach(() => {
    resetBaxterChatPage();
  });

  it("names the branch and count, and deletes only once the operator confirms", async () => {
    const threads = fakeChatServer();
    seedThread(threads, { id: "s9", title: "Env leak repro" });
    holdUnconfirmedDeletes(threads);
    await renderChatReady();

    const dialog = await askToDelete("Env leak repro");

    expect(within(dialog).getByText(BRANCH)).toBeInTheDocument();
    expect(dialog).toHaveTextContent("2 commits");
    expect(threads.has("s9")).toBe(true);

    fireEvent.click(within(dialog).getByRole("button", { name: "Delete chat anyway" }));

    await waitFor(() =>
      expect(mockedApi.deleteBaxterChatSession).toHaveBeenLastCalledWith("loregarden", "s9", true),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(threads.has("s9")).toBe(false);
  });

  it("keeps the chat when the operator cancels", async () => {
    const threads = fakeChatServer();
    seedThread(threads, { id: "s9", title: "Env leak repro" });
    holdUnconfirmedDeletes(threads);
    await renderChatReady();

    const dialog = await askToDelete("Env leak repro");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(mockedApi.deleteBaxterChatSession).toHaveBeenCalledTimes(1);
    expect(threads.has("s9")).toBe(true);
  });
});
