import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiError } from "../../../api/http";
import { ImportTicketsFlow } from "../ImportTicketsFlow";

const mockApi = {
  previewTicketImportPaths: jest.fn(),
  importTickets: jest.fn(),
  tickets: jest.fn(),
};
jest.mock("../../../api/client", () => {
  const actual = jest.requireActual("../../../api/client");
  return { ...actual, get api() { return mockApi; } };
});

const mockNavigateToTicket = jest.fn();
jest.mock("../../../lib/useAppNavigation", () => ({
  ...jest.requireActual("../../../lib/useAppNavigation"),
  navigateToTicket: (...args: unknown[]) => mockNavigateToTicket(...args),
}));

/* The picker browses the server's files; what follows a choice is this test's. */
/* `onContinue` carries the picker's current directory as a third argument (R12),
   so the flow can send it as `browse_root`. */
jest.mock("../../ImportTicketsModal", () => ({
  ImportTicketsModal: ({
    open,
    onContinue,
  }: {
    open: boolean;
    onContinue: (paths: string[], mode: string, browseRoot: string) => void;
  }) =>
    open ? (
      <input aria-label="pick files" onFocus={() => onContinue(["a.md"], "regular", "/repo/backlog")} />
    ) : null,
}));

const TICKETS = [
  { title: "First", work_item_type: "milestone", source_label: "a.md" },
  { title: "Second", work_item_type: "milestone", source_label: "b.md" },
];
const PREVIEW = {
  tickets: TICKETS,
  errors: [],
  warnings: [],
  total: 2,
  by_type: { milestone: 2 },
  formats: ["md"],
  show_preview: true,
};

async function confirmImport() {
  const onClose = jest.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ImportTicketsFlow workspaceSlug="loregarden" browsePath="." onClose={onClose} />
    </QueryClientProvider>,
  );
  screen.getByLabelText("pick files").focus();
  await userEvent.click(await screen.findByRole("button", { name: "Import 2 items" }));
  return { onClose };
}

const rejections: unknown[] = [];
const record = (reason: unknown) => rejections.push(reason);

beforeEach(() => {
  jest.clearAllMocks();
  rejections.length = 0;
  process.on("unhandledRejection", record);
  mockApi.previewTicketImportPaths.mockResolvedValue(PREVIEW);
  mockApi.tickets.mockResolvedValue([]);
});
afterEach(() => {
  process.off("unhandledRejection", record);
});

it("stays on the result step instead of navigating away when everything was created", async () => {
  /* UI-RESULT. `navigateToTicket` on success unmounted the flow and took the
     account of what each source file is now represented by with it — the one
     thing the operator needs before deleting anything. The only navigation
     left is the result footer's `Open <first external id>`. */
  mockApi.importTickets.mockResolvedValue({
    created_count: 2,
    ticket_ids: ["t-1", "t-2"],
    errors: [],
    edges_created: 1,
    unresolved_refs: ["b.md → adam Sprint 1"],
    source_files: [
      {
        source_path: "/repo/a.md",
        source_relative_path: "a.md",
        ticket_ids: ["t-1"],
        external_ids: ["lor-1"],
        edges_created: 0,
        unresolved_refs: [],
        complete: true,
        incomplete_reason: "",
      },
      {
        source_path: "/repo/b.md",
        source_relative_path: "b.md",
        ticket_ids: ["t-2"],
        external_ids: ["lor-2"],
        edges_created: 1,
        unresolved_refs: ["b.md → adam Sprint 1"],
        complete: true,
        incomplete_reason: "",
      },
    ],
  });
  const { onClose } = await confirmImport();

  expect(await screen.findByText("Imported 2 work items")).toBeInTheDocument();
  expect(mockApi.importTickets).toHaveBeenCalledTimes(1);
  expect(mockNavigateToTicket).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();
});

it("navigates only when `Open <first external id>` is pressed", async () => {
  /* UI-RESULT. The navigation is the operator's choice now, and it names the
     ticket it will open rather than "the first one". */
  mockApi.importTickets.mockResolvedValue({
    created_count: 1,
    ticket_ids: ["t-1"],
    errors: [],
    edges_created: 0,
    unresolved_refs: [],
    source_files: [
      {
        source_path: "/repo/a.md",
        source_relative_path: "a.md",
        ticket_ids: ["t-1"],
        external_ids: ["lor-1"],
        edges_created: 0,
        unresolved_refs: [],
        complete: true,
        incomplete_reason: "",
      },
    ],
  });
  await confirmImport();

  await userEvent.click(await screen.findByRole("button", { name: "Open lor-1" }));
  expect(mockNavigateToTicket).toHaveBeenCalledWith("t-1", { replace: true });
});

it("sends the directory the picker was browsing as `browse_root`", async () => {
  /* R4 + UI-PROVENANCE. Nothing in the request carried the root the operator
     browsed from, so `source_relative_path` had nothing to be relative to and
     the card could only show a basename. */
  mockApi.importTickets.mockResolvedValue({ created_count: 0, ticket_ids: [], errors: [] });
  const onClose = jest.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ImportTicketsFlow workspaceSlug="loregarden" browsePath="/repo" onClose={onClose} />
    </QueryClientProvider>,
  );
  screen.getByLabelText("pick files").focus();

  await waitFor(() => expect(mockApi.previewTicketImportPaths).toHaveBeenCalled());
  expect(mockApi.previewTicketImportPaths).toHaveBeenCalledWith({
    workspace_slug: "loregarden",
    file_paths: ["a.md"],
    browse_root: "/repo/backlog",
  });
});

it("stays to say which tickets were not created, instead of leaving for one that was", async () => {
  mockApi.importTickets.mockResolvedValue({
    created_count: 1,
    ticket_ids: ["t-1"],
    errors: ["b.md: could not resolve parent work item"],
  });
  const { onClose } = await confirmImport();

  const dialog = await screen.findByRole("dialog", { name: "Some work items were not imported" });
  expect(dialog).toHaveTextContent("1 of 2 created");
  expect(within(dialog).getByRole("listitem")).toHaveTextContent("b.md: could not resolve parent work item");
  expect(within(dialog).queryByRole("button", { name: /^Import/ })).not.toBeInTheDocument();
  expect(mockNavigateToTicket).not.toHaveBeenCalled();
  expect(onClose).not.toHaveBeenCalled();

  await userEvent.click(within(dialog).getByText("Close"));
  expect(onClose).toHaveBeenCalledTimes(1);
});

it("keeps the draft and says why when the import itself fails", async () => {
  mockApi.importTickets.mockRejectedValue(new ApiError(409, "the database is being migrated"));
  const { onClose } = await confirmImport();

  /* CHANGED by UI-STATE-ERROR-INFLIGHT: the failure now reads as one sentence
     that says the edits survived and what to do next, rather than the bare
     detail this asserted. The detail is still in it, and still toasted under
     `Import tickets` by the mutation's own meta. */
  expect(
    await screen.findByText(
      "Could not import: the database is being migrated. Your edits are still here — fix the item it names and press Import again.",
    ),
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Import 2 items" })).toBeEnabled();
  expect(onClose).not.toHaveBeenCalled();
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(rejections).toEqual([]);
});
