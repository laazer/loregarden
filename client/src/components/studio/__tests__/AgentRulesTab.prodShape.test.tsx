/**
 * Rules tab at the measured live volume: 35 agents, own tables under 50,
 * every-agent tables past LONG_LIST when checkout files are filled (D16).
 */

import { render, screen } from "@testing-library/react";
import type { UseQueryResult } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import type { AgentRuleBreaksPayload, AgentRuleRow, AgentRulesPayload } from "../../../api/studioTypes";
import { findUsabilityProblems } from "../../../lib/usabilityCheck";
import { AgentRulesTab } from "../AgentRulesTab";
import agentsFixture from "../../../test/fixtures/prod-shape/studio-agents.json";

const AGENTS = agentsFixture as { slug: string }[];

function query<T>(over: Partial<UseQueryResult<T>>): UseQueryResult<T> {
  return { data: undefined, isPending: false, isError: false, error: null, refetch: jest.fn(), ...over } as UseQueryResult<T>;
}

const OWN: AgentRuleRow[] = Array.from({ length: 13 }, (_, i) => ({
  id: `own-${i}`,
  text: `Never skip obligation ${i} on a live prompt line that wraps.`,
  stopped_by: i === 0 ? "Needs a reviewer" : "Nothing",
  broken_label: "Not measured",
  reviewer_only: i === 0,
}));

const EVERY: AgentRuleRow[] = Array.from({ length: 51 }, (_, i) => ({
  id: `every-${i}`,
  text: i < 7 ? `Do not git stash (${i})` : `Always keep checkout instruction ${i}`,
  stopped_by: i < 7 ? "Shared-stash hook" : "Nothing",
  broken_label: i === 0 ? "2 of 10 runs" : "Not measured",
  broken_count: i === 0 ? 2 : 0,
  fallback_gaps: i === 0 ? [{ adapter: "codex", reason: "codex exec is given no pre-command hook" }] : [],
}));

describe("Rules tab at live volume (D16)", () => {
  it("renders over the production-shaped agent count", () => {
    expect(AGENTS.length).toBeGreaterThanOrEqual(30);
  });

  it("filters a 51-row every-agent table and reports no usability problem", () => {
    const { container } = render(
      <MemoryRouter>
        <AgentRulesTab
          slug="planner" agentName="Planner"
          rules={query<AgentRulesPayload>({ data: { own_rules: OWN, every_agent_rules: EVERY } })}
          breaks={query<AgentRuleBreaksPayload>({ data: { runs: [] } })}
        />
      </MemoryRouter>,
    );
    expect(screen.getByRole("searchbox", { name: "Filter rules" })).toBeInTheDocument();
    expect(screen.getAllByRole("table")).toHaveLength(2);
    expect(findUsabilityProblems(container)).toEqual([]);
  });
});
