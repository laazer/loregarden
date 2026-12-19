import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import type { TicketStudioPanelProps } from "../TicketStudioPanel";
import { TicketStudioPanel } from "../TicketStudioPanel";
import type { TicketStudioSession } from "../../../api/types";

/**
 * Integration test suite for post-finalization UX in Studio context.
 *
 * Ticket:   43-post-finalization-ux-and-navigation
 *
 * Tests the full flow: user completes hierarchy editing in Studio → clicks
 * "Create tickets" → POST /api/ticket-studio/sessions/:id/commit succeeds →
 * FinalizationConfirmation displays with counts → user can navigate to the
 * created hierarchy.
 *
 * Acceptance Criteria:
 *   - AC1: Success confirmation displayed after finalization
 *   - AC2: Clear indication of what was created (milestone/feature/capability/task counts)
 *   - AC3: Navigation to created hierarchy available
 */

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

const mockNavigate = jest.fn();
jest.mock("react-router-dom", () => ({
  ...jest.requireActual("react-router-dom"),
  useNavigate: () => mockNavigate,
}));

const SESSION_ID = "session-fin-1";

function buildSession(overrides: Partial<TicketStudioSession> = {}): TicketStudioSession {
  return {
    id: SESSION_ID,
    workspace_slug: "loregarden",
    title: "Login Feature",
    brief: "User authentication system",
    parent_ticket_id: null,
    parent_ticket_title: "",
    status: "draft",
    run_status: "idle",
    active_turn_id: null,
    summary: "Scoped into a feature with tasks.",
    clarifying_questions: [],
    clarifying_answers: [],
    clarifying_resolved: true,
    draft: [
      {
        ref: "f1",
        work_item_type: "feature",
        parent_ref: null,
        title: "Email Login Flow",
        description: "Email-based authentication",
        acceptance_criteria: ["Accept email/password"],
        priority: 1,
        workspace_slug: "",
        depends_on: [],
        related_to: [],
        selected: true,
      },
      {
        ref: "t1",
        work_item_type: "task",
        parent_ref: "f1",
        title: "Create LoginForm component",
        description: "",
        acceptance_criteria: [],
        priority: 2,
        workspace_slug: "",
        depends_on: [],
        related_to: [],
        selected: true,
      },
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
    plan_workspaces: [],
    documents: [],
    commit_ledger: { items: {}, edges: [], total_items: 0, total_edges: 0 },
    created_at: "2026-07-01T00:00:00Z",
    updated_at: "2026-07-01T00:00:00Z",
    ...overrides,
  };
}

const FINALIZE_SUCCESS_RESPONSE = {
  session_id: SESSION_ID,
  created_ticket_ids: ["uuid-m1", "uuid-f1", "uuid-t1"],
  created_count: 3,
  breakdown: { milestone: 1, feature: 1, task: 1 },
  root_ticket_id: "uuid-root",
};

function renderStudioPanel(overrides: Partial<TicketStudioPanelProps> = {}) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  const props: TicketStudioPanelProps = {
    workspaceSlug: "loregarden",
    onClose: jest.fn(),
    ...overrides,
  };

  const utils = render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/studio/tickets/${SESSION_ID}`]}>
        <TicketStudioPanel {...props} />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  return { ...utils, props };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockNavigate.mockClear();
  api.ticketStudioSessions.mockResolvedValue([buildSession()]);
  api.ticketStudioSession.mockResolvedValue(buildSession());
  api.studioAgents.mockResolvedValue([]);
});

async function getCommitButton() {
  return waitFor(() => screen.getByRole("button", { name: /create .* items across/i }), {
    timeout: 10_000,
  });
}

describe("Group I — Integration: Finalize Flow", () => {
  it("I2: shows loading state while finalization is in progress", async () => {
    const user = userEvent.setup();
    let resolveCommit: (value: typeof FINALIZE_SUCCESS_RESPONSE) => void;
    api.commitTicketStudioSession.mockImplementationOnce(
      () => new Promise((resolve) => { resolveCommit = resolve; }),
    );
    renderStudioPanel();

    const commitButton = await getCommitButton();
    await user.click(commitButton);

    // Two progress regions now, both wanted: the plan review surface's own
    // in-flight line (UI-STATE-INFLIGHT) and the finalization confirmation's.
    expect(screen.getAllByRole("status", { hidden: true }).length).toBeGreaterThan(0);
    expect(
      screen.queryByRole("button", { name: /create .* items across/i }),
    ).not.toBeInTheDocument();
    expect(api.commitTicketStudioSession.mock.calls).toEqual([[SESSION_ID]]);

    resolveCommit!(FINALIZE_SUCCESS_RESPONSE);
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /hierarchy.*created/i })).toBeInTheDocument();
    });
  });

  it("I3: commit button is removed once finalization succeeds (no double submission)", async () => {
    const user = userEvent.setup();
    api.commitTicketStudioSession.mockResolvedValueOnce(FINALIZE_SUCCESS_RESPONSE);
    renderStudioPanel();

    const commitButton = await getCommitButton();
    await user.click(commitButton);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /hierarchy.*created/i })).toBeInTheDocument();
    });

    expect(screen.queryByRole("button", { name: /create.*ticket/i })).not.toBeInTheDocument();
    expect(api.commitTicketStudioSession).toHaveBeenCalledTimes(1);
  });
});

describe("Group II — Success Display & Navigation", () => {
  it("II2: displays total count of items created", async () => {
    const user = userEvent.setup();
    api.commitTicketStudioSession.mockResolvedValueOnce(FINALIZE_SUCCESS_RESPONSE);
    renderStudioPanel();

    const commitButton = await getCommitButton();
    await user.click(commitButton);

    await waitFor(() => {
      expect(screen.getByText("3")).toBeInTheDocument();
    });
  });

  it("II4: navigate button navigates using the root ticket ID from the response", async () => {
    const user = userEvent.setup();
    api.commitTicketStudioSession.mockResolvedValueOnce(FINALIZE_SUCCESS_RESPONSE);
    renderStudioPanel();

    const commitButton = await getCommitButton();
    await user.click(commitButton);

    const navButton = await waitFor(() => screen.getByRole("button", { name: /view.*hierarchy/i }));
    await user.click(navButton);

    expect(mockNavigate).toHaveBeenCalledWith("/tickets/uuid-root/timeline");
  });

  it("II5: user can close the confirmation", async () => {
    const user = userEvent.setup();
    api.commitTicketStudioSession.mockResolvedValueOnce(FINALIZE_SUCCESS_RESPONSE);
    renderStudioPanel();

    const commitButton = await getCommitButton();
    await user.click(commitButton);

    const closeButton = await waitFor(() => screen.getByRole("button", { name: /close/i }));
    await user.click(closeButton);

    await waitFor(() => {
      expect(screen.queryByRole("heading", { name: /hierarchy.*created/i })).not.toBeInTheDocument();
    });
  });
});

describe("Group III — Error Handling", () => {
  it("III1: displays error message when finalization fails", async () => {
    const user = userEvent.setup();
    api.commitTicketStudioSession.mockRejectedValueOnce(
      new Error("Duplicate external_id: 'fin-test-m1' already exists"),
    );
    renderStudioPanel();

    const commitButton = await getCommitButton();
    await user.click(commitButton);

    await waitFor(() => {
      expect(screen.getByText(/duplicate/i)).toBeInTheDocument();
    });
  });

  it("III3: allows user to retry finalization after error via close then commit again", async () => {
    const user = userEvent.setup();
    api.commitTicketStudioSession.mockRejectedValueOnce(new Error("Network error"));
    renderStudioPanel();

    let commitButton = await getCommitButton();
    await user.click(commitButton);

    await waitFor(() => {
      expect(screen.getByText(/network/i)).toBeInTheDocument();
    });

    const closeButton = screen.getByRole("button", { name: /close/i });
    await user.click(closeButton);

    api.commitTicketStudioSession.mockResolvedValueOnce(FINALIZE_SUCCESS_RESPONSE);
    commitButton = await getCommitButton();
    await user.click(commitButton);

    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /hierarchy.*created/i })).toBeInTheDocument();
    });
  });
});
