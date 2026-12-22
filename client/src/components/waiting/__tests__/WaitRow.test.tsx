import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { WaitRow } from "../WaitRow";
import { api } from "../../../api/client";
import { wakeWait, type WaitingRow } from "../../../api/waitingApi";
import { pushToast } from "../../../state/toastStore";

/**
 * lg-living-map-3462 — every action on a wait row updates it in place, shows
 * itself in flight, and on failure leaves the error on the row with a retry.
 */

jest.mock("../../../api/waitingApi", () => ({
  ...jest.requireActual("../../../api/waitingApi"),
  wakeWait: jest.fn(),
}));
jest.mock("../../../api/client", () => ({
  ...jest.requireActual("../../../api/client"),
  api: { updateTicket: jest.fn() },
}));
jest.mock("../../../state/toastStore", () => ({
  ...jest.requireActual("../../../state/toastStore"),
  pushToast: jest.fn(),
}));

const mockWake = wakeWait as jest.Mock;
const mockUpdate = api.updateTicket as jest.Mock;
const mockToast = pushToast as jest.Mock;

const ROW: WaitingRow = {
  key: "wait-w1",
  source: "wait",
  ticket: { id: "t1", external_id: "lg-adopt-from-3458", title: "Measure review dispatch" },
  text: "The 30-day window closes",
  wait: {
    id: "w1",
    kind: "date",
    reason: "The 30-day window closes",
    wake_at: "2099-01-18T00:00:00+00:00",
    wake_on: "2099-01-18",
    waits_for: null,
    created_at: "2026-12-22T15:00:00+00:00",
    overdue: false,
  },
};

/** A promise the test settles by hand, so the in-flight state can be read. */
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function renderRow(row: WaitingRow = ROW) {
  const onChanged = jest.fn();
  render(
    <MemoryRouter>
      <ul>
        <WaitRow row={row} workspaceSlug="loregarden" onChanged={onChanged} />
      </ul>
    </MemoryRouter>,
  );
  return { onChanged };
}

beforeEach(() => {
  mockWake.mockReset();
  mockUpdate.mockReset();
  mockToast.mockReset();
});

describe("Wake now", () => {
  it("shows waking… while in flight, then says it woke and refreshes the board", async () => {
    const pending = deferred<{ ticket_id: string; state: string }>();
    mockWake.mockReturnValue(pending.promise);
    const { onChanged } = renderRow();

    fireEvent.click(screen.getByRole("button", { name: "Wake now" }));

    expect(screen.getByRole("status")).toHaveTextContent("waking…");
    expect(screen.getByRole("button", { name: "Wake now" })).toBeDisabled();
    await act(async () => pending.resolve({ ticket_id: "t1", state: "backlog" }));
    expect(mockWake).toHaveBeenCalledWith("w1");
    expect(screen.getByRole("status")).toHaveTextContent("Woken: back in the backlog");
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("keeps the error on the row with a retry that tries again", async () => {
    mockWake.mockRejectedValueOnce(new Error("409 Nothing to wake"));
    mockWake.mockResolvedValueOnce({ ticket_id: "t1", state: "backlog" });
    const { onChanged } = renderRow();

    fireEvent.click(screen.getByRole("button", { name: "Wake now" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("409 Nothing to wake");
    expect(mockToast).toHaveBeenCalledWith(
      expect.objectContaining({ tone: "error", title: "Could not wake it: lg-adopt-from-3458" }),
    );
    expect(onChanged).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(mockWake).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("Move date", () => {
  it("sends the new day as a date wait, keeping the reason", async () => {
    mockUpdate.mockResolvedValue({});
    const { onChanged } = renderRow();

    fireEvent.click(screen.getByRole("button", { name: "Move date" }));
    fireEvent.change(screen.getByLabelText("Wake on"), { target: { value: "2099-02-01" } });
    fireEvent.click(screen.getByRole("button", { name: "Save date" }));

    expect(screen.getByRole("status")).toHaveTextContent("moving the date…");
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(mockUpdate).toHaveBeenCalledWith("t1", {
      wait_reason: "The 30-day window closes",
      wait_kind: "date",
      wake_at: "2099-02-01",
    });
    expect(screen.queryByLabelText("Wake on")).toBeNull(); // the editor closed
  });

  it("keeps the editor open with the error and a retry", async () => {
    mockUpdate.mockRejectedValueOnce(new Error("wake_at 2099-02-01 is not an ISO date"));
    mockUpdate.mockResolvedValueOnce({});
    const { onChanged } = renderRow();

    fireEvent.click(screen.getByRole("button", { name: "Move date" }));
    fireEvent.change(screen.getByLabelText("Wake on"), { target: { value: "2099-02-01" } });
    fireEvent.click(screen.getByRole("button", { name: "Save date" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("not an ISO date");
    expect(screen.getByLabelText("Wake on")).toHaveValue("2099-02-01");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(mockUpdate).toHaveBeenCalledTimes(2);
  });
});

describe("Edit reason", () => {
  it("resends the wait whole with the new reason", async () => {
    mockUpdate.mockResolvedValue({});
    const { onChanged } = renderRow();

    fireEvent.click(screen.getByRole("button", { name: "Edit reason" }));
    fireEvent.change(screen.getByLabelText("What is it waiting for?"), {
      target: { value: "  The window and a sign-off  " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save reason" }));

    expect(screen.getByRole("status")).toHaveTextContent("saving the reason…");
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    expect(mockUpdate).toHaveBeenCalledWith("t1", {
      wait_reason: "The window and a sign-off",
      wait_kind: "date",
      wake_at: "2099-01-18",
    });
  });

  it("shows the failure with a retry and refreshes nothing", async () => {
    mockUpdate.mockRejectedValue(new Error("revision conflict"));
    const { onChanged } = renderRow();

    fireEvent.click(screen.getByRole("button", { name: "Edit reason" }));
    fireEvent.click(screen.getByRole("button", { name: "Save reason" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("revision conflict");
    expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
    expect(mockToast).toHaveBeenCalledWith(
      expect.objectContaining({ title: "Could not save the reason: lg-adopt-from-3458" }),
    );
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("is refused on a date wait whose day has passed, saying why", () => {
    renderRow({ ...ROW, wait: { ...ROW.wait!, overdue: true } });

    const edit = screen.getByRole("button", { name: "Edit reason" });
    expect(edit).toBeDisabled();
    expect(edit).toHaveAttribute("title", "Its date has passed: move the date or wake it first");
  });
});

it("a ticket wait keeps the ticket it waits for when its reason changes", async () => {
  mockUpdate.mockResolvedValue({});
  renderRow({
    ...ROW,
    wait: {
      ...ROW.wait!,
      kind: "ticket",
      wake_at: null,
      wake_on: null,
      waits_for: { id: "t9", external_id: "lg-x-9", title: "the awaited" },
    },
  });

  fireEvent.click(screen.getByRole("button", { name: "Edit reason" }));
  fireEvent.click(screen.getByRole("button", { name: "Save reason" }));

  await waitFor(() => expect(mockUpdate).toHaveBeenCalled());
  expect(mockUpdate).toHaveBeenCalledWith("t1", {
    wait_reason: "The 30-day window closes",
    wait_kind: "ticket",
    waits_for: "t9",
  });
});
