import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";

import { api } from "../../../api/client";
import type { InitiativePlan } from "../../../api/initiativeApi";
import { ChatWaitCard } from "../ChatWaitCard";

jest.mock("../../../api/client", () => {
  const actual = jest.requireActual("../../../api/client");
  return { ...actual, api: { ...actual.api, initiativePlan: jest.fn() } };
});

const mockedApi = api as jest.Mocked<typeof api>;
const WAIT = {
  id: "w1",
  command: "/tmp/wait.sh",
  log_path: "/tmp/wait.log",
  registered_at: "2026-12-22T19:32:53Z",
  deadline: "2026-12-22T21:32:53Z",
  log_line: "",
  landing: null,
};
const NOTE = /before this wait times out\. Baxter won't continue by itself after that/;

function renderCard(scope: string, wakes: boolean) {
  mockedApi.initiativePlan.mockResolvedValue({ drive: { enabled: wakes } } as InitiativePlan);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ChatWaitCard wait={WAIT} scope={scope} />
    </QueryClientProvider>,
  );
}

beforeEach(() => mockedApi.initiativePlan.mockReset());

it("says a timeout ends it when nothing would wake Baxter", async () => {
  renderCard("@initiative:i1", false);
  expect(await screen.findByText(NOTE)).toBeInTheDocument();
});

it("does not when Baxter wakes on a stall, since a timed-out wait is one", async () => {
  renderCard("@initiative:i1", true);
  await waitFor(() => expect(mockedApi.initiativePlan).toHaveBeenCalledWith("i1"));
  expect(screen.queryByText(NOTE)).not.toBeInTheDocument();
});

it("asks nothing about a plan on a chat with no initiative", () => {
  renderCard("loregarden", false);
  expect(screen.queryByText(NOTE)).not.toBeInTheDocument();
  expect(mockedApi.initiativePlan).not.toHaveBeenCalled();
});
