/**
 * Pages that used to answer a failed read with "you have none": the registry
 * said no server was registered, and three pages told you to add a workspace,
 * or fix its path, when the workspace list had not loaded.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";

import { api } from "../../api/client";
import { MachineLanesView } from "../../components/machine/MachineLanesView";
import { BranchTriagePage } from "../BranchTriagePage";
import { EditorPage } from "../EditorPage";
import { McpGatewayPage } from "../McpGatewayPage";

const DOWN = new Error("connection refused");

function show(page: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{page}</MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.spyOn(api, "studioAgents").mockResolvedValue([]);
  jest.spyOn(api, "mcpTelemetry").mockReturnValue(new Promise(() => {}));
  jest.spyOn(api, "mcpPolicy").mockReturnValue(new Promise(() => {}));
});
afterEach(() => jest.restoreAllMocks());

it("MCP Gateway: a failed registry is not an empty one", async () => {
  jest.spyOn(api, "mcpServers").mockRejectedValue(DOWN);
  show(<McpGatewayPage />);

  expect(await screen.findByText("Servers didn’t load")).toBeInTheDocument();
  expect(screen.queryByText("No servers registered")).not.toBeInTheDocument();
  // The Servers and Tools tiles read "—": neither count is known.
  expect(screen.getAllByTitle("The registry has not loaded")).toHaveLength(2);
});

it("MCP Gateway: an empty registry offers to register the first server", async () => {
  jest.spyOn(api, "mcpServers").mockResolvedValue([]);
  show(<McpGatewayPage />);

  expect(await screen.findByText("No servers registered")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Register one" })).toBeInTheDocument();
});

it.each([
  ["Branch Triage", <BranchTriagePage key="b" />],
  ["Editor", <EditorPage key="e" />],
  ["Machine lanes", <MachineLanesView key="m" />],
])("%s: a failed workspace list is not a missing workspace", async (_name, page) => {
  jest.spyOn(api, "workspaces").mockRejectedValue(DOWN);
  show(page);

  expect(await screen.findByText("Workspaces didn’t load")).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Add a workspace" })).not.toBeInTheDocument();
  expect(screen.queryByText(/no repository|repo is missing/i)).not.toBeInTheDocument();
});

it.each([
  ["Branch Triage", <BranchTriagePage key="b" />],
  ["Editor", <EditorPage key="e" />],
  ["Machine lanes", <MachineLanesView key="m" />],
])("%s: with no workspace at all, offers to add one", async (_name, page) => {
  jest.spyOn(api, "workspaces").mockResolvedValue([]);
  show(page);

  expect(await screen.findByRole("link", { name: "Add a workspace" })).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
