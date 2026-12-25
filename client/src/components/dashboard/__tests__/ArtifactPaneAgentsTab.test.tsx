/**
 * `HiveAgentMap` re-homes as the `agents` artifact tab.
 *
 * `lg-hive-workplace-900`, requirements **R28-b** and **R28-c**. The per-ticket
 * Hive tab hosted two unrelated things: the stage-fed office floor (which the
 * Machine Floor replaces, fed from live runs) and `HiveAgentMap`, which is a
 * genuinely per-ticket model — that ticket's own tool-call ledger. The second
 * keeps a home, and a bookmarked `?tab=hive` redirects to it rather than 404ing.
 *
 * Written before the tab exists.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { api, type TicketDetail } from "../../../api/client";
import { canonicalArtifactTab } from "../../../lib/appNavigation";
import { ArtifactPaneBody } from "../ArtifactPaneBody";

jest.mock("../../../api/client");

const mockApi = api as jest.Mocked<typeof api>;
const ticket = { id: "t1", workspace_slug: "loregarden" } as TicketDetail;

function renderTab(tab: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ArtifactPaneBody
          artifactTab={tab as never}
          ticket={ticket}
          hasActiveRun={false}
          pendingApprovals={0}
          childTickets={[]}
          selectedId={ticket.id}
          activeWorkspaceSlug="loregarden"
          isOpeningPr={false}
          isCommittingPush={false}
          onOpenRunLog={() => {}}
          onOpenTicket={() => {}}
          onOpenEditorFile={() => {}}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.ticketLedger.mockResolvedValue({
    visits: [],
    total_runs: 0,
    reworked_stages: [],
    total_seconds: 0,
  });
});

describe("the agents tab (R28-c)", () => {
  it("renders the per-ticket agent map", async () => {
    const { container } = renderTab("agents");

    expect(await screen.findByText(/No agent has run on this ticket yet/i)).toBeInTheDocument();
    expect(container.querySelector(".hive-map, .hive-map__notice")).not.toBeNull();
  });

  it("does not render the office floor", () => {
    // The Floor is machine-wide: filtering live runs to one ticket yields at
    // most one character and almost always zero.
    const { container } = renderTab("agents");

    expect(container.querySelector(".hive-css")).toBeNull();
    expect(container.querySelector('[data-testid="machine-floor"]')).toBeNull();
  });
});

describe("a bookmarked ?tab=hive (R28-b)", () => {
  it("resolves to the agents tab", () => {
    expect(canonicalArtifactTab("hive")).toBe("agents");
  });

  it("renders the agent map through that redirect", async () => {
    renderTab(canonicalArtifactTab("hive")!);

    expect(await screen.findByText(/No agent has run on this ticket yet/i)).toBeInTheDocument();
  });
});
