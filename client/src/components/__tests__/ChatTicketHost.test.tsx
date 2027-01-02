/**
 * Filing a ticket from a conversation. Both chat entry points used to post a
 * parentless task, which the server refuses every time; these pin that they
 * open the form instead, and that what the form posts has a parent and a
 * criterion.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";

import { api } from "../../api/client";
import { useChatMessageActions } from "../../hooks/useChatMessageActions";
import { useComposerHostActions } from "../../hooks/useComposerHostActions";
import { useChatTicketStore } from "../../state/chatTicketStore";
import { ChatTicketHost } from "../ChatTicketHost";

jest.mock("../../api/client", () => ({
  api: { tickets: jest.fn(), ticketTree: jest.fn(), createTicket: jest.fn() },
}));
jest.mock("../../lib/useAppNavigation", () => ({ navigateToTicket: jest.fn() }));

const { navigateToTicket } = jest.requireMock("../../lib/useAppNavigation");
const mocked = api as jest.Mocked<typeof api>;

const row = (id: string, work_item_type: string, parent_ticket_id: string | null = null) => ({
  id,
  external_id: id,
  title: `The ${id}`,
  work_item_type,
  parent_ticket_id,
  children: [],
});
const TICKETS = [
  row("cap-first", "capability"),
  row("cap-own", "capability"),
  row("bug-1", "bug", "cap-own"),
  row("task-1", "task", "cap-own"),
  row("task-of-bug", "task", "bug-1"),
];

function wrapper({ children }: { children: React.ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

function slashCreate(title: string, ticketId: string | null = null) {
  const { result } = renderHook(
    () =>
      useComposerHostActions({
        workspaceSlug: "loregarden",
        ticketId,
        pendingApprovals: [],
        archive: null,
        session: null,
      }),
    { wrapper },
  );
  act(() => result.current.onCreateTicket?.(title));
}

const createButton = () => screen.getByRole("button", { name: "Create work item" });
const addCriterion = () =>
  fireEvent.change(screen.getByLabelText(/acceptance criteria/i), {
    target: { value: "- It scrolls to the last row" },
  });

beforeEach(() => {
  jest.clearAllMocks();
  useChatTicketStore.getState().close();
  mocked.tickets.mockResolvedValue(TICKETS as never);
  mocked.ticketTree.mockResolvedValue(TICKETS as never);
  mocked.createTicket.mockResolvedValue({ id: "new", external_id: "lg-new-1", title: "x" } as never);
});

it("/create opens the form with the title and posts nothing by itself", async () => {
  render(<ChatTicketHost />, { wrapper });
  slashCreate("Fix the scroll");

  expect(screen.getByLabelText("Title")).toHaveValue("Fix the scroll");
  expect(mocked.createTicket).not.toHaveBeenCalled();
});

it("Start as ticket opens the form with the reply as its description", () => {
  render(<ChatTicketHost />, { wrapper });
  const { result } = renderHook(() =>
    useChatMessageActions({ workspaceSlug: "loregarden", archive: null }),
  );
  const content = "## Fix the scroll\nIt stops early.";
  act(() => void result.current.onStartTicket?.({ id: "m1", role: "assistant", content }));

  expect(screen.getByLabelText("Title")).toHaveValue("Fix the scroll");
  expect(screen.getByLabelText("Description")).toHaveValue(content);
});

it("with no ticket in view, the parent is the operator's to pick, not the first in the list", async () => {
  render(<ChatTicketHost />, { wrapper });
  slashCreate("Fix the scroll");
  await waitFor(() => expect(mocked.tickets).toHaveBeenCalled());
  addCriterion();
  expect(createButton()).toBeDisabled();

  fireEvent.click(await screen.findByRole("button", { name: /choose a capability/i }));
  const picker = (await screen.findAllByRole("dialog")).at(-1)!;
  fireEvent.click(await within(picker).findByText("The cap-own"));
  fireEvent.click(within(picker).getByRole("button", { name: /select|choose|use/i }));
  await waitFor(() => expect(createButton()).toBeEnabled());
  fireEvent.click(createButton());

  await waitFor(() =>
    expect(mocked.createTicket).toHaveBeenCalledWith(
      expect.objectContaining({
        workspace_slug: "loregarden",
        title: "Fix the scroll",
        work_item_type: "task",
        parent_ticket_id: "cap-own",
        acceptance_criteria: [expect.stringContaining("It scrolls to the last row")],
      }),
    ),
  );
  await waitFor(() => expect(navigateToTicket).toHaveBeenCalledWith("new"));
  expect(useChatTicketStore.getState().draft).toBeNull();
});

it.each([
  ["task-1", "cap-own"],
  ["task-of-bug", "bug-1"],
])("from a chat about %s, the new task lands beside it under %s", async (ticketId, parent) => {
  render(<ChatTicketHost />, { wrapper });
  slashCreate("Fix the scroll", ticketId);
  await screen.findByText(new RegExp(`The ${parent}`));
  addCriterion();
  await waitFor(() => expect(createButton()).toBeEnabled());
  fireEvent.click(createButton());

  await waitFor(() =>
    expect(mocked.createTicket).toHaveBeenCalledWith(
      expect.objectContaining({ title: "Fix the scroll", parent_ticket_id: parent }),
    ),
  );
});

it("a refused create keeps the form and its text", async () => {
  mocked.createTicket.mockRejectedValue(new Error("Parent work item not found in workspace"));
  render(<ChatTicketHost />, { wrapper });
  slashCreate("Fix the scroll", "task-1");
  await screen.findByText(/The cap-own/);
  addCriterion();
  await waitFor(() => expect(createButton()).toBeEnabled());
  fireEvent.click(createButton());

  expect(await screen.findByText(/Parent work item not found/)).toBeInTheDocument();
  expect(screen.getByLabelText("Title")).toHaveValue("Fix the scroll");
  expect(navigateToTicket).not.toHaveBeenCalled();
});
