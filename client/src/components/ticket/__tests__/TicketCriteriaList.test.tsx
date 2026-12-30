import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

import { api } from "../../../api/client";
import type { TicketDetail } from "../../../api/client";
import type { ReviewCriterion } from "../../../api/reviewApi";
import { TicketCriteriaPrimitive, TicketDonePrimitive } from "../../chat/primitives/TicketSectionPrimitives";
import { TicketCriteriaList } from "../TicketCriteriaList";
import { TicketDoneCheck } from "../TicketDoneCheck";

jest.mock("../../../api/client");

const mockApi = api as jest.Mocked<typeof api>;

function criterion(text: string, disposition: ReviewCriterion["disposition"], ask = ""): ReviewCriterion {
  return { text, id: "", proven_wording: "", disposition, ask, judges: disposition === "person" ? "look" : null, reason: "" };
}

const CRITERIA = [
  criterion("the button saves", "met"),
  criterion("the toast reads well", "person", "Does the toast read well?"),
  criterion("the export streams", null),
];

function ticket(overrides: Partial<TicketDetail> = {}): TicketDetail {
  return {
    id: "t1",
    external_id: "lg-save-1",
    state: "done",
    workflow_stage_key: "verify",
    workflow_stage_status: "done",
    child_count: 0,
    delivery: {
      state: "landed_not_on_base",
      base: "main",
      branch: "integration/lg-save-1",
      on_base_sha: "",
      root_id: "",
      root_ref: "lg-save-1",
      publish_card_id: "",
      publish_failure: "",
      landing_repair: "",
    },
    ...overrides,
  } as TicketDetail;
}

function renderWith(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.resetAllMocks();
  mockApi.ticketCriteria.mockResolvedValue({ criteria: CRITERIA });
  mockApi.ticket.mockResolvedValue(ticket());
});

describe("TicketCriteriaList", () => {
  it("puts the person's questions and the unproven criteria first, and folds the answered ones", async () => {
    renderWith(<TicketCriteriaList ticketId="t1" />);

    expect(await screen.findByText("1 of 3 answered for · 1 for you to judge · 1 with no proof")).toBeInTheDocument();
    expect(screen.getByText("Does the toast read well?")).toBeInTheDocument();
    expect(screen.getByText("the export streams")).toBeInTheDocument();
    expect(screen.queryByText("the button saves")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Show 1 answered" }));
    expect(screen.getByText("the button saves")).toBeInTheDocument();
  });

  it("counts a waived criterion as answered, says so, and shows where the work went", async () => {
    const waived = { ...criterion("the export streams", "waived"), reason: "PR #1529 landed as 0123456789ab" };
    mockApi.ticketCriteria.mockResolvedValue({ criteria: [CRITERIA[0], waived] });
    renderWith(<TicketCriteriaList ticketId="t1" />);

    expect(await screen.findByText("2 of 2 answered for · 1 waived, delivered elsewhere")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show 2 answered" }));
    expect(screen.getByText("waived")).toBeInTheDocument();
    expect(screen.getByText("the export streams").closest("li")).toHaveAttribute(
      "title",
      "PR #1529 landed as 0123456789ab",
    );
  });

  it("shows a criterion reworded since its proof apart from the unproven ones, with the wording that was proven", async () => {
    const reworded = {
      ...criterion("the export streams in chunks", null),
      proven_wording: "the export streams",
    };
    mockApi.ticketCriteria.mockResolvedValue({ criteria: [CRITERIA[0], reworded] });
    renderWith(<TicketCriteriaList ticketId="t1" />);

    expect(await screen.findByText("1 of 2 answered for · 1 reworded since proven")).toBeInTheDocument();
    expect(screen.getByText(/Reworded since proven · 1/)).toBeInTheDocument();
    expect(screen.queryByText(/No proof recorded/)).not.toBeInTheDocument();
    const row = screen.getByText("the export streams in chunks").closest("li");
    expect(row).toHaveTextContent("The proof was for: the export streams");
  });

  it("says when a ticket has no criteria, rather than showing nothing", async () => {
    mockApi.ticketCriteria.mockResolvedValue({ criteria: [] });
    renderWith(<TicketCriteriaList ticketId="t1" />);

    expect(await screen.findByText("No acceptance criteria yet")).toBeInTheDocument();
  });

  it("names a failed read and retries it", async () => {
    mockApi.ticketCriteria.mockRejectedValueOnce(new Error("boom"));
    renderWith(<TicketCriteriaList ticketId="t1" />);

    expect(await screen.findByRole("alert")).toHaveTextContent("The criteria didn’t load");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/1 of 3 answered for/)).toBeInTheDocument();
  });
});

describe("TicketDoneCheck", () => {
  it("is not finished while the work is landed but not on main", async () => {
    renderWith(<TicketDoneCheck ticketId="t1" />);

    expect(await screen.findByText("Not finished")).toBeInTheDocument();
    expect(screen.getByText("Landed on integration/lg-save-1, not on main yet.")).toBeInTheDocument();
    expect(await screen.findByText("1 of 3 answered for, 1 with no proof")).toBeInTheDocument();
  });

  it("is finished only on main with every criterion answered for", async () => {
    mockApi.ticketCriteria.mockResolvedValue({ criteria: [criterion("the button saves", "met")] });
    mockApi.ticket.mockResolvedValue(
      ticket({
        delivery: { ...ticket().delivery!, state: "on_base", on_base_sha: "0123456789abc" },
      }),
    );
    renderWith(<TicketDoneCheck ticketId="t1" />);

    expect(await screen.findByText("Finished: on main, every criterion answered for")).toBeInTheDocument();
    expect(screen.getByText("On main at 012345678")).toBeInTheDocument();
  });
});

describe("the chat primitives render the same bodies", () => {
  it("ticket_criteria shows the criteria list", async () => {
    renderWith(<TicketCriteriaPrimitive part={{ primitive: "ticket_criteria", ticket_id: "t1", title: "Save" }} />);

    expect(await screen.findByText("Does the toast read well?")).toBeInTheDocument();
  });

  it("ticket_done shows the done check", async () => {
    renderWith(<TicketDonePrimitive part={{ primitive: "ticket_done", ticket_id: "t1" }} />);

    expect(await screen.findByText("Not finished")).toBeInTheDocument();
  });
});
