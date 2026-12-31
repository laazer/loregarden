/** Adding a rule from the ones that exist, and trying a check on past runs. */

import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";

import { api } from "../../../api/client";
import { ApiError } from "../../../api/http";
import type { AgentRuleCheck, AgentRuleChoices, AgentRuleRow, AgentRuleTried } from "../../../api/studioTypes";
import { AgentRulesTab, type AgentRulesTabProps } from "../AgentRulesTab";
import { triedLabel } from "../agentRules";

jest.mock("../../../api/client", () => ({
  api: {
    studioAgentRules: jest.fn(),
    studioAgentRuleChoices: jest.fn(),
    addStudioAgentRule: jest.fn(),
    tryStudioAgentRuleCheck: jest.fn(),
    saveStudioAgentRuleCheck: jest.fn(),
  },
}));
jest.mock("../../../state/toastStore", () => ({
  ...jest.requireActual("../../../state/toastStore"),
  pushToast: jest.fn(),
}));
const { pushToast } = jest.requireMock("../../../state/toastStore") as { pushToast: jest.Mock };
const mockApi = api as jest.Mocked<typeof api>;

const CHECK: AgentRuleCheck = {
  enabled: true,
  every_agent: false,
  kind: "commands",
  patterns: ["git push"],
  exceptions: [],
  on_break: "ask",
  problem: "",
};
const row = (over: Partial<AgentRuleRow> = {}): AgentRuleRow => ({
  id: "r1",
  text: "Write the plan first",
  stopped_by: "Nothing",
  broken_label: "Not measured",
  editable: true,
  ...over,
});
const GUARD = row({ id: "g", text: "Do not git stash", stopped_by: "Shared-stash hook", editable: false });
const CHOICES: AgentRuleChoices = {
  in_prompt: [{ text: "Never edit a generated file", agents: [], check: null }],
  on_other_agents: [
    { text: "Leave pushing to a person", agents: ["Verifier", "Debugger", "Spec", "Planner 2"], check: CHECK },
    { text: "Keep reports short", agents: ["Verifier"], check: null },
  ],
};
const TRIED: AgentRuleTried = {
  runs: [{ run_id: "x", run_code: "run_x", finished_at: "2026-12-01T00:00:00Z", did: "Ran git push", href: null, link_label: null }],
  measured_count: 613,
  ended_count: 700,
  read_count: 700,
};

function Tab(props: Partial<AgentRulesTabProps>) {
  const rules = useQuery({ queryKey: ["studio-agent-rules", "planner"], queryFn: () => api.studioAgentRules("planner") });
  const breaks = { data: { runs: [] }, isPending: false, isError: false, error: null, refetch: jest.fn() };
  return <AgentRulesTab slug="planner" agentName="Planner" rules={rules} breaks={breaks} {...props} />;
}

async function openFinder(props: Partial<AgentRulesTabProps> = {}) {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/studio/agents/planner?tab=rules"]}>
        <Tab {...props} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await userEvent.click(await screen.findByRole("button", { name: "Add rule" }));
  return screen.getByRole("searchbox", { name: "Find or write a rule" });
}
const press = async (name: string | RegExp) => userEvent.click(await screen.findByRole("button", { name }));
const group = (name: string) => screen.getByRole("region", { name });

beforeEach(() => {
  jest.clearAllMocks();
  mockApi.studioAgentRules.mockResolvedValue({ own_rules: [row()], every_agent_rules: [GUARD] });
  mockApi.studioAgentRuleChoices.mockResolvedValue(CHOICES);
});

it("lists the rules there are, with who has each and what its check blocks", async () => {
  expect(await openFinder()).toHaveFocus();
  expect(await screen.findByRole("region", { name: "In its prompt, not on this tab" })).toHaveTextContent("Never edit a generated file");
  const others = within(group("On other agents")).getAllByRole("button");
  expect(others[0]).toHaveTextContent("Verifier, Debugger and 2 more");
  expect(others[0]).toHaveTextContent("May not run git push");
  expect(others[1]).not.toHaveTextContent("May not");
  expect(screen.queryByRole("region", { name: "Already on this agent" })).toBeNull();
});

it("fills the form with a picked rule and its check, and adds it", async () => {
  const added = row({ id: "added", text: "Leave pushing to a person", stopped_by: "Asks you", check: CHECK });
  mockApi.addStudioAgentRule.mockResolvedValue({ rule: added, prompt_version: 12 });
  await openFinder({ stopsUpdates: true });
  await press(/Leave pushing/);
  expect(screen.getByLabelText("Rule")).toHaveValue("Leave pushing to a person");
  expect(screen.getByLabelText("May not run")).toHaveValue("git push");
  expect(screen.getByLabelText("Ask me")).toBeChecked();
  expect(screen.getByText("It goes into Planner’s prompt too. Updates from its file will stop.")).toBeInTheDocument();
  mockApi.studioAgentRules.mockReturnValue(new Promise(() => {}));
  await press("Turn on");
  expect(mockApi.addStudioAgentRule).toHaveBeenCalledWith("planner", {
    text: "Leave pushing to a person",
    kind: "commands",
    patterns: ["git push"],
    exceptions: [],
    on_break: "ask",
    every_agent: false,
  });
  await waitFor(() => expect(screen.getByRole("button", { name: "Edit Leave pushing to a person" })).toHaveFocus());
  expect(pushToast).toHaveBeenCalledWith({
    tone: "success",
    title: "On from the next run. Added to the prompt as v12.",
  });
});

it("says nothing of the prompt for a rule the prompt has, until it is reworded", async () => {
  await openFinder({ stopsUpdates: true });
  await press(/Never edit a generated/);
  expect(screen.queryByText(/prompt too/)).toBeNull();
  await userEvent.type(screen.getByLabelText("Rule"), " by hand");
  expect(screen.getByText(/prompt too/)).toBeInTheDocument();
});

it("writes what was typed as a new rule, and keeps the search on the way back", async () => {
  const search = await openFinder();
  await userEvent.type(search, "Name the owner");
  expect(await screen.findByText("No rule matches “Name the owner”")).toBeInTheDocument();
  await press("Write “Name the owner” as a new rule");
  expect(screen.getByLabelText("Rule")).toHaveValue("Name the owner");
  await press("← Choose another rule");
  expect(screen.getByRole("searchbox", { name: "Find or write a rule" })).toHaveValue("Name the owner");
});

it("shows a rule the agent has as already on it, and opens it", async () => {
  await userEvent.type(await openFinder(), "write the PLAN first");
  expect(screen.queryByRole("button", { name: /as a new rule/ })).toBeNull();
  await userEvent.click(within(group("Already on this agent")).getByRole("button", { name: /Write the plan first/ }));
  expect(screen.getByRole("form", { name: "Rule check" })).toBeInTheDocument();
  expect(screen.getByLabelText("Rule")).toHaveValue("Write the plan first");
});

it("opens a rule nobody can edit at its row", async () => {
  await userEvent.type(await openFinder(), "stash");
  await userEvent.click(within(group("Already on this agent")).getByRole("button", { name: /Do not git stash/ }));
  await waitFor(() => expect(screen.getByRole("rowheader", { name: "Do not git stash" })).toHaveFocus());
});

it("refuses a duplicate with a way to the rule that is there", async () => {
  mockApi.addStudioAgentRule.mockRejectedValue(
    new ApiError(422, "refused", { field: "text", message: "This agent already has this rule.", rule_id: "r1" }),
  );
  await openFinder();
  await press(/Leave pushing/);
  await press("Turn on");
  expect(await screen.findByRole("alert")).toHaveTextContent("This agent already has this rule.");
  expect(screen.getByLabelText("Rule")).toHaveFocus();
  await press("Open it");
  expect(screen.getByLabelText("Rule")).toHaveValue("Write the plan first");
});

it("keeps an unsaved prompt edit from being dropped by an addition", async () => {
  await openFinder({ unsaved: true });
  await press(/Leave pushing/);
  await press("Turn on");
  expect(screen.getByRole("alert")).toHaveTextContent("save this agent’s other changes first");
  expect(mockApi.addStudioAgentRule).not.toHaveBeenCalled();
});

it("says the rules could not be read, retries, and still takes a new one", async () => {
  mockApi.studioAgentRuleChoices.mockRejectedValueOnce(new Error("boom"));
  await openFinder();
  expect(screen.getByRole("button", { name: "Write a new rule" })).toBeInTheDocument();
  await press(/try again|retry/i);
  expect(await screen.findByRole("region", { name: "On other agents" })).toBeInTheDocument();
});

it("says when there is nothing to pick from", async () => {
  mockApi.studioAgentRuleChoices.mockResolvedValue({ in_prompt: [], on_other_agents: [] });
  await openFinder();
  expect(await screen.findByText("No other agent has a rule to copy.")).toBeInTheDocument();
});

it("can add the first rule to an agent that has none", async () => {
  mockApi.studioAgentRules.mockResolvedValue({ own_rules: [], every_agent_rules: [] });
  expect(await openFinder()).toHaveFocus();
});

it("tries the check as typed, and shows no runs on the form itself", async () => {
  mockApi.tryStudioAgentRuleCheck.mockResolvedValue(TRIED);
  await openFinder();
  await press(/Leave pushing/);
  await userEvent.type(screen.getByLabelText("May not run"), "{enter}npm publish");
  await press("Try on past runs…");
  const dialog = await screen.findByRole("dialog", { name: "Would have caught 1 of the 613 runs" });
  expect(dialog).toHaveTextContent("Ran git push");
  expect(mockApi.tryStudioAgentRuleCheck).toHaveBeenCalledWith("planner", {
    kind: "commands",
    patterns: ["git push", "npm publish"],
    exceptions: [],
    on_break: "ask",
    every_agent: false,
  });
  await userEvent.click(within(dialog).getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByText(/613/)).toBeNull());
  expect(screen.getByLabelText("May not run")).toHaveValue("git push\nnpm publish");
});

it("names the field a try cannot go on without", async () => {
  await openFinder();
  await press("Write a new rule");
  await press("Try on past runs…");
  expect(screen.getByRole("alert")).toHaveTextContent("Name the files.");
  expect(screen.getByLabelText("May not change")).toHaveFocus();
  mockApi.tryStudioAgentRuleCheck.mockRejectedValue(new ApiError(422, "refused", { field: "patterns", message: "Not inside the repository." }));
  await userEvent.type(screen.getByLabelText("May not change"), "/etc");
  await press("Try on past runs…");
  expect(await screen.findByRole("alert")).toHaveTextContent("Not inside the repository.");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("shows a failed try in the dialog, with a retry", async () => {
  mockApi.tryStudioAgentRuleCheck.mockRejectedValueOnce(new Error("down")).mockResolvedValue(TRIED);
  await openFinder();
  await press(/Leave pushing/);
  await press("Try on past runs…");
  const dialog = await screen.findByRole("dialog", { name: "Past runs" });
  await userEvent.click(await within(dialog).findByRole("button", { name: /try again|retry/i }));
  expect(await screen.findByRole("dialog", { name: /Would have caught 1/ })).toBeInTheDocument();
});

it.each([
  [{ runs: [], measured_count: 0 }, "Not measured: no past run left a record of this"],
  [{ runs: [], measured_count: 0, ended_count: 0, read_count: 0 }, "Not measured: no run has ended yet"],
  [{ runs: [] }, "Would have caught none of the 613 runs"],
  [{ ended_count: 12000, read_count: 1000, measured_count: 990 }, "Would have caught 1 of the newest 990 runs"],
])("never calls an unmeasured check clean: %j", (over, label) => {
  expect(triedLabel({ ...TRIED, ...over })).toBe(label);
});
