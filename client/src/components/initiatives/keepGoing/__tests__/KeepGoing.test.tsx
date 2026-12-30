import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { ApiError, api } from "../../../../api/client";
import type { DriveView, DriveWake } from "../../../../api/driveTypes";
import type { AutopilotView, InitiativePlan } from "../../../../api/initiativeApi";
import type { BaxterChatSessionBinding } from "../../../../hooks/useBaxterChatSession";
import { DRIVE_TO_DONE_PROMPT } from "../../../../lib/dockChatPrompts";
import { KeepGoingStrip } from "../KeepGoingStrip";

jest.mock("../../../../api/client", () => {
  const actual = jest.requireActual("../../../../api/client");
  return {
    ...actual,
    api: { ...actual.api, initiativePlan: jest.fn(), setDrive: jest.fn(), setAutopilot: jest.fn() },
  };
});

const mockedApi = api as jest.Mocked<typeof api>;

/** Both switches off, as TinkerCG had them when its thread went quiet (2026-12-22). */
function planWith(autopilot: Partial<AutopilotView> = {}, drive: Partial<DriveView> = {}): InitiativePlan {
  return {
    autopilot: {
      enabled: false,
      max_parallel: 2,
      paused_reason: "",
      in_flight: 3,
      next_up: [],
      available: true,
      stops: [],
      schedule: {},
      stops_at: null,
      next_start: null,
      recent: [],
      ...autopilot,
    },
    drive: { enabled: false, stopped_reason: "", has_thread: true, available: true, last_wake: null, ...drive },
  } as unknown as InitiativePlan;
}

function wake(overrides: Partial<DriveWake> = {}): DriveWake {
  return {
    id: "w1",
    trigger: "member_blocked",
    conditions: [],
    outcome: "progress",
    moves: [],
    ledger_before: null,
    ledger_after: null,
    note: "",
    created_at: new Date(Date.now() - 5 * 60_000).toISOString(),
    settled_at: null,
    ...overrides,
  };
}

const send = jest.fn();

function chatWith(overrides: Partial<BaxterChatSessionBinding> = {}) {
  return { send, isBusy: false, isSending: false, runStatus: "idle", ...overrides } as BaxterChatSessionBinding;
}

function renderStrip(chat = chatWith()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <KeepGoingStrip initiativeId="init-uuid" chat={chat} />
    </QueryClientProvider>,
  );
}

const wakeSwitch = () => screen.findByRole("switch", { name: "Wake Baxter when work stalls" });
const startSwitch = () => screen.findByRole("switch", { name: "Start ready tickets" });

beforeEach(() => {
  jest.resetAllMocks();
  mockedApi.initiativePlan.mockResolvedValue(planWith());
  send.mockResolvedValue(undefined);
});

it("says what the two switches add up to, and again after one changes", async () => {
  mockedApi.setDrive.mockResolvedValue(planWith({}, { enabled: true }));
  renderStrip();

  expect(await screen.findByText(/Nothing new starts by itself\. If something stalls, it waits for you/)).toBeInTheDocument();
  fireEvent.click(await wakeSwitch());

  await waitFor(() => expect(mockedApi.setDrive).toHaveBeenCalledWith("init-uuid", true));
  expect(await screen.findByText(/Baxter steps in if something stalls/)).toBeInTheDocument();
  expect(await wakeSwitch()).toBeChecked();
  expect(await startSwitch()).not.toBeChecked();
});

it("turns the autopilot on and off without touching its cap", async () => {
  mockedApi.setAutopilot.mockResolvedValueOnce(planWith({ enabled: true })).mockResolvedValueOnce(planWith());
  renderStrip();

  fireEvent.click(await startSwitch());
  await waitFor(() => expect(mockedApi.setAutopilot).toHaveBeenCalledWith("init-uuid", { enabled: true }));
  await waitFor(async () => expect(await startSwitch()).toBeChecked());
  fireEvent.click(await startSwitch());
  await waitFor(() => expect(mockedApi.setAutopilot).toHaveBeenLastCalledWith("init-uuid", { enabled: false }));
});

it("saves the cap at once with the autopilot off, and keeps the server's when it fails", async () => {
  mockedApi.setAutopilot.mockResolvedValueOnce(planWith({ max_parallel: 1 })).mockRejectedValueOnce(new ApiError(500, "no"));
  renderStrip();
  const cap = await screen.findByRole("combobox", { name: "Most tickets that run at once" });

  fireEvent.change(cap, { target: { value: "1" } });
  await waitFor(() => expect(mockedApi.setAutopilot).toHaveBeenCalledWith("init-uuid", { max_parallel: 1 }));
  await waitFor(() => expect(cap).toHaveValue("1"));

  fireEvent.change(cap, { target: { value: "4" } });
  await waitFor(() => expect(mockedApi.setAutopilot).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(cap).not.toBeDisabled());
  expect(cap).toHaveValue("1");
});

it("holds a switch while its change is in flight, and puts it back when it fails", async () => {
  let fail: (e: unknown) => void = () => {};
  mockedApi.setDrive.mockReturnValue(new Promise((_, no) => (fail = no)));
  renderStrip();

  fireEvent.click(await wakeSwitch());
  expect(await screen.findByText("Saving…")).toBeInTheDocument();
  expect(await wakeSwitch()).toBeDisabled();
  fireEvent.click(await wakeSwitch());
  expect(mockedApi.setDrive).toHaveBeenCalledTimes(1);

  fail(new ApiError(500, "drive exploded"));
  await waitFor(async () => expect(await wakeSwitch()).not.toBeDisabled());
  expect(await wakeSwitch()).not.toBeChecked();
});

it("says why Baxter cannot be woken without a chat", async () => {
  mockedApi.initiativePlan.mockResolvedValue(planWith({}, { has_thread: false }));
  renderStrip();
  expect(await wakeSwitch()).toBeDisabled();
  expect(await wakeSwitch()).toHaveAccessibleDescription(/Send Baxter a message on this initiative first/);
  expect(screen.getByText(/Send Baxter a message on this initiative first/)).toHaveClass("keep-going-hint--shown");
});

it("says why either one stopped itself, and what the last wake did", async () => {
  mockedApi.initiativePlan.mockResolvedValue(
    planWith(
      { paused_reason: "3 tickets it started are blocked" },
      { stopped_reason: "the last 3 wakes moved nothing on the ledger", last_wake: wake() },
    ),
  );
  renderStrip();
  expect(await screen.findByText(/Autopilot stopped itself: 3 tickets it started are blocked/)).toBeInTheDocument();
  expect(screen.getByText(/Baxter stopped waking itself: the last 3 wakes moved nothing/)).toBeInTheDocument();
  expect(screen.getByText("Last wake 5m ago: An item went blocked · Moved the ledger")).toBeInTheDocument();
});

it("asks Baxter once, and waits while a turn runs but not while it waits on background work", async () => {
  const { unmount } = renderStrip();
  fireEvent.click(await screen.findByRole("button", { name: "Ask Baxter to finish this" }));
  expect(send).toHaveBeenCalledWith(DRIVE_TO_DONE_PROMPT);
  unmount();

  const running = renderStrip(chatWith({ isBusy: true, runStatus: "running" }));
  expect(await screen.findByRole("button", { name: "Baxter is working…" })).toBeDisabled();
  running.unmount();

  renderStrip(chatWith({ isBusy: true, runStatus: "waiting" }));
  expect(await screen.findByRole("button", { name: "Ask Baxter to finish this" })).toBeEnabled();
});

it("says it is loading, then names a failed load and retries it", async () => {
  mockedApi.initiativePlan.mockReset();
  mockedApi.initiativePlan.mockRejectedValueOnce(new ApiError(500, "plan exploded")).mockResolvedValue(planWith());
  renderStrip();
  expect(screen.getByText("Checking what runs by itself…")).toBeInTheDocument();
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("What runs by itself didn’t load");
  fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
  expect(await startSwitch()).toBeInTheDocument();
});
