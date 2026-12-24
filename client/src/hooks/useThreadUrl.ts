import { useEffect, useRef } from "react";
import { useNavigate, useParams } from "react-router-dom";

export interface ThreadUrlBinding {
  /** The open thread's id as the store holds it; "" for a fresh, unsaved one. */
  storeId: string;
  /** Open the thread a URL names, switching first whatever it belongs to (a scope). */
  openFromUrl: (id: string) => void;
  /** The URL of a thread; "" is the surface with no thread named. */
  pathFor: (id: string) => string;
  /**
   * Whether the URL, naming the right id, is in full form. False when a link
   * left out what the id resolves within (the chat page's scope), so it is
   * rewritten with it.
   */
  urlComplete: boolean;
  /** False until there is something to name the thread within; nothing is synced before. */
  ready: boolean;
}

/**
 * Keeps a chat surface's URL naming its open thread, so a conversation can be
 * shared — pasted to an agent debugging it, or opened in another window.
 *
 * The route supplies the id as `:sessionId`. Two directions, one source each:
 * - the URL changed (a pasted link, Back/Forward) → the thread it names opens;
 * - the store changed (History, New chat, a first send creating the thread) →
 *   the URL follows.
 * A URL naming no thread keeps meaning "the thread you had open", and is
 * rewritten to it.
 */
export function useThreadUrl(binding: ThreadUrlBinding): void {
  const { sessionId: urlId = "" } = useParams<{ sessionId: string }>();
  const navigate = useNavigate();
  const latest = useRef(binding);
  latest.current = binding;
  const { storeId, urlComplete, ready } = binding;
  // The surface's own URL is part of the key: moving to another initiative's
  // Drive is a URL change even when neither names a thread.
  const urlKey = `${binding.pathFor("")}\n${urlId}`;
  // null on first render, so a deep link counts as a URL change.
  const lastUrlKey = useRef<string | null>(null);
  // The key this hook last wrote. Its arrival is our own echo, not a link: the
  // store may have moved on meanwhile (a dead thread cleared), and reading the
  // echo as a link would put the old id back.
  const wroteUrlKey = useRef<string | null>(null);

  useEffect(() => {
    const { openFromUrl, pathFor } = latest.current;
    const urlChanged = lastUrlKey.current !== urlKey;
    lastUrlKey.current = urlKey;
    const echo = urlChanged && wroteUrlKey.current === urlKey;
    if (urlChanged) wroteUrlKey.current = null;
    if (urlChanged && urlId && !echo) {
      openFromUrl(urlId);
      return;
    }
    if (!ready) return;
    if (storeId !== urlId || (storeId && !urlComplete)) {
      // Moving between two saved threads is a step Back should undo; giving a
      // fresh thread its id, clearing it, or completing the link is not.
      const switched = Boolean(urlId && storeId && urlId !== storeId);
      wroteUrlKey.current = `${pathFor("")}\n${storeId}`;
      navigate(pathFor(storeId), { replace: !switched });
    }
  }, [urlKey, urlId, storeId, urlComplete, ready, navigate]);
}
