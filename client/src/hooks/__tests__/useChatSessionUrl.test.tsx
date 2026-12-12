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

import { chatSessionPath } from "../../lib/homeBaxter";
import { useInitiativeAgentStore } from "../../state/initiativeAgentStore";
import { useUiStore } from "../../state/uiStore";
import { useChatSessionUrl, useInitiativeDriveUrl } from "../useChatSessionUrl";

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

function renderAt(url: string) {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route path="/chat/:sessionId?" element={<Page />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  useUiStore.setState({ chatScope: "loregarden", baxterChatSessionId: "" });
});

test("chatSessionPath carries the id and its scope, encoded", () => {
  expect(chatSessionPath("@initiative:abc", "s 1")).toBe("/chat/s%201?scope=%40initiative%3Aabc");
  expect(chatSessionPath("loregarden", "")).toBe("/chat");
});

test("a bare /chat is rewritten to the thread already open", () => {
  useUiStore.setState({ baxterChatSessionId: "sess-1" });
  renderAt("/chat");
  expect(location).toBe("/chat/sess-1?scope=loregarden");
});

test("a pasted link opens that thread in its scope", () => {
  useUiStore.setState({ chatScope: "other", baxterChatSessionId: "old" });
  renderAt("/chat/sess-2?scope=%40global");
  const state = useUiStore.getState();
  expect(state.chatScope).toBe("@global");
  expect(state.baxterChatSessionId).toBe("sess-2");
  expect(location).toBe("/chat/sess-2?scope=%40global");
});

test("a link without a scope keeps the current scope and fills it in", () => {
  renderAt("/chat/sess-3");
  expect(useUiStore.getState().baxterChatSessionId).toBe("sess-3");
  expect(location).toBe("/chat/sess-3?scope=loregarden");
});

test("opening another thread or starting a new one moves the URL", () => {
  useUiStore.setState({ baxterChatSessionId: "a" });
  renderAt("/chat");
  act(() => useUiStore.getState().setBaxterChatSessionId("b"));
  expect(location).toBe("/chat/b?scope=loregarden");
  act(() => useUiStore.getState().setBaxterChatSessionId(""));
  expect(location).toBe("/chat");
});

test("Back returns to the previous thread", () => {
  useUiStore.setState({ baxterChatSessionId: "a" });
  renderAt("/chat/a?scope=loregarden");
  act(() => useUiStore.getState().setBaxterChatSessionId("b"));
  expect(location).toBe("/chat/b?scope=loregarden");
  act(() => navigate(-1));
  expect(location).toBe("/chat/a?scope=loregarden");
  expect(useUiStore.getState().baxterChatSessionId).toBe("a");
});

test("changing scope drops the thread from the URL", () => {
  useUiStore.setState({ baxterChatSessionId: "a" });
  renderAt("/chat/a?scope=loregarden");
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
