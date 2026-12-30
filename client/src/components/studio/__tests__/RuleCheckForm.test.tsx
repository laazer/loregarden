/** Turning a rule into a check from its row, editing it, and turning it off. */

import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { api } from "../../../api/client";
import { ApiError } from "../../../api/http";
import type { AgentRuleCheck, AgentRuleRow, AgentRulesPayload } from "../../../api/studioTypes";
import { AgentRulesTab } from "../AgentRulesTab";

jest.mock("../../../api/client", () => ({
  api: {
    studioAgentRules: jest.fn(),
    saveStudioAgentRuleCheck: jest.fn(),
    turnOffStudioAgentRuleCheck: jest.fn(),
  },
}));
jest.mock("../../../state/toastStore", () => ({
  ...jest.requireActual("../../../state/toastStore"),
  pushToast: jest.fn(),
}));
const { pushToast } = jest.requireMock("../../../state/toastStore") as { pushToast: jest.Mock };
const mockApi = api as jest.Mocked<typeof api>;

const row = (over: Partial<AgentRuleRow> = {}): AgentRuleRow => ({
  id: "r1",
  text: "Do not push",
  stopped_by: "Nothing",
  broken_label: "Not measured",
  source_kind: "role_body",
  editable: true,
  ...over,
});
const GUARD = row({ id: "g", text: "Do not git stash", stopped_by: "Shared-stash hook", editable: false });
const CHECK: AgentRuleCheck = {
  enabled: true,
  every_agent: false,
  kind: "commands",
  patterns: ["git push"],
  exceptions: [],
  on_break: "ask",
  problem: "",
};
const payload = (...own: AgentRuleRow[]): AgentRulesPayload => ({
  own_rules: own,
  every_agent_rules: [GUARD],
  check_gaps: { files: [], required_tool: [], commands: [{ adapter: "codex", reason: "No hook there." }] },
});

function Tab() {
  const rules = useQuery({ queryKey: ["studio-agent-rules", "planner"], queryFn: () => api.studioAgentRules("planner") });
  const breaks = { data: { runs: [] }, isPending: false, isError: false, error: null, refetch: jest.fn() };
  return <AgentRulesTab slug="planner" agentName="Planner" rules={rules} breaks={breaks} />;
}

async function openForm(rule = row()) {
  mockApi.studioAgentRules.mockResolvedValue(payload(rule));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/studio/agents/planner?tab=rules"]}>
        <Tab />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const name = rule.check?.enabled ? "Edit Do not push" : "Enforce… Do not push";
  await userEvent.click(await screen.findByRole("button", { name }));
  return screen.getByRole("form", { name: "Rule check" });
}
const press = (name: string) => userEvent.click(screen.getByRole("button", { name }));

beforeEach(() => jest.clearAllMocks());

it("turns a rule into a check and says it is on", async () => {
  await openForm();
  expect(screen.getByLabelText("Rule")).toHaveFocus();
  await userEvent.type(screen.getByLabelText("May not change"), "client/{enter}*.lock");
  await userEvent.type(screen.getByLabelText("Except"), "client/docs/");
  await userEvent.click(screen.getByLabelText("Every agent"));
  mockApi.saveStudioAgentRuleCheck.mockResolvedValue(row({ stopped_by: "Sent back to the agent", check: { ...CHECK, every_agent: true } }));
  // The recount is slow on real history, and nothing waits for it.
  mockApi.studioAgentRules.mockReturnValue(new Promise(() => {}));
  await press("Turn on");

  expect(mockApi.saveStudioAgentRuleCheck).toHaveBeenCalledWith("planner", "r1", {
    text: "Do not push",
    kind: "files",
    patterns: ["client/", "*.lock"],
    exceptions: ["client/docs/"],
    on_break: "send_back",
    every_agent: true,
  });
  expect(await screen.findByText("Sent back to the agent")).toBeInTheDocument();
  expect(screen.getByText("Counting…")).toBeInTheDocument();
  expect(pushToast).toHaveBeenCalledWith({ tone: "success", title: "On from the next run." });
  // The row changes in the hidden table one render before the form gives way to it.
  await waitFor(() => expect(screen.getByRole("button", { name: "Edit Do not push" })).toHaveFocus());
});

it("offers no check on a rule the server holds", async () => {
  await openForm();
  await press("Cancel");
  const guard = screen.getByText("Do not git stash").closest("tr")!;
  expect(within(guard).queryByRole("button", { name: /Enforce|Edit/ })).toBeNull();
});

it.each([
  ["Files it changes", "May not change", "Name the files."],
  ["Commands it runs", "May not run", "Name a command."],
  ["Tools it must use", "Must use", "Name a tool."],
])("%s: an empty list is refused with focus on it", async (kind, field, message) => {
  await openForm();
  await press(kind);
  await press("Turn on");
  expect(screen.getByRole("alert")).toHaveTextContent(message);
  expect(screen.getByLabelText(field)).toHaveFocus();
  expect(mockApi.saveStudioAgentRuleCheck).not.toHaveBeenCalled();
});

it("an empty rule is refused with focus on it", async () => {
  await openForm();
  await userEvent.clear(screen.getByLabelText("Rule"));
  await press("Turn on");
  expect(screen.getByRole("alert")).toHaveTextContent("Write the rule.");
  expect(screen.getByLabelText("Rule")).toHaveFocus();
});

it("a refused pattern puts the server's words on its field", async () => {
  await openForm();
  await userEvent.type(screen.getByLabelText("Except"), "~/x");
  await userEvent.type(screen.getByLabelText("May not change"), "a");
  const detail = { field: "exceptions", message: "`~/x` is not inside the repository." };
  mockApi.saveStudioAgentRuleCheck.mockRejectedValue(new ApiError(422, detail.message, detail));
  await press("Turn on");
  expect(await screen.findByRole("alert")).toHaveTextContent(detail.message);
  expect(screen.getByLabelText("Except")).toHaveFocus();
});

it("a failed save keeps what was typed and says it was not saved", async () => {
  await openForm();
  await userEvent.type(screen.getByLabelText("May not change"), "client/");
  mockApi.saveStudioAgentRuleCheck.mockRejectedValue(new TypeError("Failed to fetch"));
  await press("Turn on");
  expect(await screen.findByRole("alert")).toHaveTextContent("Not saved: The server isn’t answering.");
  expect(screen.getByLabelText("May not change")).toHaveValue("client/");
  expect(pushToast).not.toHaveBeenCalled();
});

it("a command check refuses by default and says where it does not hold", async () => {
  await openForm();
  await press("Commands it runs");
  expect(screen.getByLabelText("Refuse the command")).toBeChecked();
  expect(screen.queryByLabelText("Send it back to the agent")).toBeNull();
  expect(screen.queryByLabelText("Except")).toBeNull();
  await press("Does not hold on Codex");
  expect(await screen.findByText("No hook there.")).toBeInTheDocument();
});

it("looking at another kind keeps what was typed for this one", async () => {
  await openForm();
  await userEvent.type(screen.getByLabelText("May not change"), "client/");
  await press("Tools it must use");
  expect(screen.getByLabelText("Must use")).toHaveValue("");
  await press("Files it changes");
  expect(screen.getByLabelText("May not change")).toHaveValue("client/");
});

it("opens on what the check says, and turns it off", async () => {
  await openForm(row({ stopped_by: "Asks you", check: CHECK }));
  expect(screen.getByLabelText("May not run")).toHaveValue("git push");
  expect(screen.getByLabelText("Ask me")).toBeChecked();
  const off = row({ check: { ...CHECK, enabled: false } });
  mockApi.turnOffStudioAgentRuleCheck.mockResolvedValue(off);
  mockApi.studioAgentRules.mockResolvedValue(payload(off));
  await press("Turn off");
  await waitFor(() => expect(pushToast).toHaveBeenCalledWith({ tone: "success", title: "Turned off." }));
  // Kept for turning it on again.
  await waitFor(() => expect(screen.queryByRole("form")).toBeNull());
  expect(screen.queryByText("Counting…")).toBeNull();
  await press("Enforce… Do not push");
  expect(screen.getByLabelText("May not run")).toHaveValue("git push");
  expect(screen.getByRole("button", { name: "Turn on" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Turn off" })).toBeNull();
});

it("says so when a check cannot be read", async () => {
  await openForm(row({ check: { ...CHECK, patterns: [], problem: "This check cannot be read." } }));
  expect(screen.getByRole("alert")).toHaveTextContent("This check cannot be read.");
});
