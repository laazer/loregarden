import { QueryClient, QueryObserver } from "@tanstack/react-query";

import { BACKGROUND_POLL_MS, installBackgroundPolling } from "../backgroundPolling";

/**
 * Real react-query observers under fake timers; only the window's focus and
 * visibility are stood in, because jsdom has no second window to move to.
 */
let focused = true;
let visibility: DocumentVisibilityState = "visible";

function look(next: { focused: boolean; visibility?: DocumentVisibilityState }) {
  focused = next.focused;
  visibility = next.visibility ?? "visible";
  window.dispatchEvent(new Event(focused ? "focus" : "blur"));
  jest.advanceTimersByTime(0); // the listener reads `hasFocus()` a tick after the event
}

let client: QueryClient;
let undo: () => void;
const unsubscribes: Array<() => void> = [];

function watch(key: string, refetchInterval: number | false) {
  const queryFn = jest.fn(async () => key);
  const observer = new QueryObserver(client, { queryKey: [key], queryFn, refetchInterval });
  unsubscribes.push(observer.subscribe(() => undefined));
  return queryFn;
}

async function elapse(ms: number) {
  await jest.advanceTimersByTimeAsync(ms);
}

beforeEach(() => {
  jest.useFakeTimers();
  focused = true;
  visibility = "visible";
  jest.spyOn(document, "hasFocus").mockImplementation(() => focused);
  jest.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.mount(); // as `QueryClientProvider` does: what makes focus re-read stale queries
  undo = installBackgroundPolling(client);
});

afterEach(() => {
  unsubscribes.splice(0).forEach((unsubscribe) => unsubscribe());
  undo();
  client.unmount();
  client.clear();
  jest.useRealTimers();
  jest.restoreAllMocks();
});

test("a focused window polls at each query's own interval", async () => {
  const fetches = watch("status", 1_000);
  await elapse(0);

  await elapse(5_000);

  expect(fetches).toHaveBeenCalledTimes(6);
});

test("a visible window without focus re-reads what it polls once a minute, not every tick", async () => {
  const fetches = watch("status", 1_000);
  await elapse(0);
  look({ focused: false });

  await elapse(BACKGROUND_POLL_MS - 1_000);
  expect(fetches).toHaveBeenCalledTimes(1);

  await elapse(1_000);
  expect(fetches).toHaveBeenCalledTimes(2);
});

test("focusing a background window re-reads at once and resumes the full rate", async () => {
  const fetches = watch("status", 1_000);
  await elapse(0);
  look({ focused: false });
  await elapse(10_000);
  expect(fetches).toHaveBeenCalledTimes(1);

  look({ focused: true });
  await elapse(0);
  expect(fetches).toHaveBeenCalledTimes(2);

  await elapse(3_000);
  expect(fetches).toHaveBeenCalledTimes(5);
});

test("a hidden window does not poll at all", async () => {
  const fetches = watch("status", 1_000);
  await elapse(0);
  look({ focused: false, visibility: "hidden" });

  await elapse(2 * BACKGROUND_POLL_MS);

  expect(fetches).toHaveBeenCalledTimes(1);
});

test("the minute refresh leaves a query nobody polls alone", async () => {
  const polled = watch("status", 1_000);
  const once = watch("ticket-detail", false);
  await elapse(0);
  look({ focused: false });

  await elapse(BACKGROUND_POLL_MS);

  expect(polled).toHaveBeenCalledTimes(2);
  expect(once).toHaveBeenCalledTimes(1);
});

test("undoing it puts back react-query's rule: a visible window polls even without focus", async () => {
  look({ focused: false });
  undo();
  undo = () => undefined;
  const fetches = watch("status", 1_000);
  await elapse(0);

  await elapse(3_000);

  expect(fetches).toHaveBeenCalledTimes(4);
});
