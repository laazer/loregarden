import { act, render } from "@testing-library/react";
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
  useNavigate,
  useParams,
  type NavigateFunction,
} from "react-router-dom";

import { baxterChatApi } from "../../api/baxterChatApi";
import { ApiError } from "../../api/http";
import { chatSessionPath } from "../../lib/homeBaxter";
import { pushToast } from "../../state/toastStore";
import { useInitiativeAgentStore } from "../../state/initiativeAgentStore";
import { useUiStore } from "../../state/uiStore";
import { useChatSessionUrl, useInitiativeDriveUrl } from "../useChatSessionUrl";

jest.mock("../../api/baxterChatApi", () => ({
  baxterChatApi: { threadScope: jest.fn() },
}));
jest.mock("../../state/toastStore", () => ({
  ...jest.requireActual("../../state/toastStore"),
  pushToast: jest.fn(),
}));

const threadScope = baxterChatApi.threadScope as jest.MockedFunction<
  typeof baxterChatApi.threadScope
>;

let location = "";
let navigate: NavigateFunction = () => undefined;

function Page() {
  // The page passes the resolved scope; here that is whatever the store holds.
  const scope = useUiStore((s) => s.chatScope) || "loregarden";
  useChatSessionUrl(scope);
  const loc = useLocation();
  location = `${loc.pathname}${loc.search}`;
  navigate = useNavigate();
  return null;
}

async function renderAt(url: string) {
  await act(async () => {
    render(
      <MemoryRouter initialEntries={[url]}>
        <Routes>
          <Route path="/chat/:sessionId?" element={<Page />} />
        </Routes>
      </MemoryRouter>,
    );
  });
}

beforeEach(() => {
  useUiStore.setState({ chatScope: "loregarden", baxterChatSessionId: "" });
  threadScope.mockReset();
  threadScope.mockResolvedValue("loregarden");
  (pushToast as jest.Mock).mockReset();
});

test("chatSessionPath is the id alone, encoded", () => {
  expect(chatSessionPath("s 1")).toBe("/chat/s%201");
  expect(chatSessionPath("")).toBe("/chat");
});

test("a bare /chat is rewritten to the thread already open", async () => {
  useUiStore.setState({ baxterChatSessionId: "sess-1" });
  await renderAt("/chat");
  expect(location).toBe("/chat/sess-1");
  expect(threadScope).not.toHaveBeenCalled();
});

test("a pasted link opens that thread in the scope the server names", async () => {
  useUiStore.setState({ chatScope: "other", baxterChatSessionId: "old" });
  threadScope.mockResolvedValue("@global");
  await renderAt("/chat/sess-2");
  expect(threadScope).toHaveBeenCalledWith("sess-2");
  const state = useUiStore.getState();
  expect(state.chatScope).toBe("@global");
  expect(state.baxterChatSessionId).toBe("sess-2");
  expect(location).toBe("/chat/sess-2");
});

test("the link is not rewritten to the old thread while its scope is looked up", async () => {
  useUiStore.setState({ baxterChatSessionId: "old" });
  let answer: (scope: string) => void = () => undefined;
  threadScope.mockReturnValue(new Promise((resolve) => (answer = resolve)));
  await renderAt("/chat/sess-2");
  expect(location).toBe("/chat/sess-2");
  await act(async () => answer("loregarden"));
  expect(useUiStore.getState().baxterChatSessionId).toBe("sess-2");
  expect(location).toBe("/chat/sess-2");
});

test("a link from before the scope left the URL is opened and rewritten without it", async () => {
  threadScope.mockResolvedValue("@global");
  await renderAt("/chat/sess-3?scope=loregarden");
  expect(useUiStore.getState().chatScope).toBe("@global");
  expect(useUiStore.getState().baxterChatSessionId).toBe("sess-3");
  expect(location).toBe("/chat/sess-3");
});

test("a link to a thread that no longer exists says so and falls back to the chat page", async () => {
  threadScope.mockRejectedValue(new ApiError(404, "Chat session not found"));
  await renderAt("/chat/gone");
  expect(pushToast).toHaveBeenCalledWith(
    expect.objectContaining({ message: "That conversation no longer exists.", tone: "error" }),
  );
  expect(useUiStore.getState().baxterChatSessionId).toBe("");
  expect(location).toBe("/chat");
});

test("a failed lookup is shown and the thread is tried in the current scope", async () => {
  threadScope.mockRejectedValue(new Error("offline"));
  await renderAt("/chat/sess-4");
  expect(pushToast).toHaveBeenCalledWith(expect.objectContaining({ tone: "error" }));
  expect(useUiStore.getState().chatScope).toBe("loregarden");
  expect(useUiStore.getState().baxterChatSessionId).toBe("sess-4");
  expect(location).toBe("/chat/sess-4");
});

test("opening another thread or starting a new one moves the URL", async () => {
  useUiStore.setState({ baxterChatSessionId: "a" });
  await renderAt("/chat");
  act(() => useUiStore.getState().setBaxterChatSessionId("b"));
  expect(location).toBe("/chat/b");
  act(() => useUiStore.getState().setBaxterChatSessionId(""));
  expect(location).toBe("/chat");
});

test("Back returns to the previous thread", async () => {
  useUiStore.setState({ baxterChatSessionId: "a" });
  await renderAt("/chat/a");
  act(() => useUiStore.getState().setBaxterChatSessionId("b"));
  expect(location).toBe("/chat/b");
  await act(async () => navigate(-1));
  expect(location).toBe("/chat/a");
  expect(useUiStore.getState().baxterChatSessionId).toBe("a");
});

test("changing scope drops the thread from the URL", async () => {
  useUiStore.setState({ baxterChatSessionId: "a" });
  await renderAt("/chat/a");
  act(() => useUiStore.getState().setChatScope("other"));
  expect(useUiStore.getState().baxterChatSessionId).toBe("");
  expect(location).toBe("/chat");
});

describe("an initiative's Drive view", () => {
  function DrivePage({ initiativeId }: { initiativeId: string }) {
    const sessionId = useInitiativeAgentStore((s) => s.baxterSessionByInitiative[initiativeId] ?? "");
    const setBaxterSession = useInitiativeAgentStore((s) => s.setBaxterSession);
    useInitiativeDriveUrl(initiativeId, sessionId, (id) => setBaxterSession(initiativeId, id));
    const loc = useLocation();
    location = `${loc.pathname}${loc.search}`;
    navigate = useNavigate();
    return null;
  }

  function DriveRoute() {
    const { initiativeId = "" } = useParams<{ initiativeId: string }>();
    return <DrivePage initiativeId={initiativeId} />;
  }

  function renderDrive(url: string) {
    return render(
      <MemoryRouter initialEntries={[url]}>
        <Routes>
          <Route path="/initiatives/:initiativeId/drive/:sessionId?" element={<DriveRoute />} />
        </Routes>
      </MemoryRouter>,
    );
  }

  beforeEach(() => {
    useInitiativeAgentStore.setState({ baxterSessionByInitiative: {} });
  });

  test("the bare Drive URL is rewritten to the initiative's open thread", () => {
    useInitiativeAgentStore.setState({ baxterSessionByInitiative: { "init-a": "s1" } });
    renderDrive("/initiatives/init-a/drive");
    expect(location).toBe("/initiatives/init-a/drive/s1");
  });

  test("a pasted link opens that thread for that initiative only", () => {
    useInitiativeAgentStore.setState({ baxterSessionByInitiative: { "init-b": "keep" } });
    renderDrive("/initiatives/init-a/drive/s9");
    expect(useInitiativeAgentStore.getState().baxterSessionByInitiative).toEqual({
      "init-a": "s9",
      "init-b": "keep",
    });
    expect(location).toBe("/initiatives/init-a/drive/s9");
  });

  test("moving to another initiative's Drive shows that initiative's thread", () => {
    useInitiativeAgentStore.setState({ baxterSessionByInitiative: { "init-a": "s1", "init-b": "s2" } });
    renderDrive("/initiatives/init-a/drive/s1");
    act(() => navigate("/initiatives/init-b/drive"));
    expect(location).toBe("/initiatives/init-b/drive/s2");
    expect(useInitiativeAgentStore.getState().baxterSessionByInitiative["init-a"]).toBe("s1");
  });

  test("New chat drops the thread from the URL; Back after switching threads returns", () => {
    useInitiativeAgentStore.setState({ baxterSessionByInitiative: { "init-a": "s1" } });
    renderDrive("/initiatives/init-a/drive/s1");
    act(() => useInitiativeAgentStore.getState().setBaxterSession("init-a", "s2"));
    expect(location).toBe("/initiatives/init-a/drive/s2");
    act(() => navigate(-1));
    expect(location).toBe("/initiatives/init-a/drive/s1");
    expect(useInitiativeAgentStore.getState().baxterSessionByInitiative["init-a"]).toBe("s1");
    act(() => useInitiativeAgentStore.getState().setBaxterSession("init-a", ""));
    expect(location).toBe("/initiatives/init-a/drive");
  });
});
