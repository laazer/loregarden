/**
 * `Back to files` must return to the picker with the previous selection intact
 * (UI-STATE-LOADING-EMPTY).
 *
 * The real `ImportTicketsModal` owns the selection, and the flow drives it as
 * `open={!confirming}` (ImportTicketsFlow.tsx:142). Only the file-system
 * explorer is stubbed here: the seam under test is the picker's reset effect
 * against the flow's open toggle, so the picker itself must be the real one.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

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
jest.mock("../../../lib/useAppNavigation", () => ({
  ...jest.requireActual("../../../lib/useAppNavigation"),
  navigateToTicket: jest.fn(),
}));

/* The listing comes from the server; choosing inside it is the picker's own state. */
jest.mock("../../ImportTicketFileExplorer", () => ({
  ImportTicketFileExplorer: ({
    onToggleFile,
    onCurrentPathChange,
  }: {
    onToggleFile: (f: { path: string; name: string; repo_path: string }, checked: boolean) => void;
    onCurrentPathChange?: (p: string) => void;
  }) => (
    <button
      type="button"
      onClick={() => {
        onCurrentPathChange?.("/repo/backlog");
        onToggleFile({ path: "/repo/backlog/a.md", name: "a.md", repo_path: "backlog/a.md" }, true);
      }}
    >
      pick a.md
    </button>
  ),
}));

const EMPTY_PREVIEW = {
  tickets: [],
  errors: [],
  warnings: [],
  total: 0,
  by_type: {},
  formats: ["md"],
  show_preview: true,
  dependency_line_count: 0,
  edge_count: 0,
  outside_workspace_count: 0,
};

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.tickets.mockResolvedValue([]);
  mockApi.previewTicketImportPaths.mockResolvedValue(EMPTY_PREVIEW);
});

it("keeps the picked files when Back to files returns to the picker", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ImportTicketsFlow workspaceSlug="loregarden" browsePath="." onClose={jest.fn()} />
    </QueryClientProvider>,
  );

  await userEvent.click(await screen.findByRole("button", { name: "pick a.md" }));
  expect(await screen.findByText(/Selected \(1\)/i)).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: /Continue with 1 file/ }));
  await userEvent.click(await screen.findByRole("button", { name: "Back to files" }));

  // Back at the picker: the operator's choice is what they left, not nothing.
  await waitFor(() => expect(screen.getByRole("button", { name: "pick a.md" })).toBeInTheDocument());
  expect(screen.getByText(/Selected \(1\)/i)).toBeInTheDocument();
});
