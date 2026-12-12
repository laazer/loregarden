import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useTicketPeekStore } from "../../../state/ticketPeekStore";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { ApiError } from "../../../api/http";
import type { TicketDetail } from "../../../api/client";
import { createQueryClient } from "../../../api/queryClient";
import { useToastStore } from "../../../state/toastStore";
import type { TicketDependencyRef, WaitingOnRef } from "../../../api/types";
import { TicketWaitingOn } from "../TicketWaitingOn";

const orchestrate = jest.fn();

jest.mock("../../../api/client", () => ({
  api: { orchestrate: (...args: unknown[]) => orchestrate(...args) },
}));
function ref(id: string, overrides: Partial<WaitingOnRef> = {}): WaitingOnRef {
  return {
    id,
    external_id: `lg-x-${id}`,
    title: `Ticket ${id}`,
    state: "in_progress",
    reason: "prerequisite",
    blocked_on: null,
    workspace_slug: "loregarden",
    ...overrides,
  };
}

function dep(id: string, overrides: Partial<TicketDependencyRef> = {}): TicketDependencyRef {
  return {
    id,
    external_id: `lg-x-${id}`,
    title: `Ticket ${id}`,
    state: "in_progress",
    work_item_type: "task",
    is_integration_review: false,
    workspace_slug: "loregarden",
    unmet_reason: "not_done",
    landing_target: "",
    overridden: false,
    ...overrides,
  };
}

function ticket(overrides: Partial<TicketDetail> = {}): TicketDetail {
  return {
    id: "t1",
    external_id: "lg-x-1315",
    state: "backlog",
    workspace_slug: "loregarden",
    blocked_on: "tickets",
    activity: "idle",
    waiting_on: [],
    root_blockers: [],
    dependencies: [],
    ...overrides,
  } as TicketDetail;
}

function renderPanel(detail: TicketDetail) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <div role="region" aria-label="panel">
        <TicketWaitingOn ticket={detail} />
      </div>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  orchestrate.mockResolvedValue({ id: "t1" });
});

it("renders nothing for a ticket that waits on nothing", () => {
  renderPanel(ticket({ blocked_on: null }));
  expect(screen.getByRole("region", { name: "panel" })).toBeEmptyDOMElement();
});

it("leads with the root of a deeper chain and names what it holds this through", () => {
  const middle = ref("1314", { blocked_on: "tickets" });
  const root = ref("1237", { state: "blocked", blocked_on: "person" });
  renderPanel(ticket({ waiting_on: [middle], root_blockers: [root], dependencies: [dep("1314")] }));

  const panel = screen.getByRole("region", { name: "panel" });
  expect(panel).toHaveTextContent(/Waiting on\s*lg-x-1237 · needs you\s*through\s*lg-x-1314/);
  fireEvent.click(within(panel).getByRole("button", { name: "lg-x-1237 · needs you" }));
  expect(useTicketPeekStore.getState().peek).toEqual({ ticketId: "1237", tab: undefined });
});

it("names a root that is also a direct prerequisite once, first", () => {
  const root = ref("900", { blocked_on: "person" });
  renderPanel(
    ticket({
      waiting_on: [ref("74", { blocked_on: "tickets" }), root],
      root_blockers: [root],
      dependencies: [dep("74"), dep("900")],
    }),
  );
  const panel = screen.getByRole("region", { name: "panel" });
  expect(within(panel).getAllByRole("button", { name: /lg-x-900/ })).toHaveLength(1);
  expect(panel).not.toHaveTextContent("through");
  expect(within(panel).getAllByRole("button", { name: /^lg-x-/ })[0]).toHaveTextContent("lg-x-900");
});

it("names a prerequisite in another workspace with its workspace", () => {
  renderPanel(ticket({ waiting_on: [ref("9", { workspace_slug: "blobert" })], dependencies: [dep("9")] }));
  expect(screen.getByRole("button", { name: "blobert: lg-x-9" })).toBeInTheDocument();
});

it("says a done prerequisite that never landed is what holds it, and where it must land", () => {
  renderPanel(
    ticket({
      blocked_on: null,
      dependencies: [dep("7", { state: "done", unmet_reason: "not_landed", landing_target: "integration/lg-x-491" })],
    }),
  );
  const panel = screen.getByRole("region", { name: "panel" });
  expect(panel).toHaveTextContent("Not landed");
  expect(panel).toHaveTextContent("is done; its work is not on integration/lg-x-491");
});

it("starts it anyway only after a person confirms, and says what it skips", async () => {
  renderPanel(ticket({ waiting_on: [ref("1314")], dependencies: [dep("1314")] }));

  fireEvent.click(screen.getByRole("button", { name: "Start anyway" }));
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent("It waits on lg-x-1314");
  expect(orchestrate).not.toHaveBeenCalled();

  fireEvent.click(within(dialog).getByRole("button", { name: "Start anyway" }));
  await waitFor(() => expect(orchestrate).toHaveBeenCalledWith("t1", { ignore_prerequisites: true }));
});

it("offers no override while the ticket is running or past every prerequisite", () => {
  renderPanel(ticket({ activity: "running", waiting_on: [ref("1314")], dependencies: [dep("1314")] }));
  expect(screen.queryByRole("button", { name: "Start anyway" })).not.toBeInTheDocument();
});

/**
 * lg-carry-product-826 — the "Not published" row.
 *
 * On the 4 live rows this exists for, `ticket.waiting_on` is empty (`blocked_on`
 * judges prerequisites by state, and a `done` one is met there) and no
 * prerequisite is `not_landed`. So the component's early return fires before
 * the row is ever composed, and the row renders nowhere. These tests pin the
 * widened return through the one shared predicate rather than a third literal.
 */

function unpublished(id: string, overrides: Partial<TicketDependencyRef> = {}): TicketDependencyRef {
  return dep(id, {
    state: "done",
    unmet_reason: "not_on_base",
    landing_target: "blobert:main",
    workspace_slug: "blobert",
    ...overrides,
  });
}

/** The live shape: nothing in `waiting_on`, nothing `not_landed`. */
function liveTicket(deps: TicketDependencyRef[]): TicketDetail {
  return ticket({ blocked_on: null, waiting_on: [], root_blockers: [], dependencies: deps });
}

it("renders the Not published row when nothing else holds the ticket", () => {
  renderPanel(liveTicket([unpublished("186")]));

  const panel = screen.getByRole("region", { name: "panel" });
  expect(panel).toHaveTextContent("Not published");
  expect(panel).toHaveTextContent("lg-x-186 is landed; its work is not on blobert:main yet");
});

it("says 'is landed' and 'yet', which is what tells it apart from Not landed", () => {
  // The two holds have different remedies, so they are not merged into one
  // row: a landing clears with one command, a publish clears itself.
  renderPanel(
    liveTicket([
      unpublished("186"),
      dep("7", { state: "done", unmet_reason: "not_landed", landing_target: "integration/lg-x-491" }),
    ]),
  );

  const panel = screen.getByRole("region", { name: "panel" });
  expect(panel).toHaveTextContent("Not landed");
  expect(panel).toHaveTextContent("lg-x-7 is done; its work is not on integration/lg-x-491");
  expect(panel).toHaveTextContent("lg-x-186 is landed; its work is not on blobert:main yet");
});

it("draws the Not published row as a warning row of its own", () => {
  const { container } = renderPanel(liveTicket([unpublished("186")]));
  const rows = container.querySelectorAll(".attn-row--warn");
  expect(rows).toHaveLength(1);
  expect(rows[0]).toHaveTextContent("Not published");
});

it("opens the prerequisite's chat tab, the only place its publish state is rendered", () => {
  // `TicketPage` mounts `TicketChatView` — hence `TicketDoneCheck`, the only
  // renderer of "Landed on <branch>, not on <base> yet." — solely when
  // view === "chat". The default timeline tab answers nothing the row raised,
  // and a dropped tab still renders a valid page, so it is pinned here.
  renderPanel(liveTicket([unpublished("186")]));

  fireEvent.click(screen.getByRole("button", { name: "lg-x-186" }));

  expect(useTicketPeekStore.getState().peek).toEqual({ ticketId: "186", tab: "chat" });
});

it("leaves the Not landed row's peek on its own default tab", () => {
  // The control: passing "chat" from both rows passes the test above and
  // changes where a not-landed prerequisite opens, which nobody decided.
  renderPanel(
    liveTicket([dep("7", { state: "done", unmet_reason: "not_landed", landing_target: "integration/x" })]),
  );

  fireEvent.click(screen.getByRole("button", { name: "lg-x-7" }));

  expect(useTicketPeekStore.getState().peek).toEqual({ ticketId: "7", tab: undefined });
});

it("renders no row and no placeholder when no prerequisite is held by this reason", () => {
  renderPanel(liveTicket([dep("9", { state: "done", unmet_reason: null })]));
  expect(screen.getByRole("region", { name: "panel" })).toBeEmptyDOMElement();
});

it("renders no row for an unpublished prerequisite a person already started past", () => {
  renderPanel(liveTicket([unpublished("186", { overridden: true })]));
  expect(screen.getByRole("region", { name: "panel" })).toBeEmptyDOMElement();
});

it("offers Start anyway beside the row when it is the only thing holding the ticket", async () => {
  renderPanel(liveTicket([unpublished("186")]));

  fireEvent.click(screen.getByRole("button", { name: "Start anyway" }));
  const dialog = await screen.findByRole("dialog");
  expect(dialog).toHaveTextContent("It waits on lg-x-186");

  fireEvent.click(within(dialog).getByRole("button", { name: "Start anyway" }));
  await waitFor(() => expect(orchestrate).toHaveBeenCalledWith("t1", { ignore_prerequisites: true }));
});

it("reads Starting… and holds the confirm disabled while the start is in flight", async () => {
  let release: (value: unknown) => void = () => {};
  orchestrate.mockReturnValue(new Promise((resolve) => { release = resolve; }));
  renderPanel(liveTicket([unpublished("186")]));

  fireEvent.click(screen.getByRole("button", { name: "Start anyway" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Start anyway" }));

  const pending = await within(dialog).findByRole("button", { name: "Starting…" });
  expect(pending).toBeDisabled();
  expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeEnabled();
  release({ id: "t1" });
});

it("leaves a failed start recoverable: the dialog stays open and the confirm is clickable", async () => {
  orchestrate.mockRejectedValue(new Error("stage is already running"));
  renderPanel(liveTicket([unpublished("186")]));

  fireEvent.click(screen.getByRole("button", { name: "Start anyway" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Start anyway" }));

  // Not closed on failure: closing discards the only place the reason was
  // shown and leaves the operator nowhere to retry from.
  await waitFor(() =>
    expect(within(dialog).getByRole("button", { name: "Start anyway" })).toBeEnabled(),
  );
  expect(screen.getByRole("dialog")).toHaveTextContent("It waits on lg-x-186");
  expect(orchestrate).toHaveBeenCalledTimes(1);
});

it("tells the operator why the start failed, through the app's own error channel", async () => {
  // The test above proves the dialog stays usable; it cannot prove the reason
  // reaches anybody, because `renderPanel`'s hand-built QueryClient has none
  // of the app's error handling on it — the very thing the criterion names as
  // this failure's channel (`meta.errorTitle`, titled "Start past
  // prerequisites"). Rendered here on the real `createQueryClient`, so the
  // mutant that drops the meta — a sticky "Action failed" naming neither the
  // ticket nor the action, on a surface the operator may have navigated away
  // from — is visible.
  useToastStore.getState().clear();
  orchestrate.mockRejectedValue(new ApiError(409, "stage is already running"));
  const client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <TicketWaitingOn ticket={liveTicket([unpublished("186")])} />
    </QueryClientProvider>,
  );

  fireEvent.click(screen.getByRole("button", { name: "Start anyway" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Start anyway" }));

  await waitFor(() => expect(useToastStore.getState().toasts).toHaveLength(1));
  const [toast] = useToastStore.getState().toasts;
  expect(toast.title).toBe("Start past prerequisites failed");
  expect(toast.message).toContain("stage is already running");
});

it("reaches every control of the row from the keyboard", () => {
  renderPanel(liveTicket([unpublished("186"), unpublished("190", { external_id: "lg-x-190" })]));

  const panel = screen.getByRole("region", { name: "panel" });
  const buttons = within(panel).getAllByRole("button");
  // Real buttons in document order: each prerequisite, then the override.
  expect(buttons.map((button) => button.textContent)).toEqual([
    "lg-x-186",
    "lg-x-190",
    "Start anyway",
  ]);
  for (const button of buttons) expect(button).not.toHaveAttribute("tabindex", "-1");
});
