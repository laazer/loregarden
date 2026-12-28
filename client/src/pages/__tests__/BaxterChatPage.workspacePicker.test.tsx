/**
 * The chat page's workspace picker for a new chat, and Home's picked
 * workspaces arriving with the hand-off.
 */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { HOME_BAXTER_PROMPT_KEY, stashHomeBaxterWorkspaces } from "../../lib/homeBaxter";
import { useUiStore } from "../../state/uiStore";
import { mockedApi, renderChat, renderChatReady, resetBaxterChatPage } from "./baxterChatPageHarness";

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

jest.mock("../../api/livingMapApi", () => ({
  livingMapApi: {
    refresh: async () => ({ scope: "chat", scope_id: "", title: "", items: [], sources: [] }),
  },
}));

function pickerTrigger(): HTMLElement {
  return screen.getByRole("button", { name: /^Workspaces this chat covers/ });
}

beforeEach(() => {
  resetBaxterChatPage();
});

test("a new chat defaults to the resolved workspace and sends the picked ones on create", async () => {
  await renderChatReady();
  expect(pickerTrigger()).toHaveTextContent("loregarden");

  fireEvent.click(pickerTrigger());
  const panel = await screen.findByRole("dialog", { name: "Workspaces this chat covers" });
  fireEvent.click(await within(panel).findByRole("checkbox", { name: "blobert" }));
  await waitFor(() => expect(pickerTrigger()).toHaveTextContent("loregarden + 1"));
  // Several workspaces are a global chat, and the note says which.
  expect(useUiStore.getState().chatScope).toBe("@global");
  expect(screen.getByText(/Answering across loregarden, blobert\./)).toBeInTheDocument();

  fireEvent.change(screen.getByPlaceholderText("What should we ship today?"), {
    target: { value: "Where are we?" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Ask Baxter" }));

  await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
  expect(mockedApi.createBaxterChatSession).toHaveBeenCalledWith("@global", "", [
    "loregarden",
    "blobert",
  ]);
  // Once the thread exists its Scope card owns the focus; the picker is gone.
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: /^Workspaces this chat covers/ })).not.toBeInTheDocument(),
  );
});

test("Home's picked workspaces move the hand-off's new thread onto them", async () => {
  sessionStorage.setItem(HOME_BAXTER_PROMPT_KEY, "What is blocked?");
  stashHomeBaxterWorkspaces(["blobert", "loregarden"]);

  renderChat();

  await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
  expect(mockedApi.createBaxterChatSession).toHaveBeenCalledTimes(1);
  expect(mockedApi.createBaxterChatSession).toHaveBeenCalledWith("@global", "", [
    "blobert",
    "loregarden",
  ]);
  expect(mockedApi.sendBaxterChatMessage.mock.calls[0]?.[0]).toBe("@global");
});

test("a Home hand-off with one workspace picked opens that workspace's thread", async () => {
  sessionStorage.setItem(HOME_BAXTER_PROMPT_KEY, "What is blocked?");
  stashHomeBaxterWorkspaces(["blobert"]);

  renderChat();

  await waitFor(() => expect(mockedApi.sendBaxterChatMessage).toHaveBeenCalled());
  expect(mockedApi.createBaxterChatSession).toHaveBeenCalledWith("blobert");
  await act(async () => {});
  expect(useUiStore.getState().chatScope).toBe("blobert");
});
