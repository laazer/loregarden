/**
 * The drawer, scoped to one run.
 *
 * `lg-hive-workplace-900`, requirements **R14-b/c/e** and **R15-a/b**. The
 * Floor's blocked and awaiting rows open the inbox, and an inbox holding 14
 * pending approvals — 9 of them over a week old, the oldest from 2026-10-03
 * (measured 2026-11-27) — is not an action unless it lands on the one the
 * operator just clicked.
 *
 * The scoping is *derived* from the non-persisted `inboxFocusRun`, never
 * written into `inboxCollapsed`, which is persisted: one scoped open must not
 * rewrite the operator's saved folding for good.
 *
 * Written before the field and the focus behaviour exist.
 */

import { QueryClient } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";

import { api, type Approval } from "../../api/client";
import { navigateToTicket } from "../../lib/useAppNavigation";
import { useNotificationStore } from "../../state/notificationStore";
import { useUiStore, type InboxFocusRun } from "../../state/uiStore";
import { renderWithRouter } from "../../test/renderWithRouter";
import { ApprovalInboxPanel } from "../ApprovalInboxPanel";

jest.mock("../../api/client");
jest.mock("../../lib/useAppNavigation", () => ({
  ...jest.requireActual("../../lib/useAppNavigation"),
  navigateToTicket: jest.fn(),
}));

const mockApi = api as jest.Mocked<typeof api>;
const mockNavigate = navigateToTicket as jest.MockedFunction<typeof navigateToTicket>;

function approval(id: string, workspaceSlug: string, ticketId: string): Approval {
  return {
    id,
    title: id,
    level: "medium",
    workspace_slug: workspaceSlug,
    stage_key: "implement",
    stage_name: "Implement",
    impact: "",
    checklist: [],
    route_options: [],
    ticket_id: ticketId,
    ticket_external_id: `lg-${id}`,
    kind: "cli_permission",
    status: "pending",
    run_id: "",
    tool_name: "Bash",
    tool_input_json: "{}",
    cli_adapter: "",
  };
}

const FOCUS: InboxFocusRun = {
  runId: "run-await",
  ticketId: "ticket-blobert",
  workspaceSlug: "blobert",
  agentId: "spec",
  stageKey: "spec",
  ticketTitle: "Something needs a decision",
  status: "awaiting",
};

function renderInbox() {
  return renderWithRouter(<ApprovalInboxPanel />, {
    queryClient: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  useNotificationStore.getState().clear();
  act(() => {
    useUiStore.setState({ inboxOpen: true, inboxCollapsed: [], inboxFocusRun: null });
  });
  mockApi.approvals.mockResolvedValue([
    approval("blob-perm", "blobert", "ticket-blobert"),
    approval("lore-perm", "loregarden", "ticket-loregarden"),
    approval("eden-perm", "lore-eden", "ticket-eden"),
  ]);
});

afterEach(() => {
  act(() => {
    useUiStore.setState({ inboxOpen: false, inboxCollapsed: [], inboxFocusRun: null });
  });
});

describe("with a matching pending approval (R14-b)", () => {
  beforeEach(() => {
    act(() => useUiStore.setState({ inboxFocusRun: FOCUS }));
  });

  it("expands the run's workspace section and collapses the others", async () => {
    renderInbox();
    await screen.findByText("blob-perm");

    expect(screen.getByRole("button", { name: "blobert" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(screen.getByRole("button", { name: "loregarden" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(screen.getByRole("button", { name: "lore-eden" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  });

  it("puts focus inside that approval's card", async () => {
    renderInbox();
    const card = await screen.findByText("blob-perm");

    await waitFor(() => {
      expect(card.closest("article, section, li, div")).toContainElement(
        document.activeElement as HTMLElement,
      );
    });
  });

  it("leaves the persisted folding untouched (R14-e)", async () => {
    renderInbox();
    await screen.findByText("blob-perm");

    expect(useUiStore.getState().inboxCollapsed).toEqual([]);
  });

  it("restores the operator's own folding when the scoping clears (R14-e)", async () => {
    act(() => useUiStore.setState({ inboxCollapsed: ["approvals/lore-eden"] }));
    renderInbox();
    await screen.findByText("blob-perm");

    act(() => useUiStore.setState({ inboxFocusRun: null }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "loregarden" })).toHaveAttribute(
        "aria-expanded",
        "true",
      );
    });
    expect(screen.getByRole("button", { name: "lore-eden" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  });

  it("does not collapse the run's own workspace when the operator had folded it", async () => {
    // Mutation guard: deriving the scoping as "collapsed unless focused" is
    // right; deriving it as "the persisted set plus the others" would leave
    // the one section the operator needs folded shut.
    act(() => useUiStore.setState({ inboxCollapsed: ["approvals/blobert"] }));
    renderInbox();
    await screen.findByText("blob-perm");

    expect(screen.getByRole("button", { name: "blobert" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
  });
});

describe("with no pending approval for the run (R14-c)", () => {
  const ORPHAN: InboxFocusRun = {
    ...FOCUS,
    ticketId: "ticket-with-nothing-waiting",
    status: "blocked",
  };

  beforeEach(() => {
    act(() => useUiStore.setState({ inboxFocusRun: ORPHAN }));
  });

  it("says so, naming the run's agent, stage, ticket and status", async () => {
    renderInbox();

    const sentence = await screen.findByText(/no approval waiting/i);
    expect(sentence.textContent).toContain("spec");
    expect(sentence.textContent).toContain("Something needs a decision");
    expect(sentence.textContent).toContain("blocked");
  });

  it("offers that run's ticket instead", async () => {
    renderInbox();
    await screen.findByText(/no approval waiting/i);

    fireEvent.click(screen.getByRole("button", { name: /open .*ticket|Something needs a decision/i }));

    expect(mockNavigate).toHaveBeenCalledWith("ticket-with-nothing-waiting");
  });

  it("does not claim an unrelated approval is the one", async () => {
    // The defect this kills: falling back to the first card in the list reads
    // as "here is your approval" and resolves somebody else's.
    renderInbox();
    await screen.findByText(/no approval waiting/i);

    expect(document.activeElement?.textContent ?? "").not.toContain("lore-perm");
  });
});

describe("the drawer traps focus and Escape closes it (R15)", () => {
  it("wraps Tab from its last focusable element to its first (R15-a)", async () => {
    renderInbox();
    await screen.findByText("blob-perm");

    const panel = document.querySelector<HTMLElement>(".inbox-panel")!;
    const focusable = [
      ...panel.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), input, select, textarea, [tabindex]:not([tabindex="-1"])',
      ),
    ];
    expect(focusable.length).toBeGreaterThan(1);

    const last = focusable[focusable.length - 1]!;
    last.focus();
    fireEvent.keyDown(last, { key: "Tab" });

    expect(document.activeElement).toBe(focusable[0]);
  });

  it("wraps Shift+Tab from its first focusable element to its last (R15-a)", async () => {
    renderInbox();
    await screen.findByText("blob-perm");

    const panel = document.querySelector<HTMLElement>(".inbox-panel")!;
    const focusable = [
      ...panel.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), input, select, textarea, [tabindex]:not([tabindex="-1"])',
      ),
    ];

    focusable[0]!.focus();
    fireEvent.keyDown(focusable[0]!, { key: "Tab", shiftKey: true });

    expect(document.activeElement).toBe(focusable[focusable.length - 1]);
  });

  it("closes on Escape (R15-b)", async () => {
    renderInbox();
    await screen.findByText("blob-perm");

    fireEvent.keyDown(document, { key: "Escape" });

    expect(useUiStore.getState().inboxOpen).toBe(false);
  });

  it("clears the scoping on close, so the next plain open is unscoped (R14-e)", async () => {
    act(() => useUiStore.setState({ inboxFocusRun: FOCUS }));
    renderInbox();
    await screen.findByText("blob-perm");

    fireEvent.keyDown(document, { key: "Escape" });

    expect(useUiStore.getState().inboxFocusRun).toBeNull();
  });
});

describe("the panel uses the trap hook, above its early return (R15)", () => {
  it("calls useDialogFocusTrap unconditionally", () => {
    // `useDialogDismiss` is already called above `if (!inboxOpen) return null`
    // for exactly this reason: a hook that runs only while the panel is open
    // changes the hook count between renders and React throws.
    const source = require("node:fs").readFileSync(
      require("node:path").join(__dirname, "..", "ApprovalInboxPanel.tsx"),
      "utf8",
    );
    const trap = source.indexOf("useDialogFocusTrap(");
    const earlyReturn = source.indexOf("if (!inboxOpen) return null");

    expect(trap).toBeGreaterThan(-1);
    expect(earlyReturn).toBeGreaterThan(-1);
    expect(trap).toBeLessThan(earlyReturn);
  });
});
