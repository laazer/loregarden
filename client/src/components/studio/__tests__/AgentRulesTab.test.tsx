/**
 * Rules tab: which rules this agent has, what stops each one, and how often
 * measured runs broke it. Covers R4–R7, R9–R14 / D2–D16.
 */

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { UseQueryResult } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import type { AgentRuleBreaksPayload } from "../../../api/studioTypes";
import { AgentRulesTab } from "../AgentRulesTab";

const RULES_CSS = readFileSync(
  join(dirname(fileURLToPath(import.meta.url)), "../AgentRulesTab.css"),
  "utf8",
);

type RuleRow = {
  id: string;
  text: string;
  stopped_by: string;
  broken_label: string;
  broken_count?: number;
  measured_count?: number;
  source_kind?: string;
  guard_key?: string;
  reviewer_only?: boolean;
  fallback_gaps?: { adapter: string; reason: string }[];
};

type RulesPayload = { own_rules: RuleRow[]; every_agent_rules: RuleRow[]; unmeasured_runs?: number };

function query<T>(over: Partial<UseQueryResult<T>>): UseQueryResult<T> {
  return { data: undefined, isPending: false, isError: false, error: null, refetch: jest.fn(), ...over } as UseQueryResult<T>;
}

const STASH: RuleRow = {
  id: "g-stash",
  text: "Do not git stash",
  stopped_by: "Shared-stash hook",
  broken_label: "2 of 10 runs",
  broken_count: 2,
  measured_count: 10,
  source_kind: "guard",
  guard_key: "shared_stash",
  fallback_gaps: [{ adapter: "codex", reason: "codex exec is given no pre-command hook" }],
};

const FOLDER: RuleRow = {
  id: "f-server",
  text: "Write only under server/",
  stopped_by: "Path-scope settlement",
  broken_label: "0 of 4 runs",
  broken_count: 0,
  measured_count: 4,
  source_kind: "folder_limit",
};

const REVIEW: RuleRow = {
  id: "r-assume",
  text: "Never assume missing behavior.",
  stopped_by: "Needs a reviewer",
  broken_label: "Not measured",
  source_kind: "role_body",
  reviewer_only: true,
};

const GATE: RuleRow = {
  id: "gate-1",
  text: "[workflow_gate] Sign off: Blocks merge",
  stopped_by: "Nothing",
  broken_label: "Not measured",
  source_kind: "gate_check",
};

const PAYLOAD: RulesPayload = {
  own_rules: [FOLDER, REVIEW, GATE],
  every_agent_rules: [STASH],
};

function renderTab(
  rules: UseQueryResult<RulesPayload> = query({ data: PAYLOAD }),
  breaks: UseQueryResult<AgentRuleBreaksPayload> = query({ data: { runs: [] } }),
) {
  return render(
    <MemoryRouter>
      <AgentRulesTab slug="backend_implementer" agentName="Planner" rules={rules} breaks={breaks} />
    </MemoryRouter>,
  );
}

describe("Rules tab layout (R4, D2, D3, D4)", () => {
  it("lists two real tables with Rule, Stopped by, and Broken", () => {
    renderTab();
    const tables = screen.getAllByRole("table");
    expect(tables).toHaveLength(2);
    expect(screen.getByRole("heading", { name: "This agent's rules" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Rules every agent has" })).toBeInTheDocument();
    for (const table of tables) {
      const headers = within(table)
        .getAllByRole("columnheader")
        .map((h) => (h.textContent ?? "").replace(/[↑↓]/g, "").trim());
      expect(headers).toEqual(expect.arrayContaining(["Rule", "Stopped by", "Broken"]));
    }
  });

  it("prints the stopper copy or Nothing, and wraps rule text", () => {
    renderTab();
    expect(screen.getByText("Path-scope settlement")).toBeInTheDocument();
    expect(screen.getByText("Nothing")).toBeInTheDocument();
    expect(screen.getByText("Needs a reviewer")).toBeInTheDocument();
    expect(screen.getByText("Shared-stash hook")).toBeInTheDocument();
    const rule = screen.getByText("Write only under server/");
    expect(rule.closest("td, th")).not.toBeNull();
  });

  it("sorts Broken descending by default with Not measured last", () => {
    renderTab();
    const own = screen.getAllByRole("table")[0];
    const labels = within(own)
      .getAllByRole("row")
      .slice(1)
      .map((row) => within(row).getAllByRole("cell").find((cell) => cell.dataset.label === "Broken")?.textContent);
    expect(labels[0]).toMatch(/0 of 4 runs/);
    expect(labels.at(-1)).toMatch(/Not measured/);
  });

  it("sorts Rule and Broken, and leaves Stopped by unsorted", async () => {
    renderTab();
    const own = screen.getAllByRole("table")[0];
    expect(within(own).getByRole("button", { name: "Rule" })).toBeInTheDocument();
    expect(within(own).getByRole("button", { name: "Broken" })).toBeInTheDocument();
    expect(within(own).queryByRole("button", { name: "Stopped by" })).toBeNull();
  });
});

describe("guards and fallback gaps (R5, D5)", () => {
  it("offers Does not hold on Codex and opens WhyDialog with the registry reason", async () => {
    renderTab();
    const button = screen.getByRole("button", { name: /Does not hold on Codex/ });
    expect(screen.queryByText("codex exec is given no pre-command hook")).not.toBeInTheDocument();
    await userEvent.click(button);
    expect(screen.getByRole("dialog", { name: "Shared-stash hook" })).toHaveTextContent(
      "codex exec is given no pre-command hook",
    );
  });

  it("has no off switch on a guard or a folder limit", () => {
    renderTab();
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByRole("button", { name: /turn off|disable/i })).toBeNull();
  });
});

describe("broken counts (R7, D6)", () => {
  it("prints N of M runs, allows 0 of M, and never a bare 0", () => {
    renderTab();
    expect(screen.getByText("2 of 10 runs")).toBeInTheDocument();
    expect(screen.getByText("0 of 4 runs")).toBeInTheDocument();
    expect(screen.getAllByText("Not measured").length).toBeGreaterThan(0);
    expect(screen.queryByText(/^0$/)).toBeNull();
  });

  it("makes a positive count a button named for the runs it opens", () => {
    renderTab();
    expect(screen.getByRole("button", { name: "Show the 2 runs that broke this rule" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Show the 0 runs/ })).toBeNull();
  });
});

describe("broken-runs dialog (R9, D7)", () => {
  const RUNS = {
    runs: [
      {
        run_id: "r2",
        run_code: "NEW-1",
        finished_at: "2026-12-29T12:00:00Z",
        did: "Ran git stash",
        href: "/tickets/lg-thing-12/timeline",
        link_label: "Make the thing",
      },
      {
        run_id: "r1",
        run_code: "CHAT-1",
        finished_at: "2026-12-28T12:00:00Z",
        did: "Ran git stash",
        href: "/chat",
        link_label: "Chat",
      },
      {
        run_id: "r0",
        run_code: "BT-1",
        finished_at: "2026-12-27T12:00:00Z",
        did: "Ran git stash",
        href: "/branch-triage",
        link_label: "Branch triage",
      },
    ],
  };

  it("opens a ModalShell titled Runs that broke this rule, newest first", async () => {
    renderTab(query({ data: PAYLOAD }), query({ data: RUNS }));
    await userEvent.click(screen.getByRole("button", { name: "Show the 2 runs that broke this rule" }));
    const dialog = screen.getByRole("dialog", { name: "Runs that broke this rule" });
    expect(dialog).toHaveTextContent("Do not git stash");
    const items = within(dialog).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("NEW-1");
    expect(within(dialog).getByRole("link", { name: "Make the thing" })).toHaveAttribute(
      "href",
      "/tickets/lg-thing-12/timeline",
    );
    expect(within(dialog).getByRole("link", { name: "Chat" })).toHaveAttribute("href", "/chat");
    expect(within(dialog).getByRole("link", { name: "Branch triage" })).toHaveAttribute(
      "href",
      "/branch-triage",
    );
    expect(within(dialog).getByRole("button", { name: "Close" })).toBeInTheDocument();
  });

  it("shows loading copy and keeps Close available", async () => {
    renderTab(query({ data: PAYLOAD }), query({ isPending: true }));
    await userEvent.click(screen.getByRole("button", { name: "Show the 2 runs that broke this rule" }));
    expect(screen.getByText("Loading the runs that broke this rule…")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Close" })).toBeEnabled();
  });

  it("shows a retryable error inside the dialog", async () => {
    const refetch = jest.fn().mockResolvedValue(undefined);
    renderTab(query({ data: PAYLOAD }), query({ isError: true, error: new Error("boom"), refetch }));
    await userEvent.click(screen.getByRole("button", { name: "Show the 2 runs that broke this rule" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Those runs didn’t load");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(refetch).toHaveBeenCalled();
  });
});

describe("Needs a reviewer (R10, D4)", () => {
  it("offers no Enforce action and no check toggle on a reviewer-only row", () => {
    renderTab();
    const row = screen.getByText("Never assume missing behavior.").closest("tr")!;
    expect(within(row).queryByRole("button", { name: /enforce/i })).toBeNull();
    expect(within(row).queryByRole("switch")).toBeNull();
    expect(within(row).queryByRole("link", { name: /enforce/i })).toBeNull();
  });
});

describe("five states (R12, D10)", () => {
  it("shows a list skeleton while rules load", () => {
    renderTab(query({ isPending: true }));
    expect(screen.getByTestId("pane-skeleton")).toBeInTheDocument();
    expect(screen.getByText("Loading this agent's rules…")).toBeInTheDocument();
  });

  it("names an empty own table separately from an empty every-agent table", () => {
    renderTab(query({ data: { own_rules: [], every_agent_rules: [STASH] } }));
    expect(screen.getByText("This agent has no rules of its own.")).toBeInTheDocument();
    cleanup();
    renderTab(query({ data: { own_rules: [FOLDER], every_agent_rules: [] } }));
    expect(screen.getByText("No rules that every agent has.")).toBeInTheDocument();
  });

  it("says how many past runs its counts leave out", () => {
    renderTab(query({ data: { own_rules: [FOLDER], every_agent_rules: [], unmeasured_runs: 1 } }));
    expect(screen.getByRole("status")).toHaveTextContent("1 past run is not measured yet, so rule-break counts may be low.");
  });

  it("offers Try again when both tables are empty after a fill", async () => {
    const refetch = jest.fn().mockResolvedValue(undefined);
    renderTab(query({ data: { own_rules: [], every_agent_rules: [] }, refetch }));
    expect(screen.getByText(/No rules stored for this agent/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(refetch).toHaveBeenCalled();
  });

  it("reports a failed load with Try again and no dismiss", async () => {
    const refetch = jest.fn().mockResolvedValue(undefined);
    renderTab(query({ isError: true, error: new Error("boom"), refetch }));
    expect(screen.getByRole("alert")).toHaveTextContent("This agent’s rules didn’t load");
    expect(screen.queryByRole("button", { name: /dismiss/i })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(refetch).toHaveBeenCalled();
  });
});

describe("keyboard (R13, D12)", () => {
  it("opens the dialog from the count and returns focus on Escape", async () => {
    const user = userEvent.setup();
    renderTab(
      query({ data: PAYLOAD }),
      query({
        data: {
          runs: [
            {
              run_id: "r2",
              run_code: "NEW-1",
              finished_at: "2026-12-29T12:00:00Z",
              did: "Ran git stash",
              href: "/chat",
              link_label: "Chat",
            },
          ],
        },
      }),
    );
    const count = screen.getByRole("button", { name: "Show the 2 runs that broke this rule" });
    count.focus();
    await user.keyboard("{Enter}");
    expect(screen.getByRole("dialog", { name: "Runs that broke this rule" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(count).toHaveFocus();
  });
});

describe("375px and stacked rows (R12, D13)", () => {
  it("labels each cell for the stacked layout and wraps rule text", () => {
    renderTab();
    const cell = screen.getByText("Write only under server/").closest("[data-label], td, th");
    expect(cell).not.toBeNull();
    const own = screen.getAllByRole("table")[0];
    const labelled = own.querySelector("[data-label]");
    expect(labelled).not.toBeNull();
  });

  it("keeps gap labels and broken counts on one line so the column cannot squeeze them", () => {
    expect(RULES_CSS).toMatch(/\.agent-rules-gap\s*,\s*\.agent-rules-count\s*\{[^}]*white-space:\s*nowrap/);
    expect(RULES_CSS).toMatch(/\.agent-rules-gap\s*,\s*\.agent-rules-count\s*\{[^}]*overflow:\s*hidden/);
    expect(RULES_CSS).toMatch(/\.agent-rules-gap\s*,\s*\.agent-rules-count\s*\{[^}]*text-overflow:\s*ellipsis/);
    expect(RULES_CSS).toMatch(/\.agent-rules-count\s*\{[^}]*white-space:\s*nowrap/);
  });
});
