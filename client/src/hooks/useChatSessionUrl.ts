import { useEffect, useRef } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";

import { chatSessionPath } from "../lib/homeBaxter";
import { useUiStore } from "../state/uiStore";

/**
 * Keeps the chat page's URL naming the open thread: `/chat/<id>?scope=<scope>`.
 *
 * The thread's id in the address bar is what makes a conversation shareable —
 * pasted to an agent debugging it, or opened in another window. A session id
 * resolves only within its scope's archive, so the scope rides along.
 *
 * Two directions, one source each:
 * - the URL changed (a pasted link, Back/Forward) → the store opens that thread;
 * - the store changed (History, New chat, a first send creating the thread) →
 *   the URL follows.
 * A bare `/chat` keeps meaning "the thread you had open", and is rewritten to it.
 */
export function useChatSessionUrl(scope: string): void {
  const { sessionId: urlId = "" } = useParams<{ sessionId: string }>();
  const [params] = useSearchParams();
  const urlScope = params.get("scope") ?? "";
  const storeId = useUiStore((s) => s.baxterChatSessionId);
  const setStoreId = useUiStore((s) => s.setBaxterChatSessionId);
  const setChatScope = useUiStore((s) => s.setChatScope);
  const navigate = useNavigate();
  // null on first render, so a deep link counts as a URL change.
  const lastUrlId = useRef<string | null>(null);
  // The id this hook last wrote to the URL. Its arrival is our own echo, not a
  // link: the store may have moved on meanwhile (a dead thread cleared), and
  // reading the echo as a link would put the old id back.
  const wroteUrlId = useRef<string | null>(null);

  useEffect(() => {
    const urlChanged = lastUrlId.current !== urlId;
    lastUrlId.current = urlId;
    const echo = urlChanged && wroteUrlId.current === urlId;
    if (urlChanged) wroteUrlId.current = null;
    if (urlChanged && urlId && !echo) {
      // Scope first: changing scope clears the open thread, so the id goes after.
      if (urlScope && urlScope !== scope) setChatScope(urlScope);
      if (urlId !== useUiStore.getState().baxterChatSessionId) setStoreId(urlId);
      return;
    }
    if (!scope) return;
    if (storeId !== urlId || (storeId && urlScope !== scope)) {
      // Moving between two saved threads is a step Back should undo; giving a
      // fresh thread its id, clearing it, or filling in the scope is not.
      const switched = Boolean(urlId && storeId && urlId !== storeId);
      wroteUrlId.current = storeId;
      navigate(chatSessionPath(scope, storeId), { replace: !switched });
    }
  }, [urlId, urlScope, scope, storeId, setStoreId, setChatScope, navigate]);
}
