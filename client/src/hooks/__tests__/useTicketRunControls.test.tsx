import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";

import { api, type TicketDetail } from "../../api/client";
import { useToastStore } from "../../state/toastStore";
import { useTicketRunControls } from "../useTicketRunControls";

jest.mock("../../api/client", () => {
  const actual = jest.requireActual("../../api/client");
  return { ...actual, api: { startRun: jest.fn(), orchestrate: jest.fn(), stopTicket: jest.fn() } };
});

const mocked = api as jest.Mocked<typeof api>;
const queued = { id: "t1", admission: { admitted: false, message: "Two runs ahead of it" } } as unknown as TicketDetail;
const admitted = { id: "t1", admission: { admitted: true, message: "" } } as unknown as TicketDetail;

function setup(callbacks?: Parameters<typeof useTicketRunControls>[1]) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  const invalidate = jest.spyOn(client, "invalidateQueries");
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const { result } = renderHook(() => useTicketRunControls("t1", callbacks), { wrapper });
  const keys = () => invalidate.mock.calls.map(([filters]) => filters?.queryKey);
  return { result, keys };
}

const EVERY_FRAME = [["ticket", "t1"], ["ticket-tree"], ["tickets"], ["runs", "t1"]];

beforeEach(() => {
  jest.clearAllMocks();
  useToastStore.setState({ toasts: [] });
});

test("a stage start that became a wait says so, and refreshes what every frame reads", async () => {
  mocked.startRun.mockResolvedValue(queued);
  const onStageStarted = jest.fn();
  const { result, keys } = setup({ onStageStarted });

  await act(() => result.current.start("plan"));

  expect(mocked.startRun).toHaveBeenCalledWith("t1", expect.objectContaining({ stage_key: "plan" }));
  expect(useToastStore.getState().toasts.map((t) => t.title)).toEqual(["Queued — all slots busy"]);
  expect(keys()).toEqual(EVERY_FRAME);
  expect(onStageStarted).toHaveBeenCalledWith(queued);
});

test("a start with no stage runs the workflow from its cursor, with the same handling", async () => {
  mocked.orchestrate.mockResolvedValue(queued);
  const { result, keys } = setup();

  await act(() => result.current.start());

  expect(mocked.orchestrate).toHaveBeenCalledWith("t1", {});
  expect(useToastStore.getState().toasts).toHaveLength(1);
  expect(keys()).toEqual(EVERY_FRAME);
});

test("an admitted start raises no toast", async () => {
  mocked.orchestrate.mockResolvedValue(admitted);
  const { result } = setup();

  await act(() => result.current.start());

  expect(useToastStore.getState().toasts).toHaveLength(0);
});

test("stop refreshes the same caches", async () => {
  mocked.stopTicket.mockResolvedValue(admitted);
  const { result, keys } = setup();

  await act(() => result.current.stop());

  expect(mocked.stopTicket).toHaveBeenCalledWith("t1");
  expect(keys()).toEqual(EVERY_FRAME);
});

test("a failed stage start tells the frame, so its confirm dialog can close", async () => {
  mocked.startRun.mockRejectedValue(new Error("no slot"));
  const onStageStartFailed = jest.fn();
  const { result } = setup({ onStageStartFailed });

  await act(async () => {
    await expect(result.current.start("plan")).rejects.toThrow("no slot");
  });
  await waitFor(() => expect(onStageStartFailed).toHaveBeenCalledTimes(1));
});
