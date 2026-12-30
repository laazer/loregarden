/** The parent picker tells a failed read apart from having no parents to offer. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";

import { api } from "../../api/client";
import { ParentTicketSelector } from "../ParentTicketSelector";

jest.mock("../../api/client", () => ({ api: { ticketTree: jest.fn() } }));
const ticketTree = jest.mocked(api.ticketTree);

function openPicker() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ParentTicketSelector workspaceSlug="loregarden" childWorkItemType="feature" value={null} onChange={jest.fn()} />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getAllByRole("button")[0]);
}

it("says the tickets did not load, not that there is no parent", async () => {
  ticketTree.mockRejectedValue(new TypeError("Failed to fetch"));
  openPicker();
  expect(await screen.findByText("Tickets didn’t load")).toBeInTheDocument();
  expect(screen.queryByText(/in this workspace to put it under/)).toBeNull();
});

it("says there is none to offer once the read succeeded", async () => {
  ticketTree.mockResolvedValue([]);
  openPicker();
  expect(await screen.findByText(/^No .*milestone.* in this workspace to put it under$/)).toBeInTheDocument();

  fireEvent.change(screen.getByRole("textbox", { name: /Search tickets/ }), { target: { value: "zzz" } });
  expect(await screen.findByText(/matches “zzz”/)).toBeInTheDocument();
});
