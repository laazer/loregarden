import { focusManager } from "@tanstack/react-query";
import type { Query, QueryClient } from "@tanstack/react-query";

/**
 * How often a window that is on screen but not focused re-reads what it polls.
 *
 * Every polled query ticks only while react-query's `focusManager` says the
 * window is focused, and by default that means "the tab is not hidden". So a
 * loregarden window left open on a second screen, or behind the one in use,
 * polled exactly as fast as the one being read: on 2026-12-11 about five open
 * windows sent the same seven reads every 2–10 s each, roughly 2,500 requests
 * apiece in 100 minutes, on a machine already swapping.
 *
 * Focused now means focused. A visible window without focus still refreshes
 * what it shows, once a minute, so a wall display never goes silently stale;
 * a hidden one does not poll at all, as before; and focusing any window
 * re-reads its stale queries at once (`refetchOnWindowFocus`).
 */
export const BACKGROUND_POLL_MS = 60_000;

/** Whether the person is looking at this window: it is shown and has focus. */
export function windowHasFocus(doc: Document): boolean {
  return doc.visibilityState === "visible" && doc.hasFocus();
}

/** Whether any mounted reader of ``query`` polls it. */
export function isPolled(query: Query): boolean {
  return query.observers.some((observer) => {
    const interval = observer.options.refetchInterval;
    const ms = typeof interval === "function" ? interval(query) : interval;
    return typeof ms === "number" && ms > 0;
  });
}

/**
 * Make ``client``'s polling follow window focus. Returns the undo, which puts
 * react-query's own visibility rule back.
 */
export function installBackgroundPolling(client: QueryClient, win: Window = window): () => void {
  const doc = win.document;
  focusManager.setEventListener((setFocused) => {
    // `blur` also fires when focus moves into a frame inside this page, and
    // `hasFocus()` only settles after the event; read it a tick later.
    let pending: number | undefined;
    const update = () => {
      win.clearTimeout(pending);
      pending = win.setTimeout(() => setFocused(windowHasFocus(doc)), 0);
    };
    win.addEventListener("focus", update);
    win.addEventListener("blur", update);
    doc.addEventListener("visibilitychange", update);
    setFocused(windowHasFocus(doc));
    return () => {
      win.clearTimeout(pending);
      win.removeEventListener("focus", update);
      win.removeEventListener("blur", update);
      doc.removeEventListener("visibilitychange", update);
    };
  });

  const timer = win.setInterval(() => {
    if (doc.visibilityState !== "visible" || doc.hasFocus()) return;
    void client.refetchQueries({ type: "active", predicate: isPolled });
  }, BACKGROUND_POLL_MS);

  return () => {
    win.clearInterval(timer);
    focusManager.setEventListener((onFocus) => {
      const listener = () => onFocus();
      win.addEventListener("visibilitychange", listener, false);
      return () => win.removeEventListener("visibilitychange", listener);
    });
    focusManager.setFocused(undefined);
  };
}
