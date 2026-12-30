import { QueryClient } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { useLocation } from "react-router-dom";

import { api, type TicketSummary } from "../../../api/client";
import { BLOCKED_ON_OPTIONS, parseWorkItemsFilters, parseWorkItemsView } from "../../../lib/workItemsTable";
import { useNotificationStore } from "../../../state/notificationStore";
import { useUiStore } from "../../../state/uiStore";
import { renderWithRouter } from "../../../test/renderWithRouter";
import { ApprovalInboxPanel } from "../../ApprovalInboxPanel";

jest.mock("../../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

function Where() {
  const { pathname, search } = useLocation();
  return <output aria-label="location">{pathname + search}</output>;
}

function renderInbox() {
  return renderWithRouter(
    <>
      <ApprovalInboxPanel />
      <Where />
    </>,
    { queryClient: new QueryClient({ defaultOptions: { queries: { retry: false } } }) },
  );
}

const waiting = (n: number) =>
  Array.from({ length: n }, (_, i) => ({ id: `t${i}`, state: "blocked", blocked_on: "person" }) as TicketSummary);

describe("the inbox drawer with nothing in it", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    act(() => useNotificationStore.getState().clear());
    useUiStore.setState({ inboxOpen: true, inboxFocusRun: null });
    mockApi.approvals.mockResolvedValue([]);
  });

  afterEach(() => {
    act(() => useUiStore.setState({ inboxOpen: false }));
  });

  it("counts the tickets blocked on a person and opens exactly those", async () => {
    const onAnotherTicket = { id: "other", state: "blocked", blocked_on: "tickets" } as TicketSummary;
    mockApi.tickets.mockResolvedValue([...waiting(14), onAnotherTicket]);
    renderInbox();

    fireEvent.click(await screen.findByRole("button", { name: "14 blocked tickets need you" }));

    expect(mockApi.tickets).toHaveBeenCalledWith({ state: "blocked" });
    const params = new URL(screen.getByLabelText("location").textContent ?? "", "http://x").searchParams;
    expect(BLOCKED_ON_OPTIONS).toContain("person");
    expect(parseWorkItemsView(params.get("view"))).toBe("blocked");
    expect(parseWorkItemsFilters(params).blockedOn).toEqual(["person"]);
    expect(useUiStore.getState().inboxOpen).toBe(false);
  });

  it("offers the work in progress when no ticket is blocked on a person", async () => {
    mockApi.tickets.mockResolvedValue([]);
    renderInbox();

    fireEvent.click(await screen.findByRole("button", { name: "See work in progress" }));

    expect(screen.getByLabelText("location")).toHaveTextContent("/work-items?view=in_flight");
  });

  it("says the count did not load, and counts again on a retry", async () => {
    mockApi.tickets.mockRejectedValueOnce(new Error("database is locked"));
    renderInbox();

    expect(await screen.findByText("Blocked tickets didn’t load")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "See work in progress" })).not.toBeInTheDocument();

    mockApi.tickets.mockResolvedValue(waiting(1));
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("button", { name: "1 blocked ticket needs you" })).toBeInTheDocument();
  });

  it("does not call the inbox clear before the approvals have answered", async () => {
    let answer: (value: []) => void = () => {};
    mockApi.approvals.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    mockApi.tickets.mockResolvedValue([]);
    renderInbox();

    expect(screen.getByText("Loading the inbox…")).toBeInTheDocument();
    expect(screen.queryByText("Inbox clear")).not.toBeInTheDocument();

    await act(async () => answer([]));
    await waitFor(() => expect(screen.getByText("Inbox clear")).toBeInTheDocument());
  });
});
