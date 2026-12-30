import { QueryObserver, type QueryClient, type QueryMeta } from "@tanstack/react-query";
import { waitFor } from "@testing-library/react";

import { useToastStore } from "../../state/toastStore";
import { ApiError } from "../http";
import { createQueryClient } from "../queryClient";

const toasts = () => useToastStore.getState().toasts;

let client: QueryClient;
let stops: Array<() => void>;
/** Keys whose reads answer; everything else is refused. */
let up: Set<string>;

beforeEach(() => {
  useToastStore.getState().clear();
  client = createQueryClient();
  stops = [];
  up = new Set();
});

afterEach(() => {
  stops.forEach((stop) => stop());
  client.clear();
});

/** Mount a view of `key`, as a page does, and wait for its first answer. */
async function mountRead(key: string, meta?: QueryMeta, error: unknown = new ApiError(500, `${key}: locked`)) {
  const observer = new QueryObserver(client, {
    queryKey: [key],
    queryFn: async () => (up.has(key) ? "data" : Promise.reject(error)),
    retry: false,
    meta,
  });
  const stop = observer.subscribe(() => {});
  stops.push(stop);
  await waitFor(() => expect(observer.getCurrentResult().isFetching).toBe(false));
  return { observer, stop };
}

it("reports an outage once, however many reads it takes down", async () => {
  await mountRead("usage", { errorTitle: "Load usage" });
  await mountRead("tickets", { errorTitle: "Load tickets" });
  await mountRead("runs");

  expect(toasts()).toHaveLength(1);
  expect(toasts()[0]).toMatchObject({
    title: "Parts of this page didn’t load",
    message: "The server hit an error.",
    copyMessage: "Load usage failed: usage: locked\nLoad tickets failed: tickets: locked\nLoad failed: runs: locked",
    duration: 9000,
  });
});

it("names the read when only one failed", async () => {
  await mountRead("usage", { errorTitle: "Load usage" });
  expect(toasts()).toHaveLength(1);
  expect(toasts()[0]).toMatchObject({ title: "Load usage failed", message: "usage: locked" });
});

it("does not blame one cause for failures that differ", async () => {
  await mountRead("usage", { errorTitle: "Load usage" });
  await mountRead("tickets", { errorTitle: "Load tickets" }, new ApiError(404, "gone"));
  expect(toasts()[0].message).toBe("Something went wrong.");
});

it("keeps its place and its words while the reads are asked again", async () => {
  const { observer } = await mountRead("usage", { errorTitle: "Load usage" });
  await mountRead("tickets", { errorTitle: "Load tickets" });
  const before = toasts()[0];
  await observer.refetch();
  expect(toasts()).toHaveLength(1);
  expect(toasts()[0]).toMatchObject({ id: before.id, title: before.title });
});

it("goes once every read has answered, and not before", async () => {
  const usage = await mountRead("usage", { errorTitle: "Load usage" });
  const tickets = await mountRead("tickets", { errorTitle: "Load tickets" });

  up.add("usage");
  await usage.observer.refetch();
  expect(toasts()).toHaveLength(1);

  up.add("tickets");
  await tickets.observer.refetch();
  expect(toasts()).toHaveLength(0);
});

it("leaves out a page the operator has left", async () => {
  const { stop } = await mountRead("usage", { errorTitle: "Load usage" });
  stop();
  await mountRead("tickets", { errorTitle: "Load tickets" });
  expect(toasts()).toHaveLength(1);
  expect(toasts()[0].title).toBe("Load tickets failed");
});

it("never folds in, or takes away, a failure of something a person pressed", async () => {
  useToastStore.getState().push({ title: "Delete ticket failed", message: "locked" });
  const usage = await mountRead("usage", { errorTitle: "Load usage" });
  await mountRead("tickets", { errorTitle: "Load tickets" });
  expect(toasts().map((toast) => toast.title)).toEqual(["Delete ticket failed", "Parts of this page didn’t load"]);

  up.add("usage").add("tickets");
  await client.refetchQueries();
  expect(usage.observer.getCurrentResult().data).toBe("data");
  expect(toasts().map((toast) => toast.title)).toEqual(["Delete ticket failed"]);
});
