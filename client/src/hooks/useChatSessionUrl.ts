import { useSearchParams } from "react-router-dom";

import { initiativeDriveSessionPath } from "../lib/appNavigation";
import { chatSessionPath } from "../lib/homeBaxter";
import { useUiStore } from "../state/uiStore";
import { useThreadUrl } from "./useThreadUrl";

/**
 * Keeps the chat page's URL naming the open thread: `/chat/<id>?scope=<scope>`.
 *
 * A session id resolves only within its scope's archive, so the scope rides
 * along; a link that names it switches the chat page to that scope first.
 */
export function useChatSessionUrl(scope: string): void {
  const [params] = useSearchParams();
  const urlScope = params.get("scope") ?? "";
  const storeId = useUiStore((s) => s.baxterChatSessionId);
  const setStoreId = useUiStore((s) => s.setBaxterChatSessionId);
  const setChatScope = useUiStore((s) => s.setChatScope);
  useThreadUrl({
    storeId,
    openFromUrl: (id) => {
      // Scope first: changing scope clears the open thread, so the id goes after.
      if (urlScope && urlScope !== scope) setChatScope(urlScope);
      setStoreId(id);
    },
    pathFor: (id) => chatSessionPath(scope, id),
    urlComplete: urlScope === scope,
    ready: Boolean(scope),
  });
}

/**
 * Keeps an initiative's Drive URL naming its open thread:
 * `/initiatives/<ref>/drive/<id>`. The initiative is the thread's scope, so the
 * path needs nothing else.
 */
export function useInitiativeDriveUrl(
  initiativeId: string,
  sessionId: string,
  openSession: (id: string) => void,
): void {
  useThreadUrl({
    storeId: sessionId,
    openFromUrl: openSession,
    pathFor: (id) => initiativeDriveSessionPath(initiativeId, id),
    urlComplete: true,
    ready: Boolean(initiativeId),
  });
}
