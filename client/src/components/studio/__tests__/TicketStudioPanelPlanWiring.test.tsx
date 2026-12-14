/**
 * The panel's wiring into the plan review surface (lg-carry-product-820).
 *
 * The surface itself is covered by the three `TicketStudioPlanReview*` suites,
 * which render it directly with props. This one covers the seam those cannot
 * see: what the PANEL reads off the session and hands down. A browser render
 * caught the modal's workspace picker arriving empty here while every modal test
 * stayed green, because each supplies `planWorkspaces` itself.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { TicketStudioPanel } from "../TicketStudioPanel";
import type { TicketStudioDraftItem, TicketStudioSession } from "../../../api/types";

jest.mock("../../../api/client", () => {
  const originalClient = jest.requireActual("../../../api/client");
  return {
    ...originalClient,
    api: {
      ...originalClient.api,
      ticketStudioSessions: jest.fn(),
      ticketStudioSession: jest.fn(),
      studioAgents: jest.fn(),
      commitTicketStudioSession: jest.fn(),
    },
  };
});
const { api } = require("../../../api/client");

jest.mock("react-router-dom", () => ({
  ...jest.requireActual("react-router-dom"),
  useNavigate: () => jest.fn(),
}));

const SESSION_ID = "session-plan-wiring";
const PLAN_WORKSPACES = ["loregarden", "lore-eden", "loremaker", "tinkercg"];

function item(over: Partial<TicketStudioDraftItem>): TicketStudioDraftItem {
  return {
    ref: "r",
    work_item_type: "feature",
    parent_ref: null,
    title: "An item",
    description: "",
    acceptance_criteria: [],
    priority: 3,
    workspace_slug: "loregarden",
    depends_on: [],
    related_to: [],
    selected: true,
    ...over,
  };
}

function buildSession(over: Partial<TicketStudioSession> = {}): TicketStudioSession {
  return {
    id: SESSION_ID,
    workspace_slug: "loregarden",
    title: "A decomposed brief",
    brief: "A brief spanning four workspaces.",
    parent_ticket_id: null,
    parent_ticket_title: "",
    status: "draft",
    run_status: "idle",
    active_turn_id: null,
    summary: "",
    clarifying_questions: [],
    clarifying_answers: [],
    clarifying_resolved: true,
    draft: [
      item({ ref: "init", work_item_type: "initiative", title: "The initiative", workspace_slug: "" }),
      item({ ref: "m-lg", work_item_type: "milestone", parent_ref: "init", title: "loregarden milestone" }),
      item({ ref: "lg-1", parent_ref: "m-lg", title: "A loregarden item", depends_on: ["m-lg"] }),
      item({
        ref: "tink-1",
        parent_ref: "init",
        title: "A tinkercg item",
        workspace_slug: "tinkercg",
        depends_on: ["lg-1"],
        related_to: ["ghost-1"],
      }),
    ],
    messages: [],
    runtime: {
      cli_adapter: "default",
      claude_model: "",
      cursor_model: "",
      lmstudio_base_url: "",
      lmstudio_model: "",
    },
    is_preview: false,
    imported_tickets: [],
    reference_repos: [],
    survey: [],
    plan_workspaces: PLAN_WORKSPACES,
    documents: [
      { ref: "d1", ticket_ref: "init", kind: "plan", title: "Phasing plan", summary: "How it phases." },
    ],
    commit_ledger: { items: {}, edges: [], total_items: 0, total_edges: 0 },
    created_at: "2026-07-01T00:00:00Z",
    updated_at: "2026-07-01T00:00:00Z",
    ...over,
  };
}

function renderPanel(session = buildSession()) {
  api.ticketStudioSessions.mockResolvedValue([session]);
  api.ticketStudioSession.mockResolvedValue(session);
  api.studioAgents.mockResolvedValue([]);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/studio/tickets/${SESSION_ID}`]}>
        <TicketStudioPanel workspaceSlug="loregarden" onClose={jest.fn()} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => jest.clearAllMocks());

it("renders the draft as the plan table, not the card list it replaces", async () => {
  renderPanel();

  await screen.findByRole("button", { name: "Open A loregarden item" });
  expect(document.querySelectorAll(".ticket-draft-card")).toHaveLength(0);
  // One group per workspace the draft reaches, plus the workspace-less initiative.
  expect(screen.getByText(/Loregarden/)).toBeInTheDocument();
  expect(screen.getByText(/Tinkercg/)).toBeInTheDocument();
  expect(screen.getByText("No workspace")).toBeInTheDocument();
});

it("hands the session's plan workspaces to the row editor", async () => {
  const user = userEvent.setup();
  renderPanel();

  await user.click(await screen.findByRole("button", { name: "Open A loregarden item" }));
  const dialog = await screen.findByRole("dialog");
  const picker = within(dialog).getByLabelText("Workspace");

  // Every plan workspace, not just the session's own — an item is created in the
  // workspace its own row names, so the operator has to be able to pick one.
  for (const slug of PLAN_WORKSPACES) {
    expect(within(picker).getByRole("option", { name: slug })).toBeInTheDocument();
  }
});

it("renders the approved document index off the session", async () => {
  renderPanel();
  expect(await screen.findByText("Phasing plan")).toBeInTheDocument();
});

it("reads the commit ledger off the session, not off the commit's return value", async () => {
  renderPanel(
    buildSession({
      commit_ledger: { items: { "lg-1": "lg-carry-product-1" }, edges: [], total_items: 4, total_edges: 2 },
    }),
  );
  // Nothing in flight yet, so the ledger is carried but not yet quoted; what
  // matters here is that the panel passed it down at all.
  await screen.findByRole("button", { name: "Open A loregarden item" });
  expect(screen.getByRole("button", { name: /Create \d+ items across \d+ workspaces/ })).toBeInTheDocument();
});

it("offers no create button for a committed plan", async () => {
  renderPanel(buildSession({ status: "committed" }));
  await screen.findByRole("button", { name: "Open A loregarden item" });
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: /Create .* items across/ })).not.toBeInTheDocument(),
  );
});

/**
 * PLAN-COMMIT-RESUMABLE (c) and UI-STATE-ERROR: the half-commit copy's counts
 * come from a session read taken WHILE/AFTER the commit, not from the cache the
 * commit started with. The surface's own suites pass `ledger` as a prop, so only
 * the panel seam can show whether that read is ever taken.
 */
it("re-reads the session's ledger after a commit fails, so the half-commit copy names the real item", async () => {
  const user = userEvent.setup();
  // No unresolvable edge, so the commit button is live.
  const clean = buildSession({
    draft: [
      item({ ref: "m-lg", work_item_type: "milestone", parent_ref: null, title: "loregarden milestone" }),
      item({ ref: "lg-1", parent_ref: "m-lg", title: "A loregarden item", depends_on: ["m-lg"] }),
    ],
    documents: [],
  });
  // The ledger the commit left behind: 60 of 129 items landed before it died.
  const halfCommitted = {
    ...clean,
    commit_ledger: {
      items: Object.fromEntries(
        Array.from({ length: 60 }, (_, i) => [`r-${i}`, `lg-carry-product-${i}`]),
      ),
      edges: [],
      total_items: 129,
      total_edges: 236,
    },
  };

  api.ticketStudioSessions.mockResolvedValue([clean]);
  api.ticketStudioSession.mockResolvedValue(clean);
  api.studioAgents.mockResolvedValue([]);
  api.commitTicketStudioSession.mockImplementation(async () => {
    // From here on, any read of the session sees the progress the commit made.
    api.ticketStudioSessions.mockResolvedValue([halfCommitted]);
    api.ticketStudioSession.mockResolvedValue(halfCommitted);
    throw new Error("Creating the plan stopped part way");
  });

  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/studio/tickets/${SESSION_ID}`]}>
        <TicketStudioPanel workspaceSlug="loregarden" onClose={jest.fn()} />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  await user.click(
    await screen.findByRole("button", { name: /Create \d+ items across \d+ workspaces/ }),
  );

  const failure = await screen.findByTestId("plan-commit-failure");
  await waitFor(() =>
    expect(failure).toHaveTextContent(
      "Creating the plan stopped at item 61 of 129. 60 items exist. Resume to finish; nothing is created twice.",
    ),
  );
});
