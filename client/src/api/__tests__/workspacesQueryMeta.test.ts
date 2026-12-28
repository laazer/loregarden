/**
 * lg-carry-product-3298 criterion 8's other half: the cold-cache toast for a
 * failed `["workspaces"]` read names the action, "Load workspaces", rather than
 * the generic "Load" that `api/queryClient.ts` falls back to.
 *
 * ## Why the meta does not live on the caller
 *
 * Criterion 8 asks for `meta: { errorTitle: "Load workspaces" }` on the query at
 * `pages/Dashboard.tsx`, and that alone does NOT produce the toast. TanStack
 * Query v5 keeps ONE `meta` per query, assigned by whichever observer last
 * called `setOptions`, and `client/src` has two dozen `["workspaces"]`
 * observers — `components/AppLayout.tsx` wraps every page and carries none, so
 * it erases the Console's title as it mounts. Observed in a browser against a
 * snapshot sandbox at this ticket's implement stage: with the meta on Dashboard
 * alone the toast read "Load failed".
 *
 * The title is therefore registered as a per-key default beside the key's
 * `staleTime` (`NEAR_STATIC_QUERIES`), which sits BENEATH every observer: an
 * observer that says nothing about meta inherits it instead of clearing it, and
 * one that sets its own still wins. That is also why this is not the
 * fourteen-copies shape `test/__tests__/approvalsQueryMeta.test.ts` pins for
 * `["approvals"]` — a default needs no copies and cannot be forgotten by the
 * next observer somebody adds.
 *
 * ## Stated limits
 *
 * These assertions are about which title the client formats. They say nothing
 * about whether "Load workspaces" is the right name for the action, and nothing
 * about the pane's own error line — that is
 * `components/dashboard/__tests__/DashboardWorkspacesPane.states.test.tsx`.
 */

import { QueryObserver } from "@tanstack/react-query";

import { ApiError } from "../client";
import { useToastStore } from "../../state/toastStore";
import { createQueryClient } from "../queryClient";

/** Criterion 8's literal action name. A near-miss is a different toast. */
const ERROR_TITLE = "Load workspaces";

beforeEach(() => {
  useToastStore.getState().clear();
  jest.useFakeTimers();
});
afterEach(() => jest.useRealTimers());

/**
 * Fail a cold `["workspaces"]` read under `observers` mounted in order, and
 * return the toast the client formatted.
 */
async function failColdRead(observers: Array<Record<string, unknown>>) {
  const client = createQueryClient();
  const queryFn = async () => Promise.reject(new ApiError(500, "boom"));
  const stops = observers.map((options) =>
    new QueryObserver(client, { queryKey: ["workspaces"], queryFn, ...options }).subscribe(() => undefined),
  );
  await jest.advanceTimersByTimeAsync(60_000);
  expect(client.getQueryState(["workspaces"])?.status).toBe("error");
  for (const stop of stops) stop();
  client.clear();
  return useToastStore.getState().toasts[0];
}

it("registers the action name as a default on the key, not on one caller", () => {
  expect(createQueryClient().getQueryDefaults(["workspaces"])?.meta).toEqual({ errorTitle: ERROR_TITLE });
});

it("keeps the key's staleTime, which shares the same defaults entry", () => {
  expect(createQueryClient().getQueryDefaults(["workspaces"])?.staleTime).toBe(60_000);
});

it("names the action when the only observer carries no meta of its own", async () => {
  expect((await failColdRead([{}]))?.title).toBe(`${ERROR_TITLE} failed`);
});

// Kills: putting the title back on `pages/Dashboard.tsx` alone. This is the
// race observed in the browser — AppLayout mounts around every page and names
// nothing, so it is the last writer and the generic "Load" came back.
it("survives a meta-less observer mounting after the one that names it", async () => {
  const toast = await failColdRead([{ meta: { errorTitle: ERROR_TITLE } }, {}]);

  expect(toast.title).toBe(`${ERROR_TITLE} failed`);
  expect(toast.message).toBe("boom");
});

it("still lets a caller that names something else win", async () => {
  expect((await failColdRead([{ meta: { errorTitle: "Pick a workspace" } }]))?.title).toBe("Pick a workspace failed");
});

// Kills: a default that would toast over good data. The cold-cache rule in
// `queryClient.ts` is unchanged by registering a title for the key.
it("stays quiet when a refetch fails over data already on screen", async () => {
  const client = createQueryClient();
  let fail = false;
  const queryFn = async () => (fail ? Promise.reject(new ApiError(500, "boom")) : []);
  const stop = new QueryObserver(client, { queryKey: ["workspaces"], queryFn }).subscribe(() => undefined);
  await jest.advanceTimersByTimeAsync(0);
  expect(client.getQueryState(["workspaces"])?.data).toEqual([]);

  fail = true;
  void client.refetchQueries({ queryKey: ["workspaces"] });
  await jest.advanceTimersByTimeAsync(60_000);

  expect(useToastStore.getState().toasts).toHaveLength(0);
  stop();
  client.clear();
});
