import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useTicketPeekStore } from "../../state/ticketPeekStore";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import type { TicketDetail } from "../../api/client";
import type { MonitorFinding } from "../../api/types";
import { formatLocalTimestamp, formatRelativeAge } from "../../lib/timestamps";
import { navigateToTicketTab } from "../../lib/useAppNavigation";
import { useReaderStore } from "../../state/readerStore";
import { TicketAttention } from "../TicketAttention";

const monitorFindings = jest.fn();

jest.mock("../../api/client", () => ({
  api: { monitorFindings: (ticketId: string) => monitorFindings(ticketId) },
}));
jest.mock("../../lib/useAppNavigation", () => ({
  ...jest.requireActual("../../lib/useAppNavigation"),
  navigateToTicketTab: jest.fn(),
}));

/** Far enough in the past that formatRelativeAge is day-stable across a test. */
const FIRST_SEEN = "2026-09-09T00:33:19Z";

function finding(overrides: Partial<MonitorFinding> = {}): MonitorFinding {
  return {
    condition: "stage_thrash",
    ticket_id: "t1",
    stage_key: "implement",
    summary: "Stage 'implement' ran 9 times in one orchestration run (baseline 1.56).",
    evidence: { attempts: "9" },
    occurrences: 1,
    first_seen: null,
    last_seen: null,
    ticket_title: "",
    ticket_external_id: "",
    ticket_state: "in_progress",
    workspace_slug: "",
    ...overrides,
  };
}

function ticket(overrides: Partial<TicketDetail> = {}): TicketDetail {
  return { id: "t1", state: "in_progress", blocking_issues: "", block_kind: null, ...overrides } as TicketDetail;
}

function renderStrip(detail = ticket(), hasRunErrors = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <TicketAttention ticket={detail} hasRunErrors={hasRunErrors} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  monitorFindings.mockResolvedValue([]);
  useReaderStore.getState().close();
});

describe("the block", () => {
  it("is one line, labelled by what it is, with the way to the detail", async () => {
    renderStrip(ticket({ state: "blocked", block_kind: "harness", blocking_issues: "Weekly usage limit reached." }));

    const strip = await screen.findByRole("region", { name: "Needs attention" });
    expect(strip).toHaveTextContent("Blocked · harness");
    expect(strip).toHaveTextContent("Weekly usage limit reached.");
    // The whole text is on screen, so there is nothing more to read.
    expect(within(strip).queryByRole("button", { name: "Read" })).not.toBeInTheDocument();

    fireEvent.click(within(strip).getByRole("button", { name: "Timeline" }));
    expect(navigateToTicketTab).toHaveBeenCalledWith("t1", "timeline");
  });

  it("labels reviewer feedback on an in-progress ticket as rework, not a block", async () => {
    renderStrip(ticket({ blocking_issues: "Missing tests for the rollback path." }));

    expect(await screen.findByRole("region", { name: "Needs attention" })).toHaveTextContent(/^Rework/);
  });

  it("shows the first line of a long block and opens the rest in the reader", async () => {
    const text = "## Gate failed\n\nruff: 3 errors\npytest: 2 failed";
    renderStrip(ticket({ state: "blocked", blocking_issues: text }));

    const strip = await screen.findByRole("region", { name: "Needs attention" });
    expect(strip).toHaveTextContent("Gate failed");
    expect(strip).not.toHaveTextContent("pytest: 2 failed");

    fireEvent.click(within(strip).getByRole("button", { name: "Read" }));
    expect(useReaderStore.getState().document).toEqual({ title: "Blocked", content: text });
  });

  it("says a run failed when there is no block text, rather than nothing", async () => {
    renderStrip(ticket(), true);

    expect(await screen.findByRole("region", { name: "Needs attention" })).toHaveTextContent("Run failed");
  });

  it("leaves the block and the failed run to the page when it already shows them in full", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <TicketAttention
          ticket={ticket({ state: "blocked", block_kind: "harness", blocking_issues: "Weekly usage limit reached." })}
          hasRunErrors
          failureShown
        />
      </QueryClientProvider>,
    );

    await waitFor(() => expect(monitorFindings).toHaveBeenCalled());
    expect(screen.queryByRole("region", { name: "Needs attention" })).not.toBeInTheDocument();
  });
});

describe("every fallback provider unavailable", () => {
  it("parked: names the earliest reset in the reader's own date and time", async () => {
    const block =
      "Every provider is unavailable — waiting until 2026-12-07T14:20:00Z. Stage 'implement' could not move to another provider:\n- Codex CLI: out of quota, until 2026-12-07T14:20:00Z";
    renderStrip(ticket({ state: "blocked", blocking_issues: block }));

    const local = formatLocalTimestamp("2026-12-07T14:20:00Z");
    expect(await screen.findByText(`Every provider is unavailable — waiting until ${local}. Stage 'implement' could not move to another provider:`)).toBeInTheDocument();
    expect(screen.queryByText(/2026-12-07T14:20:00Z/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Timeline" })).toBeInTheDocument();
  });

  it("blocked: names each provider and why on one line, the detail one Read away", async () => {
    const block =
      "Every provider is unavailable — Codex CLI out of quota, Claude Code not signed in. Stage 'implement' could not move to another provider:\n- Codex CLI: out of quota, until someone clears it\n- Claude Code: not signed in, until someone clears it";
    renderStrip(ticket({ state: "blocked", blocking_issues: block }));

    expect(
      await screen.findByText(/^Every provider is unavailable — Codex CLI out of quota, Claude Code not signed in\./),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Read" }));
    expect(String(useReaderStore.getState().document?.content)).toContain("Claude Code: not signed in, until someone clears it");
  });
});

describe("the monitor's findings", () => {
  it("fold into one line of short labels until opened", async () => {
    monitorFindings.mockResolvedValue([
      finding(),
      finding({ condition: "stalled_run", stage_key: "plan", summary: "Run has been RUNNING for 0.4h." }),
    ]);
    renderStrip();

    const toggle = await screen.findByRole("button", { name: /Monitor · 2/ });
    expect(toggle).toHaveTextContent("stage thrash · implement, stalled run · plan");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText(/ran 9 times/)).not.toBeInTheDocument();

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/ran 9 times in one orchestration run/)).toBeInTheDocument();
    expect(screen.getByText(/RUNNING for 0.4h/)).toBeInTheDocument();
  });

  it("dates a finding by first-seen age and never shows the sweep-tick count", async () => {
    // `occurrences` counts reconcile sweeps — five figures live — and reads as thrash.
    monitorFindings.mockResolvedValue([finding({ occurrences: 5989, first_seen: FIRST_SEEN })]);
    renderStrip();

    fireEvent.click(await screen.findByRole("button", { name: /Monitor · 1/ }));
    expect(screen.getByText(`first seen ${formatRelativeAge(FIRST_SEEN)}`, { exact: false })).toBeInTheDocument();
    expect(screen.queryByText(/5989/)).not.toBeInTheDocument();
  });

  it("omits the age when first_seen is absent", async () => {
    monitorFindings.mockResolvedValue([finding({ first_seen: null })]);
    renderStrip();

    fireEvent.click(await screen.findByRole("button", { name: /Monitor · 1/ }));
    expect(screen.queryByText(/first seen/)).not.toBeInTheDocument();
  });
});

describe("when nothing needs attention", () => {
  it("renders nothing", async () => {
    const { container } = renderStrip();

    await waitFor(() => expect(monitorFindings).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it("stays quiet while findings load or when the monitor endpoint fails", async () => {
    monitorFindings.mockRejectedValue(new Error("monitor endpoint is down"));
    const { container } = renderStrip();

    await waitFor(() => expect(monitorFindings).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});

describe("waiting on other tickets", () => {
  it("names the blockers as links on a parent with nothing of its own to fix", async () => {
    renderStrip(
      ticket({
        state: "blocked",
        block_kind: "tickets",
        blocked_on: "tickets",
        waiting_on: [
          { id: "c1", external_id: "lg-x-22", title: "Pick a schema", state: "blocked", reason: "blocked_child", blocked_on: "person" },
          { id: "c2", external_id: "lg-x-23", title: "Retry the build", state: "blocked", reason: "blocked_child", blocked_on: "agent" },
        ],
      }),
    );

    const strip = await screen.findByRole("region", { name: "Needs attention" });
    expect(strip).toHaveTextContent("Waiting on");
    fireEvent.click(within(strip).getByRole("button", { name: "lg-x-22 · needs you" }));
    expect(useTicketPeekStore.getState().peek).toEqual({ ticketId: "c1", tab: undefined });
    expect(within(strip).getByRole("button", { name: "lg-x-23" })).toBeInTheDocument();
  });

  it("names the first three and keeps the rest one disclosure away", async () => {
    const refs = Array.from({ length: 7 }, (_, i) => ({
      id: `p${i}`,
      external_id: `lg-p-${i}`,
      title: `Prereq ${i}`,
      state: "in_progress" as const,
      reason: "prerequisite" as const,
      blocked_on: null,
    }));
    renderStrip(ticket({ state: "backlog", blocked_on: "tickets", waiting_on: refs }));

    const strip = await screen.findByRole("region", { name: "Needs attention" });
    expect(within(strip).getAllByRole("button", { name: /^lg-p-/ })).toHaveLength(3);
    const more = within(strip).getByRole("button", { name: "+4 more" });
    expect(more).toHaveAttribute("aria-expanded", "false");

    fireEvent.click(more);
    expect(within(strip).getAllByRole("button", { name: /^lg-p-/ })).toHaveLength(7);
    expect(within(strip).getByRole("button", { name: "fewer" })).toHaveAttribute("aria-expanded", "true");
  });
});

describe("a done ticket whose work is not on the base", () => {
  const notOnBase = {
    state: "landed_not_on_base" as const,
    base: "main",
    branch: "integration/lg-run-durability-314",
    on_base_sha: "",
    root_id: "root-314",
    root_ref: "lg-run-durability-314",
    publish_card_id: "",
    publish_failure: "",
    landing_repair: "",
  };

  it("says so and leads to the pull request", async () => {
    renderStrip(ticket({ state: "done", delivery: notOnBase }));

    const row = await screen.findByText("Not on main");
    const strip = within(row.closest(".attn-row") as HTMLElement);
    expect(strip.getByText(/integration\/lg-run-durability-314/)).toBeInTheDocument();
    fireEvent.click(strip.getByRole("button", { name: "Pull request" }));
    expect(navigateToTicketTab).toHaveBeenCalledWith("t1", "pr");
  });

  it("says what loregarden is doing about a failed landing it has not carded", async () => {
    const landing_repair = "The last publish failed; an agent repairs the branch now.\n\ntests failed";
    renderStrip(ticket({ state: "done", delivery: { ...notOnBase, landing_repair } }));

    const text = await screen.findByText(
      "lg-run-durability-314: The last publish failed; an agent repairs the branch now.",
    );
    expect(text).toHaveAttribute("title", landing_repair);
    expect(screen.queryByRole("button", { name: "Publish card" })).not.toBeInTheDocument();
  });

  it("leads to the root's publish card when the publish failed", async () => {
    renderStrip(
      ticket({
        state: "done",
        delivery: {
          ...notOnBase,
          publish_card_id: "card-1",
          publish_failure: "`integration/x` was not pushed, so the work is not on its way.\n\npush denied",
        },
      }),
    );

    const row = await screen.findByText("Not on main");
    const strip = within(row.closest(".attn-row") as HTMLElement);
    expect(strip.getByText(/publish failed: integration\/x was not pushed/)).toBeInTheDocument();
    fireEvent.click(strip.getByRole("button", { name: "Publish card" }));
    expect(navigateToTicketTab).toHaveBeenCalledWith("root-314", "approvals");
  });

  it("stays quiet once the base holds the work, and before the ticket is done", async () => {
    const { container, rerender } = renderStrip(
      ticket({ state: "done", delivery: { ...notOnBase, state: "on_base", on_base_sha: "abc" } }),
    );
    await waitFor(() => expect(monitorFindings).toHaveBeenCalled());
    expect(container.querySelector(".attn")).toBeNull();

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    rerender(
      <QueryClientProvider client={client}>
        <TicketAttention ticket={ticket({ state: "in_progress", delivery: notOnBase })} hasRunErrors={false} />
      </QueryClientProvider>,
    );
    expect(screen.queryByText("Not on main")).toBeNull();
  });
});

/**
 * lg-carry-product-826 — the attention section opens for a prerequisite that
 * is landed but not published.
 *
 * `waiting` was a literal comparison against `"not_landed"`, and `waiting_on`
 * is empty on exactly the live rows this ticket is about, so without the
 * shared `holdsDespiteState` predicate the whole strip returns null and the
 * "Not published" row renders nowhere at all.
 */
describe("a prerequisite that is landed but not published", () => {
  function held(unmet_reason: "not_landed" | "not_on_base" | "not_done") {
    return ticket({
      waiting_on: [],
      root_blockers: [],
      dependencies: [
        {
          id: "p1",
          external_id: "blob-sprite-studio-186",
          title: "Sprite studio",
          state: "done",
          work_item_type: "task",
          is_integration_review: false,
          workspace_slug: "blobert",
          unmet_reason,
          landing_target: "blobert:main",
          overridden: false,
        },
      ],
    });
  }

  it("opens the section with nothing in waiting_on", async () => {
    renderStrip(held("not_on_base"));
    expect(await screen.findByRole("region", { name: "Needs attention" })).toBeInTheDocument();
  });

  it("still opens it for a prerequisite that never landed", async () => {
    renderStrip(held("not_landed"));
    expect(await screen.findByRole("region", { name: "Needs attention" })).toBeInTheDocument();
  });

  it("does not open it for one a person already started past", () => {
    const detail = held("not_on_base");
    detail.dependencies![0].overridden = true;
    renderStrip(detail);
    expect(screen.queryByRole("region", { name: "Needs attention" })).not.toBeInTheDocument();
  });

  it("does not open it on not_done alone, which waiting_on already carries", () => {
    // Widening the predicate to "any unmet reason" passes the first test and
    // opens the section twice over for every ordinary wait.
    renderStrip(held("not_done"));
    expect(screen.queryByRole("region", { name: "Needs attention" })).not.toBeInTheDocument();
  });
});
