/**
 * R12 / AC12: the state and the age render in the SAME component as the title,
 * on every one of the three views that render a derived artifact.
 *
 * "A staleness badge the user must navigate to is a badge nobody sees" — which
 * is defect 6 of the surveyed reference, where the published site rendered
 * neither the anchor date nor the hash list. Design decisions D1-D3 and D11 in
 * artifact e4e79202-e8be-427a-a1aa-2e427a3c8e06 (lg-code-knowledge-1189).
 *
 * One file for the three mount points on purpose: the criterion is that it is
 * ONE component in three places, and three separate files is where the fourth
 * surface quietly renders a freshness word of its own.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { api } from "../../api/client";
import type { TicketDetail } from "../../api/client";
import type { DocumentFreshness, TicketArtifactItem } from "../../api/types";
import { stageFanoutApi } from "../../lib/stageFanoutApi";
import { useReaderStore } from "../../state/readerStore";
import { TicketOutputs } from "../dashboard/TicketOutputs";
import { TicketTimeline } from "../dashboard/TicketTimeline";
import { ReaderHost } from "../reader/ReaderHost";

jest.mock("../../api/client");
jest.mock("../../lib/stageFanoutApi");
jest.mock("../../lib/useAppNavigation", () => ({
  ...jest.requireActual("../../lib/useAppNavigation"),
  navigateToTicketTab: jest.fn(),
}));

const mockApi = api as jest.Mocked<typeof api>;

const DRIFTED: DocumentFreshness = {
  state: "drifted",
  anchored_at: "2026-12-10T00:00:00Z",
  anchor_count: 7,
  drifts: [{ path: "server/pkg/config.py", drift: "changed" }],
  foreign_citations: [],
  reason: "server/pkg/config.py changed",
};

const UNANCHORED: DocumentFreshness = {
  state: "unanchored",
  anchored_at: null,
  anchor_count: 0,
  drifts: [],
  foreign_citations: [],
  reason: "",
};

function artifact(overrides: Partial<TicketArtifactItem> = {}): TicketArtifactItem {
  return {
    id: "a1",
    kind: "finding",
    title: "Prior art — widget rendering",
    run_id: null,
    stage_key: null,
    system: false,
    evidence_kind: "",
    commit_sha: "",
    created_at: "2026-12-10T10:05:00",
    content_bytes: 7252,
    content: { format: "markdown", body: "# Widget rendering" },
    ...overrides,
  };
}

function queryClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

beforeEach(() => jest.clearAllMocks());
afterEach(() => act(() => useReaderStore.getState().close()));

async function renderOutputs(items: TicketArtifactItem[]) {
  mockApi.ticketArtifacts.mockResolvedValue({ items, total: items.length });
  mockApi.ticketLedger.mockResolvedValue({
    visits: [],
    total_runs: 0,
    reworked_stages: [],
    total_seconds: 0,
  });
  render(
    <QueryClientProvider client={queryClient()}>
      <TicketOutputs ticketId="t1" isActive={false} />
    </QueryClientProvider>,
  );
  return screen.findByText("Prior art — widget rendering");
}

// ==========================================================================
// Mount point 1 — the Outputs table's Title cell
// ==========================================================================

describe("TicketOutputs", () => {
  it("renders the chip inside the title cell, beside the title it qualifies", async () => {
    /**
     * D3. Inline in the Title cell, not a sixth sortable `Freshness` column:
     * the feed is p90 115 rows and max 525, while documents are p90 1 per
     * ticket, so a column is blank on about 99% of rows. `KindTag` and
     * `VerdictPill` already set the inline precedent in that same row.
     */
    await renderOutputs([artifact({ freshness: DRIFTED })]);

    const cell = document.querySelector("td.out-col-title") as HTMLElement;
    expect(within(cell).getByText("Prior art — widget rendering")).toBeInTheDocument();
    const chip = cell.querySelector(".status-chip");
    expect(chip).not.toBeNull();
    expect(chip!.textContent).toMatch(/^Drifted ·/);
  });

  it("adds no Freshness column to the table", async () => {
    /** D3, the rejected option. A column would also push the chip away from the
     * title it qualifies, which is what AC12's "same component" forbids. */
    await renderOutputs([artifact({ freshness: DRIFTED })]);

    expect(
      screen.queryByRole("columnheader", { name: /freshness/i }),
    ).not.toBeInTheDocument();
  });

  it("marks no chip on a row that is not a document", async () => {
    /**
     * BREAK: the chip belongs on documents. A run log has no anchor set and
     * nothing to be stale about; rendering `Not anchored` on 115 artifact rows
     * per ticket is defect 6's own failure mode — a mark that means nothing.
     */
    await renderOutputs([
      artifact({ freshness: DRIFTED }),
      artifact({ id: "a2", kind: "log", title: "Run run_822ad9", run_id: "r1", freshness: undefined }),
    ]);

    const rows = Array.from(document.querySelectorAll("tbody tr"));
    const logRow = rows.find((row) => row.textContent?.includes("Run run_822ad9"))!;
    expect(logRow.querySelector(".status-chip")).toBeNull();
  });

  it("renders UNANCHORED without raising a toast or a header count", async () => {
    /** D5: it is 1,930 of 1,930 documents on day one. The quiet state. */
    await renderOutputs([artifact({ freshness: UNANCHORED })]);

    const cell = document.querySelector("td.out-col-title") as HTMLElement;
    expect(cell.querySelector(".status-chip")).toHaveAttribute("data-tone", "idle");
    expect(screen.queryByRole("status", { name: /anchor/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/1 unanchored/i)).not.toBeInTheDocument();
  });

  it("issues no request of its own to learn a document's freshness", async () => {
    /**
     * AC12's no-network criterion, and the lg-code-knowledge-1149 precedent
     * ("freshness rides in the answer"). BREAK: a per-chip query over a 525-row
     * feed is the design failing, and it passes every rendering test above.
     */
    await renderOutputs([
      artifact({ freshness: DRIFTED }),
      artifact({ id: "a2", title: "Prior art — the provider", freshness: UNANCHORED }),
    ]);

    const fetchers = Object.entries(mockApi).filter(
      ([name]) => /anchor|fresh/i.test(name),
    );
    for (const [, fn] of fetchers) {
      expect(fn as jest.Mock).not.toHaveBeenCalled();
    }
    // The row read is the ONLY read: freshness arrived on it.
    expect(mockApi.ticketArtifacts).toHaveBeenCalled();
  });
});

// ==========================================================================
// Mount point 2 — the reader header
// ==========================================================================

describe("ReaderHost", () => {
  function openDocument(freshness: DocumentFreshness | undefined) {
    render(
      <QueryClientProvider client={queryClient()}>
        <ReaderHost />
      </QueryClientProvider>,
    );
    act(() =>
      useReaderStore.getState().open({
        id: "a1",
        title: "Prior art — widget rendering",
        subtitle: "finding · 2026-12-10",
        content: "# Widget rendering\n\nThe provider in `pkg/config.py` matters.",
        freshness,
      }),
    );
  }

  it("renders the chip in the header, in the same heading as the title", () => {
    /** D2: beside the existing reader-badge, with the anchored-at in the subtitle. */
    openDocument(DRIFTED);

    const heading = document.querySelector(".reader-heading") as HTMLElement;
    expect(within(heading).getByText("Prior art — widget rendering")).toBeInTheDocument();
    expect(heading.querySelector(".status-chip")!.textContent).toMatch(/^Drifted ·/);
  });

  it("does not reuse ReaderBadge for the state", () => {
    /**
     * The ui-design stage's trap 1: `ReaderBadge`'s three tones (good/bad/warn)
     * cannot carry five states without folding two together, which AC10 forbids,
     * and it is a second status vocabulary beside StatusTone's six.
     */
    openDocument(DRIFTED);

    const badges = Array.from(document.querySelectorAll('[class*="reader-badge"]'));
    expect(badges.filter((badge) => /Drifted|Fresh|anchor/i.test(badge.textContent ?? ""))).toEqual(
      [],
    );
  });

  it("still serves the body of a non-FRESH document to the person reading it", () => {
    /**
     * D11, X5, and the asymmetry the whole design turns on: the operator is the
     * ONLY party who can re-anchor. Refusing them the body makes 1,930 documents
     * unreadable and therefore unfixable on the morning this lands. Only the
     * AGENT read path refuses (AC7).
     *
     * BREAK: wiring the refusal into `ticket_documents.document_body` rather than
     * its agent-facing callers passes every server-side read-path test and empties
     * this pane.
     */
    openDocument(DRIFTED);

    expect(screen.getByRole("dialog")).toHaveTextContent("The provider in");
  });

  it("offers the per-document re-anchor and nothing broader", () => {
    /** D7 and AC9: one document per invocation, no multi-select, no shortcut
     * that would amount to one. */
    openDocument(DRIFTED);

    expect(screen.getByRole("button", { name: /Re-anchor…/ })).toBeInTheDocument();
    for (const label of [/all drifted/i, /re-anchor all/i, /select all/i]) {
      expect(screen.queryByRole("button", { name: label })).not.toBeInTheDocument();
    }
  });
});

// ==========================================================================
// Mount point 3 — the plan review's document table
// ==========================================================================

describe("TicketPlanReview document table", () => {
  it("renders the chip inside plan-review-doc-title", async () => {
    /** D2, the third and last surface a person meets a document on. */
    const { TicketPlanReview } = await import("../chat/plan/TicketPlanReview");

    render(
      <TicketPlanReview
        items={[]}
        documents={[
          {
            ref: "d1",
            ticket_ref: "lg-code-knowledge-1189",
            title: "Prior art — widget rendering",
            kind: "finding",
            summary: "the anchoring mechanism",
            freshness: DRIFTED,
          },
        ]}
        planWorkspaces={[]}
        commitState="idle"
        ledger={null}
        onToggleInclude={jest.fn()}
        onOpenItem={jest.fn()}
        onCommit={jest.fn()}
      />,
    );

    const cell = document.querySelector("td.plan-review-doc-title") as HTMLElement;
    expect(within(cell).getByText("Prior art — widget rendering")).toBeInTheDocument();
    expect(cell.querySelector(".status-chip")!.textContent).toMatch(/^Drifted ·/);
  });
});

// ==========================================================================
// Mount point 4 — the stage timeline's output row
// ==========================================================================

describe("TicketTimeline output row", () => {
  /**
   * The SAME feed, the SAME `openOutput`, the SAME document — rendered as a row
   * in the stage timeline, which is the artifact view a person lands on first.
   * AC12 says every view that renders a derived artifact renders its state in
   * the same component as the title; this one renders the title and no state,
   * so the only way to learn it is to open the reader — "a staleness badge the
   * user must navigate to is a badge nobody sees", exactly.
   */
  async function renderTimelineWith(freshness: DocumentFreshness) {
    const attempt = {
      run_id: "g1",
      run_code: "run_a",
      agent_id: "gatekeeper",
      skill_name: "",
      status: "succeeded",
      started_at: "2026-09-20T10:50:00+00:00",
      finished_at: "2026-09-20T10:52:00+00:00",
      duration_seconds: 120,
      error_tail: "",
    };
    mockApi.ticketLedger.mockResolvedValue({
      visits: [
        {
          stage_key: "gate",
          visit_number: 1,
          status: "succeeded",
          is_parallel: false,
          attempts: [attempt],
        },
      ],
      total_runs: 1,
      reworked_stages: [],
      total_seconds: 120,
      capacity_wait: null,
    });
    mockApi.ticketHistory.mockResolvedValue([]);
    (stageFanoutApi.list as jest.Mock).mockResolvedValue({ groups: [], open_group_id: null });
    mockApi.ticketArtifacts.mockResolvedValue({
      items: [artifact({ created_at: "2026-09-20T10:51:00", freshness })],
      total: 1,
    });
    const detail = {
      id: "t1",
      stages: [{ key: "gate", name: "Quality Gate" }],
      blocking_issues: "",
      artifacts: {},
    } as unknown as TicketDetail;
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient()}>
          <TicketTimeline
            ticket={detail}
            isActive={false}
            pendingApprovals={0}
            childTickets={[]}
            onOpenRunLog={jest.fn()}
            onOpenTicket={jest.fn()}
          />
        </QueryClientProvider>
      </MemoryRouter>,
    );
    // The newest visit is expanded by default, so the document's row is on
    // screen the moment the pane loads — which is the point: this is the view a
    // person lands on.
    await screen.findByText(/1 output/);
    return screen.findByRole("button", { name: /Prior art — widget rendering/ });
  }

  it("renders the chip in the same row as the document title", async () => {
    const row = await renderTimelineWith(DRIFTED);

    expect(within(row).getByText("Prior art — widget rendering")).toBeInTheDocument();
    const chip = row.querySelector(".status-chip");
    expect(chip).not.toBeNull();
    expect(chip!.textContent).toMatch(/^Drifted ·/);
  });

  it("renders UNANCHORED quietly on the timeline row too", async () => {
    const row = await renderTimelineWith(UNANCHORED);

    expect(row.querySelector(".status-chip")).toHaveAttribute("data-tone", "idle");
  });
});

// ==========================================================================
// The criterion itself: ONE component
// ==========================================================================

describe("one component, three views", () => {
  it("is the only place any of the three surfaces spells a freshness word", async () => {
    /**
     * AC12 literally: the state and the age render in the SAME component
     * everywhere. BREAK: three surfaces each rendering their own `<span>Drifted</span>`
     * pass every mount-point test above and drift apart on the next change —
     * which is how `statusTone.ts` came to exist in the first place.
     */
    const fs = await import("fs");
    const path = await import("path");
    const root = path.resolve(__dirname, "..");
    const surfaces = [
      "dashboard/TicketOutputs.tsx",
      "dashboard/outputParts.tsx",
      "reader/ReaderHost.tsx",
      "chat/plan/TicketPlanReview.tsx",
      "dashboard/TicketTimeline.tsx",
    ];

    for (const relative of surfaces) {
      const source = fs.readFileSync(path.join(root, relative), "utf8");
      for (const word of ["Not anchored", "Source gone", "Cannot check", "Drifted"]) {
        expect(source).not.toContain(`>${word}`);
        expect(source).not.toContain(`"${word}"`);
      }
    }
  });
});
