/**
 * Adversarial cover for the Rules tab. Each case names the wrong
 * implementation that would still pass a shallower assertion.
 */

import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { UseQueryResult } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import type { AgentRuleBreaksPayload, AgentRuleRow, AgentRulesPayload } from "../../../api/studioTypes";
import { findUsabilityProblems } from "../../../lib/usabilityCheck";
import { AgentRulesTab } from "../AgentRulesTab";

function query<T>(over: Partial<UseQueryResult<T>>): UseQueryResult<T> {
  return { data: undefined, isPending: false, isError: false, error: null, refetch: jest.fn(), ...over } as UseQueryResult<T>;
}

const LONG: AgentRuleRow[] = Array.from({ length: 51 }, (_, i) => ({
  id: `r${i}`,
  text: `Rule ${String(i).padStart(2, "0")}`,
  stopped_by: "Nothing",
  broken_label: i === 0 ? "3 of 9 runs" : "Not measured",
  broken_count: i === 0 ? 3 : 0,
  source_kind: "checkout_file",
}));

function renderTab(payload: AgentRulesPayload, breaks?: AgentRuleBreaksPayload) {
  return render(
    <MemoryRouter>
      <AgentRulesTab
        slug="planner" agentName="Planner"
        rules={query<AgentRulesPayload>({ data: payload })}
        breaks={query<AgentRuleBreaksPayload>({ data: breaks ?? { runs: [] } })}
      />
    </MemoryRouter>,
  );
}

describe("wrong implementations the first suite would miss", () => {
  it("does not print a bare 0 for an unmeasured rule — mutation: treating missing M as zero", () => {
    renderTab({
      own_rules: [{ id: "a", text: "Never skip hooks.", stopped_by: "Nothing", broken_label: "Not measured" }],
      every_agent_rules: [],
    });
    const row = screen.getByText("Never skip hooks.").closest("tr")!;
    expect(within(row).getByText("Not measured")).toBeInTheDocument();
    expect(within(row).queryByText("0")).toBeNull();
    expect(within(row).queryByText("0 of 0 runs")).toBeNull();
  });

  it("does not open a dialog from a measured 0 of M — mutation: treating any count as clickable", async () => {
    renderTab({
      own_rules: [
        {
          id: "z",
          text: "Write only under server/",
          stopped_by: "Path-scope settlement",
          broken_label: "0 of 4 runs",
          broken_count: 0,
        },
      ],
      every_agent_rules: [],
    });
    expect(screen.queryByRole("button", { name: /broke this rule/ })).toBeNull();
    await userEvent.click(screen.getByText("0 of 4 runs"));
    expect(screen.queryByRole("dialog", { name: "Runs that broke this rule" })).toBeNull();
  });

  it("shows Filter rules only when a table has more than 50 rows — mutation: always-on filter", () => {
    renderTab({ own_rules: LONG.slice(0, 3), every_agent_rules: LONG.slice(0, 3) });
    expect(screen.queryByRole("searchbox", { name: "Filter rules" })).toBeNull();
    cleanup();
    renderTab({ own_rules: LONG.slice(0, 3), every_agent_rules: LONG });
    expect(screen.getByRole("searchbox", { name: "Filter rules" })).toBeInTheDocument();
  });

  it("pages the dialog after 50 rows — mutation: dumping every planner break at once", async () => {
    const runs = Array.from({ length: 51 }, (_, i) => ({
      run_id: `id-${i}`,
      run_code: `RUN-${i}`,
      finished_at: `2026-12-29T12:${String(i).padStart(2, "0")}:00Z`,
      did: "Ran git stash",
      href: "/chat",
      link_label: "Chat",
    }));
    renderTab(
      {
        own_rules: [],
        every_agent_rules: [
          {
            id: "g",
            text: "Do not git stash",
            stopped_by: "Shared-stash hook",
            broken_label: "51 of 51 runs",
            broken_count: 51,
          },
        ],
      },
      { runs },
    );
    await userEvent.click(screen.getByRole("button", { name: "Show the 51 runs that broke this rule" }));
    const dialog = screen.getByRole("dialog", { name: "Runs that broke this rule" });
    expect(within(dialog).getAllByRole("listitem")).toHaveLength(50);
    await userEvent.click(within(dialog).getByRole("button", { name: "Show more" }));
    expect(within(dialog).getAllByRole("listitem")).toHaveLength(51);
  });

  it("does not print the fallback-gap reason on the row — mutation: putting machine text on the page", () => {
    renderTab({
      own_rules: [],
      every_agent_rules: [
        {
          id: "g",
          text: "Do not git stash",
          stopped_by: "Shared-stash hook",
          broken_label: "Not measured",
          fallback_gaps: [{ adapter: "codex", reason: "codex exec is given no pre-command hook" }],
        },
      ],
    });
    expect(screen.queryByText("codex exec is given no pre-command hook")).toBeNull();
  });

  it("does not offer Enforce on a Needs a reviewer row — mutation: 3574's control leaking in", () => {
    renderTab({
      own_rules: [
        {
          id: "r",
          text: "Never assume missing behavior.",
          stopped_by: "Needs a reviewer",
          broken_label: "Not measured",
          reviewer_only: true,
        },
      ],
      every_agent_rules: [],
    });
    expect(screen.queryByRole("button", { name: /Enforce/ })).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("keeps the count that opened the dialog from being clicked again while it is open", async () => {
    renderTab(
      {
        own_rules: [],
        every_agent_rules: [
          {
            id: "g",
            text: "Do not git stash",
            stopped_by: "Shared-stash hook",
            broken_label: "2 of 10 runs",
            broken_count: 2,
          },
        ],
      },
      {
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
    );
    const count = screen.getByRole("button", { name: "Show the 2 runs that broke this rule" });
    await userEvent.click(count);
    expect(count).toBeDisabled();
  });

  it("reports no usability problem on a 51-row every-agent table", () => {
    const { container } = renderTab({ own_rules: LONG.slice(0, 2), every_agent_rules: LONG });
    expect(findUsabilityProblems(container)).toEqual([]);
  });

  it("prints stored Rule text as text, including markers the payload still carries — mutation: rendering markdown in the cell", () => {
    // R15: AgentRulesTab prints row.text as text and does not render markdown.
    // Criterion 9 is met by storing a stripped sentence; stripping only in the
    // cell would hide a stored marker from the operator and from this assertion.
    renderTab({
      own_rules: [
        {
          id: "md",
          text: "All tasks must be **independent** and call `fill_missing`.",
          stopped_by: "Nothing",
          broken_label: "Not measured",
        },
      ],
      every_agent_rules: [],
    });
    expect(
      screen.getByText("All tasks must be **independent** and call `fill_missing`."),
    ).toBeInTheDocument();
    expect(screen.queryByText("All tasks must be independent and call fill_missing.")).toBeNull();
  });

  it("links a ticketless run with neither chat surface as run_code text", async () => {
    renderTab(
      {
        own_rules: [],
        every_agent_rules: [
          {
            id: "g",
            text: "Do not git stash",
            stopped_by: "Shared-stash hook",
            broken_label: "1 of 1 runs",
            broken_count: 1,
          },
        ],
      },
      {
        runs: [
          {
            run_id: "r9",
            run_code: "ORPHAN-1",
            finished_at: "2026-12-29T12:00:00Z",
            did: "Ran git stash",
            href: null,
            link_label: null,
          },
        ],
      },
    );
    await userEvent.click(screen.getByRole("button", { name: "Show the 1 run that broke this rule" }));
    const dialog = screen.getByRole("dialog", { name: "Runs that broke this rule" });
    expect(within(dialog).getByText("ORPHAN-1")).toBeInTheDocument();
    expect(within(dialog).queryByRole("link", { name: "ORPHAN-1" })).toBeNull();
  });
});
