import type { UseQueryResult } from "@tanstack/react-query";
import { screen } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { join } from "node:path";

import type {
  CIStatus,
  WorkspacePullRequest,
  WorkspacePullRequests,
} from "../../../api/workspaceDashboardApi";
import { renderWithRouter } from "../../../test/renderWithRouter";
import { PullRequestsSection } from "../PullRequestsSection";

/**
 * The Checks column answers "did my code fail, or did GitHub never run it?"
 * (lg-carry-product-3563, criterion 5 and design decisions D1, D2, D10, D11).
 *
 * 15 of the 28 reds this column called `Failing` since 2026-12-28T18:04 were
 * never run (measured read-only on the live database, ui-design D2). Red in this
 * column means "your code failed" and nothing else.
 *
 * `NEVER_STARTED` is a plain literal, narrowed from the stand-in double cast
 * once `CIStatus` gained the member: a cast that outlives the member it stood
 * in for is a test that has stopped checking the union.
 */
const NEVER_STARTED: CIStatus = "never_started";
const NOW = new Date("2026-12-28T19:00:00Z");

function row(ci: CIStatus, overrides: Partial<WorkspacePullRequest> = {}): WorkspacePullRequest {
  return {
    pull_request: {
      number: 86,
      url: "https://github.com/laazer/loremaker/pull/86",
      title: "Carry a product",
      state: "open",
      is_draft: false,
      base: "main",
      head: "feature",
      additions: 1,
      deletions: 0,
      changed_files: 1,
      review: "review_required",
      has_conflicts: false,
      checks: [
        { name: "Server", outcome: "failing", url: "" },
        { name: "Client", outcome: "failing", url: "" },
        { name: "Gates (PR diff)", outcome: "failing", url: "" },
      ],
      body: "",
    },
    ci,
    author: "laazer",
    created_at: "2026-12-28T18:00:00Z",
    updated_at: "2026-12-28T18:05:00Z",
    tier: "to_review",
    review_rank: 1,
    files_truncated: false,
    tickets: [],
    overlaps: [],
    ...overrides,
  } as unknown as WorkspacePullRequest;
}

function render(rows: WorkspacePullRequest[]) {
  const data: WorkspacePullRequests = {
    workspace_slug: "loremaker",
    pull_requests: rows,
    listing_state: "complete",
  } as WorkspacePullRequests;
  const query = {
    data,
    isPending: false,
    isFetching: false,
    isError: false,
    error: null,
    refetch: jest.fn(),
  } as unknown as UseQueryResult<WorkspacePullRequests>;
  return renderWithRouter(<PullRequestsSection query={query} now={NOW} />);
}

function checksCell(): HTMLElement {
  const cell = document.querySelector('td[data-label="Checks"] span');
  if (!cell) throw new Error("the Checks column has no cell");
  return cell as HTMLElement;
}

describe("the Checks column on a check run GitHub refused", () => {
  it("reads Never ran, never Failing (D1)", () => {
    render([row(NEVER_STARTED)]);
    expect(checksCell()).toHaveTextContent("Never ran");
    expect(screen.queryByText("Failing")).toBeNull();
  });

  it("wears the amber already used for No checks, not red (D2)", () => {
    render([row(NEVER_STARTED)]);
    // The signature move: amber already means "nothing usable ran". A new tone
    // would be a fourth thing to learn for a state the column has a colour for.
    expect(checksCell()).toHaveClass("wsd-ci--never_started");
    expect(checksCell()).not.toHaveClass("wsd-ci--failing");
  });

  it("carries no tooltip, no title and no popover (D10)", () => {
    render([row(NEVER_STARTED)]);
    // A reason only a mouse can reach is a reason this tool's operator cannot
    // read. The card carries the reason; the cell's job is to stop the false red.
    expect(checksCell()).not.toHaveAttribute("title");
    expect(checksCell().querySelector("button")).toBeNull();
  });

  it("still reads Failing for a check that ran and failed", () => {
    render([row("failing")]);
    expect(checksCell()).toHaveTextContent("Failing");
    expect(checksCell()).toHaveClass("wsd-ci--failing");
  });

  it("still reads No checks when GitHub reported none", () => {
    const none = row(NEVER_STARTED);
    (none.pull_request as { checks: unknown[] }).checks = [];
    render([none]);
    // "Nothing was reported" and "GitHub refused what it reported" are different
    // facts; the existing empty reading wins because there is no check to refuse.
    expect(checksCell()).toHaveTextContent("No checks");
  });

  it("renders the refusal as a row, never as the section's error state (D9)", () => {
    render([row(NEVER_STARTED)]);
    // GitHub answered — it answered "I refused". Putting a Try again button on
    // something no retry can change is the loop this ticket exists to stop.
    expect(screen.queryByRole("button", { name: /try again/i })).toBeNull();
    expect(screen.queryByText(/didn’t load/i)).toBeNull();
  });
});

describe("the stylesheet", () => {
  /**
   * jsdom loads no stylesheet, so the class assertion above proves the element
   * asks for a tone and not that one exists. This reads the rule itself.
   */
  const css = readFileSync(
    join(__dirname, "..", "..", "..", "pages", "WorkspaceDashboardPage.css"),
    "utf8",
  );

  it("gives .wsd-ci--never_started the amber var(--aml), beside .wsd-ci--none", () => {
    const rule = css.match(/\.wsd-ci--never_started[^{]*\{[^}]*\}/);
    expect(rule).not.toBeNull();
    expect(rule?.[0]).toContain("var(--aml)");
    expect(rule?.[0]).not.toContain("var(--rdl)");
  });

  it("adds no motion to the cell (D11)", () => {
    // Motion shows a change of state; this is a text swap inside a table already
    // on screen. Written so a missing rule fails the test above and not this one.
    const rule = css.match(/\.wsd-ci--never_started[^{]*\{[^}]*\}/)?.[0] ?? "";
    expect(rule).not.toMatch(/transition|animation/);
  });
});
