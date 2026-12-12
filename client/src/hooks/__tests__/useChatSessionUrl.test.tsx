import { act, render } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate, type NavigateFunction } from "react-router-dom";

import { chatSessionPath } from "../../lib/homeBaxter";
import { useUiStore } from "../../state/uiStore";
import { useChatSessionUrl } from "../useChatSessionUrl";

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
