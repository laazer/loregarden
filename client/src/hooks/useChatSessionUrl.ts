import { useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { baxterChatApi } from "../api/baxterChatApi";
import { ApiError } from "../api/http";
import { initiativeDriveSessionPath } from "../lib/appNavigation";
import { chatSessionPath } from "../lib/homeBaxter";
import { describeError, pushToast } from "../state/toastStore";
import { useUiStore } from "../state/uiStore";
import { useThreadUrl } from "./useThreadUrl";

/**
 * Keeps the chat page's URL naming the open thread: `/chat/<id>`.
 *
 * A session id resolves only within its scope's archive, so a link to a thread
 * that is not the one open asks the server which archive it lives in and
 * switches the chat page there first. Nothing syncs back to the URL while that
 * answer is in flight, or the link would be rewritten to the old thread.
 * Links from before the scope left the URL (`?scope=`) are rewritten without it.
 */
export function useChatSessionUrl(scope: string): void {
  const [params] = useSearchParams();
  const storeId = useUiStore((s) => s.baxterChatSessionId);
  const setStoreId = useUiStore((s) => s.setBaxterChatSessionId);
  const setChatScope = useUiStore((s) => s.setChatScope);
  const [resolving, setResolving] = useState("");
  // The id of the latest link opened; an older answer arriving late is dropped.
  const latestLink = useRef("");
  const latestScope = useRef(scope);
  latestScope.current = scope;
  useThreadUrl({
    storeId,
    openFromUrl: (id) => {
      latestLink.current = id;
      if (id === useUiStore.getState().baxterChatSessionId) return;
      setResolving(id);
      baxterChatApi.threadScope(id).then(
        (threadScope) => {
          if (latestLink.current !== id) return;
          // Scope first: changing scope clears the open thread, so the id goes after.
          if (threadScope !== latestScope.current) setChatScope(threadScope);
          setStoreId(id);
          setResolving("");
        },
        (error: unknown) => {
          if (latestLink.current !== id) return;
          const gone = error instanceof ApiError && error.status === 404;
          pushToast({
            title: "Open chat",
            message: gone
              ? "That conversation no longer exists."
              : describeError(error, "Could not find which archive this conversation is in"),
            tone: "error",
          });
          // A dead link falls back to the chat page; anything else is tried in
          // the current archive, which opens it if it lives there.
          setStoreId(gone ? "" : id);
          setResolving("");
        },
      );
    },
    pathFor: (id) => chatSessionPath(id),
    urlComplete: !params.has("scope"),
    ready: Boolean(scope) && !resolving,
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
