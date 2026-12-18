import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { api } from "../../../../api/client";
import { ApiError } from "../../../../api/http";
import { ticketPlanApi, type TicketPlanView } from "../../../../api/ticketPlanApi";
import type { TicketStudioDraftItem } from "../../../../api/types";
import { useToastStore } from "../../../../state/toastStore";
import { TicketPlanPrimitive } from "../TicketPlanPrimitive";

jest.mock("../../../../api/ticketPlanApi", () => {
  const actual = jest.requireActual("../../../../api/ticketPlanApi");
  return {
    ...actual,
    ticketPlanApi: { get: jest.fn(), updateDraft: jest.fn(), commit: jest.fn() },
  };
});
jest.mock("../../../../api/client", () => {
  const actual = jest.requireActual("../../../../api/client");
  return { ...actual, api: { ...actual.api, studioWorkflows: jest.fn() } };
});

const mockPlans = ticketPlanApi as jest.Mocked<typeof ticketPlanApi>;
const mockApi = api as jest.Mocked<typeof api>;

function item(ref: string, extra: Partial<TicketStudioDraftItem> = {}): TicketStudioDraftItem {
  return {
    ref,
    work_item_type: "feature",
    parent_ref: null,
    title: `Item ${ref}`,
    description: "",
    acceptance_criteria: [],
    priority: 3,
    workflow_template_slug: "",
    workspace_slug: "",
    depends_on: [],
    related_to: [],
    selected: true,
    ...extra,
  };
}

function plan(extra: Partial<TicketPlanView> = {}): TicketPlanView {
  return {
    id: "p1",
    chat_session_id: "c1",
    workspace_slug: "loregarden",
    parent_ticket_id: null,
    parent_ticket_external_id: "",
    parent_ticket_title: "",
    title: "Dark mode",
    brief: "Let people pick a dark theme.",
    status: "draft",
    draft: [
      item("m", { work_item_type: "milestone", title: "Dark mode" }),
      item("api", { parent_ref: "m", title: "Theme API" }),
      item("ui", { parent_ref: "m", title: "Theme picker", depends_on: ["api"] }),
    ],
    documents: [],
    plan_workspaces: ["loregarden", "blobert"],
    commit_ledger: { items: {}, edges: [], total_items: 0, total_edges: 0 },
    ...extra,
  };
}

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <TicketPlanPrimitive part={{ primitive: "ticket_plan", plan_id: "p1" }} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  useToastStore.setState({ toasts: [] });
  mockApi.studioWorkflows.mockResolvedValue([]);
});

it("shows the plan as a table with one Create action", async () => {
  mockPlans.get.mockResolvedValue(plan());

  renderCard();

  const table = await screen.findByRole("table");
  expect(within(table).getByRole("button", { name: "Open Theme picker" })).toBeInTheDocument();
  expect(screen.getByText("3 of 3 selected · loregarden")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Create 3 items across 1 workspaces" })).toBeEnabled();
});

it("saves a deselection and counts it", async () => {
  mockPlans.get.mockResolvedValue(plan());
  const saved = plan();
  saved.draft[2] = { ...saved.draft[2], selected: false };
  mockPlans.updateDraft.mockResolvedValue(saved);

  renderCard();
  await userEvent.click(await screen.findByRole("checkbox", { name: "Include Theme picker" }));

  await waitFor(() => expect(mockPlans.updateDraft).toHaveBeenCalledTimes(1));
  const [, items] = mockPlans.updateDraft.mock.calls[0];
  expect(items.map((row) => row.selected)).toEqual([true, true, false]);
  expect(await screen.findByText("2 of 3 selected · loregarden")).toBeInTheDocument();
});

it("edits an item in the modal and saves the whole draft", async () => {
  mockPlans.get.mockResolvedValue(plan());
  mockPlans.updateDraft.mockImplementation(async (_id, items) => plan({ draft: items }));

  renderCard();
  await userEvent.click(await screen.findByRole("button", { name: "Open Theme API" }));
  const dialog = await screen.findByRole("dialog");
  const title = within(dialog).getByDisplayValue("Theme API");
  await userEvent.clear(title);
  await userEvent.type(title, "Theme endpoint");
  await userEvent.click(within(dialog).getByRole("button", { name: "Save draft item" }));

  await waitFor(() => expect(mockPlans.updateDraft).toHaveBeenCalledTimes(1));
  expect(mockPlans.updateDraft.mock.calls[0][1][1].title).toBe("Theme endpoint");
  expect(await screen.findByRole("button", { name: "Open Theme endpoint" })).toBeInTheDocument();
});

it("says so when a save is refused and keeps the stored plan", async () => {
  mockPlans.get.mockResolvedValue(plan());
  mockPlans.updateDraft.mockRejectedValue(new ApiError(422, "ui: depends_on names itself"));

  renderCard();
  await userEvent.click(await screen.findByRole("checkbox", { name: "Include Theme picker" }));

  await waitFor(() =>
    expect(useToastStore.getState().toasts.map((toast) => toast.title).join(" ")).toMatch(
      "depends_on names itself",
    ),
  );
});

it("creates the plan once and shows what it created", async () => {
  mockPlans.get.mockResolvedValue(plan());
  let finish: (value: Awaited<ReturnType<typeof ticketPlanApi.commit>>) => void = () => {};
  mockPlans.commit.mockImplementation(() => new Promise((resolve) => (finish = resolve)));

  renderCard();
  const create = await screen.findByRole("button", { name: "Create 3 items across 1 workspaces" });
  await userEvent.click(create);

  const inFlight = await screen.findByRole("button", { name: /Creating…/ });
  expect(inFlight).toBeDisabled();
  await userEvent.click(inFlight);
  expect(mockPlans.commit).toHaveBeenCalledTimes(1);

  mockPlans.get.mockResolvedValue(
    plan({
      status: "committed",
      commit_ledger: {
        items: { m: "lg-dark-mode-1", api: "lg-dark-mode-2", ui: "lg-dark-mode-3" },
        edges: ["depends_on:ui->api"],
        total_items: 3,
        total_edges: 1,
      },
    }),
  );
  finish({
    session_id: "p1",
    created_ticket_ids: ["t1", "t2", "t3", "t4"],
    created_count: 4,
    breakdown: { milestone: 1, feature: 3 },
    root_ticket_id: "t1",
  });

  expect(await screen.findByText("Hierarchy created successfully")).toBeInTheDocument();
  expect(await screen.findByRole("link", { name: "lg-dark-mode-3" })).toBeInTheDocument();
  expect(screen.getByText(/Plus 1 integration review ticket/)).toBeInTheDocument();
});

it("shows a refusal's reasons inline when nothing was created", async () => {
  mockPlans.get.mockResolvedValue(plan());
  mockPlans.commit.mockRejectedValue(
    new ApiError(400, "This plan cannot be committed until these are fixed:\n- ui: names 'api', a draft item that is not selected"),
  );

  renderCard();
  await userEvent.click(await screen.findByRole("button", { name: "Create 3 items across 1 workspaces" }));

  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("not selected");
  expect(screen.getByRole("button", { name: "Create 3 items across 1 workspaces" })).toBeEnabled();
});

it("offers Resume when a create stopped part way", async () => {
  mockPlans.get.mockResolvedValue(plan());
  mockPlans.commit.mockRejectedValue(new ApiError(400, "commit interrupted"));

  renderCard();
  mockPlans.get.mockResolvedValue(
    plan({ commit_ledger: { items: { m: "lg-dark-mode-1" }, edges: [], total_items: 3, total_edges: 1 } }),
  );
  await userEvent.click(await screen.findByRole("button", { name: "Create 3 items across 1 workspaces" }));

  expect(await screen.findByRole("button", { name: "Resume commit" })).toBeInTheDocument();
  expect(screen.getByTestId("plan-commit-failure")).toHaveTextContent("stopped at item 2 of 3");
});

it("names a plan it could not load", async () => {
  mockPlans.get.mockRejectedValue(new ApiError(404, "No ticket plan p1"));

  renderCard();

  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load this ticket plan: No ticket plan p1");
});

it("shows a replaced plan read-only in one line", async () => {
  mockPlans.get.mockResolvedValue(plan({ status: "superseded" }));

  renderCard();

  expect(await screen.findByText(/Replaced by a newer plan in this chat/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Create/ })).not.toBeInTheDocument();
});

it("says a plan with no items is empty, not broken", async () => {
  mockPlans.get.mockResolvedValue(plan({ draft: [] }));

  renderCard();

  expect(await screen.findByText(/This plan has no items/)).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
