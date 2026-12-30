import { fireEvent, screen, within } from "@testing-library/react";

import { ApiError } from "../../../api/http";
import { canaryApi, type WorkspaceCanaries } from "../../../api/canaryApi";
import { ticketPath } from "../../../lib/appNavigation";
import { findUsabilityProblems } from "../../../lib/usabilityCheck";
import historyFixture from "../../../test/fixtures/prod-shape/canaries-loregarden.json";
import { renderWithRouter } from "../../../test/renderWithRouter";
import { CanarySection } from "../CanarySection";

jest.mock("../../../api/canaryApi", () => ({
  ...jest.requireActual("../../../api/canaryApi"),
  canaryApi: { list: jest.fn(), workspace: jest.fn() },
}));

const mockApi = canaryApi as jest.Mocked<typeof canaryApi>;
/** The API's own response over the prod-shape scenario: loregarden's last 30 nights. */
const prodShape = historyFixture as unknown as WorkspaceCanaries;

function render() {
  return renderWithRouter(<CanarySection workspaceSlug="loregarden" />);
}

beforeEach(() => jest.resetAllMocks());

describe("CanarySection", () => {
  it("lists every night newest first, with where it stopped, why, and what it cost", async () => {
    mockApi.workspace.mockResolvedValue(prodShape);
    render();

    const table = await screen.findByRole("table", { name: "Nightly canaries, newest first" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(7);
    const passed = prodShape.nights.filter((n) => n.status === "passed").length;
    expect(screen.getByRole("heading", { name: `Nightly canary ${passed} of 30 passed` })).toBeInTheDocument();

    const latest = within(rows[0]);
    expect(latest.getByText("2026-12-09")).toBeInTheDocument();
    expect(latest.getByText(/Failed at implement/)).toBeInTheDocument();
    expect(latest.getByText(/handoff gate refused/)).toBeInTheDocument();
    expect(latest.getByText("11.6M")).toBeInTheDocument();
    expect(latest.getByText("29 min")).toBeInTheDocument();
  });

  it("shows the last week, and the rest of the month on request", async () => {
    mockApi.workspace.mockResolvedValue(prodShape);
    render();
    const table = await screen.findByRole("table", { name: "Nightly canaries, newest first" });
    const more = screen.getByRole("button", { name: "Show 23 earlier nights" });
    expect(more).toHaveAttribute("aria-expanded", "false");

    fireEvent.click(more);

    expect(within(table).getAllByRole("row").slice(1)).toHaveLength(30);
    expect(screen.getByRole("button", { name: "Show the last week only" })).toHaveAttribute("aria-expanded", "true");
  });

  it("links the ticket a night still has, and names a purged one without a dead link", async () => {
    mockApi.workspace.mockResolvedValue(prodShape);
    render();
    const table = await screen.findByRole("table", { name: "Nightly canaries, newest first" });
    const [latest, second] = within(table).getAllByRole("row").slice(1);

    const kept = prodShape.nights[0];
    expect(within(latest).getByRole("link", { name: kept.ticket_external_id })).toHaveAttribute(
      "href",
      ticketPath(kept.ticket_id ?? ""),
    );
    expect(within(second).queryByRole("link")).toBeNull();
    expect(within(second).getByText(`${prodShape.nights[1].ticket_external_id} (purged)`)).toBeInTheDocument();
  });

  it("says what a canary is and when the first runs, when none has", async () => {
    mockApi.workspace.mockResolvedValue({ ...prodShape, nights: [] });
    render();

    const empty = await screen.findByText(/No canary has run here yet/);
    expect(empty.textContent).toContain("07:00 UTC");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says why it is off, above the nights it ran before", async () => {
    mockApi.workspace.mockResolvedValue({ ...prodShape, switch: "off_everywhere" });
    render();

    expect(await screen.findByText(/Off for every workspace/)).toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Nightly canaries, newest first" })).toBeInTheDocument();
  });

  it("names the failure and retries on request, never an empty history", async () => {
    mockApi.workspace.mockRejectedValueOnce(new ApiError(500, "database is locked"));
    mockApi.workspace.mockResolvedValueOnce(prodShape);
    render();

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("The canary history didn’t load");
    expect(screen.queryByText(/No canary has run/)).toBeNull();
    fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("table", { name: "Nightly canaries, newest first" })).toBeInTheDocument();
  });

  it("draws a skeleton while the history loads", () => {
    mockApi.workspace.mockReturnValue(new Promise(() => {}));
    render();
    expect(screen.getByText("Loading nightly canary…")).toBeInTheDocument();
  });

  it("has no usability problems at the scenario's volume", async () => {
    mockApi.workspace.mockResolvedValue(prodShape);
    const { container } = render();
    await screen.findByRole("table", { name: "Nightly canaries, newest first" });

    expect(findUsabilityProblems(container)).toEqual([]);
  });
});
