/**
 * The question, the summary line, the list, and nothing that starts or stops.
 *
 * `lg-hive-workplace-900`, requirements **R8-b/c**, **R10**, **R11**, **R12**.
 * The Floor answers "who is working right now, and which of them is stuck
 * waiting for me?" and it answers it read-only — the controls that start and
 * stop lanes are on Lanes, and a read-only surface that grows a Retry or a
 * Cancel has stopped answering its question.
 *
 * Written before the view exists.
 */

import { within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  activeRun,
  activeRuns,
  ago,
  characters,
  floor,
  queue,
  renderFloor,
  rows,
} from "./floorHarness";

jest.mock("../../../state/QueueStatusContext", () => ({
  ...jest.requireActual("../../../state/QueueStatusContext"),
  useQueueStatus: jest.fn(),
}));

const QUESTION = "Who is working right now, and which of them is stuck waiting for you?";

function squash(text: string): string {
  return text.replace(/\s+/g, " ").trim().toLowerCase();
}

describe("the question is in the view's own DOM (R10-a)", () => {
  it("renders the question verbatim, whitespace- and case-insensitively", () => {
    queue({ activeRuns: activeRuns(2) });
    const { container } = renderFloor();

    expect(squash(floor(container).textContent ?? "")).toContain(squash(QUESTION));
  });

  it("renders it at zero runs too", () => {
    // A heading only drawn beside data is not the surface's question.
    queue({ activeRuns: [] });
    const { container } = renderFloor();

    expect(squash(floor(container).textContent ?? "")).toContain(squash(QUESTION));
  });
});

describe("the view takes no write action (R10-b)", () => {
  it("names every control it draws, and nothing that changes anything", () => {
    queue({ activeRuns: activeRuns(12) });
    const { container } = renderFloor();

    const controls = [
      ...floor(container).querySelectorAll<HTMLElement>(
        'button, a[href], [role="button"]',
      ),
    ];

    expect(controls.length).toBeGreaterThan(0);
    for (const control of controls) {
      const name = control.getAttribute("aria-label") ?? control.textContent ?? "";
      expect(name.trim()).not.toBe("");
      expect(name).not.toMatch(/start|stop|pause|retry|cancel|requeue|resume/i);
    }
  });

  it("draws only rows, characters and the awaiting jump at 12 runs", () => {
    queue({ activeRuns: activeRuns(12) });
    const { container } = renderFloor();

    const controls = [
      ...floor(container).querySelectorAll<HTMLElement>('button, a[href], [role="button"]'),
    ];
    const accounted = new Set([
      ...rows(container),
      ...characters(container),
      ...floor(container).querySelectorAll('[data-testid="floor-awaiting-jump"]'),
      ...floor(container).querySelectorAll("a[href]"),
    ]);

    expect(controls.filter((control) => !accounted.has(control))).toEqual([]);
  });
});

describe("the summary line (R11)", () => {
  it("counts running runs and awaiting-plus-blocked ones (R11-a)", () => {
    // 7 running, 2 awaiting, 1 blocked, 1 finished, 1 unknown.
    const runs = [
      ...Array.from({ length: 7 }, (_, n) =>
        activeRun({ run_id: `r-${n}`, ticket_id: `t-${n}`, status: "running" }),
      ),
      activeRun({ run_id: "a-1", ticket_id: "ta-1", status: "awaiting_permission" }),
      activeRun({ run_id: "a-2", ticket_id: "ta-2", status: "awaiting_permission" }),
      activeRun({ run_id: "b-1", ticket_id: "tb-1", status: "blocked" }),
      activeRun({ run_id: "f-1", ticket_id: "tf-1", status: "succeeded" }),
      activeRun({ run_id: "u-1", ticket_id: "tu-1", status: "who_knows" }),
    ];
    queue({ activeRuns: runs });
    const { container } = renderFloor();

    const summary = floor(container).querySelector('[data-testid="floor-summary"]')!;
    expect(squash(summary.textContent ?? "")).toContain("7 running · 3 awaiting you");
  });

  it("reads zero running and zero awaiting on an empty feed", () => {
    // Neither count is hidden when zero: "0 running · 0 awaiting you" is a
    // legitimate reading and part of what distinguishes empty from error.
    queue({ activeRuns: [] });
    const { container } = renderFloor();

    const summary = floor(container).querySelector('[data-testid="floor-summary"]')!;
    expect(squash(summary.textContent ?? "")).toContain("0 running · 0 awaiting you");
  });

  it("does not count a finished or unknown run as awaiting you", () => {
    // Mutation guard: `total - running` gives 2 here and is wrong — "awaiting
    // you" is a claim about the operator, not about everything else.
    queue({
      activeRuns: [
        activeRun({ run_id: "f", ticket_id: "tf", status: "succeeded" }),
        activeRun({ run_id: "u", ticket_id: "tu", status: "nonsense" }),
      ],
    });
    const { container } = renderFloor();

    const summary = floor(container).querySelector('[data-testid="floor-summary"]')!;
    expect(squash(summary.textContent ?? "")).toContain("0 running · 0 awaiting you");
  });

  it("moves focus to the first awaiting-or-blocked row in feed order (R11-b)", async () => {
    queue({
      activeRuns: [
        activeRun({ run_id: "r-1", ticket_id: "t-1", status: "running" }),
        activeRun({ run_id: "b-1", ticket_id: "t-2", status: "blocked" }),
        activeRun({ run_id: "a-1", ticket_id: "t-3", status: "awaiting_permission" }),
      ],
    });
    const { container } = renderFloor();

    await userEvent.click(
      floor(container).querySelector<HTMLElement>('[data-testid="floor-awaiting-jump"]')!,
    );

    // The blocked run is earlier in the feed, so it is the first one.
    expect(document.activeElement).toBe(
      rows(container).find((row) => row.dataset.runId === "b-1"),
    );
  });

  it("is disabled with neither awaiting nor blocked runs (R11-c)", () => {
    queue({ activeRuns: activeRuns(3) });
    const { container } = renderFloor();

    const jump = floor(container).querySelector<HTMLButtonElement>(
      '[data-testid="floor-awaiting-jump"]',
    )!;
    expect(jump).toBeDisabled();
  });

  it("is enabled when only a blocked run is present", () => {
    // Mutation guard: guarding on `awaiting` alone leaves a blocked run with
    // no way to reach it, and the line claiming "1 awaiting you".
    queue({
      activeRuns: [activeRun({ run_id: "b", ticket_id: "tb", status: "blocked" })],
    });
    const { container } = renderFloor();

    expect(
      floor(container).querySelector<HTMLButtonElement>('[data-testid="floor-awaiting-jump"]'),
    ).toBeEnabled();
  });
});

describe("the DOM list twin (R12)", () => {
  it("is a <ul> with one <li> per run, and no table anywhere (R12-a)", () => {
    queue({ activeRuns: activeRuns(12) });
    const { container } = renderFloor();

    const list = floor(container).querySelector('[data-testid="floor-list"]')!;
    expect(list.tagName).toBe("UL");
    expect(list.querySelectorAll(":scope > li")).toHaveLength(12);
    expect(floor(container).querySelector("table")).toBeNull();
    expect(floor(container).querySelector('[role="table"]')).toBeNull();
  });

  it("labels each row '<workspace> · <ticket title>'", () => {
    queue({
      activeRuns: [
        activeRun({ run_id: "r", ticket_id: "t", workspace_name: "blobert", ticket_title: "Fix the thing" }),
      ],
    });
    const { container } = renderFloor();

    expect(squash(rows(container)[0]!.textContent ?? "")).toContain("blobert · fix the thing");
  });

  it("shows exactly four text-bearing fields per row and no more (R12-b)", () => {
    queue({ activeRuns: activeRuns(12) });
    const { container } = renderFloor();

    for (const row of rows(container)) {
      const bearing = [...row.querySelectorAll("*")].filter(
        (el) =>
          el.children.length === 0 &&
          (el.textContent ?? "").trim() !== "" &&
          el.getAttribute("aria-hidden") !== "true",
      );
      expect(bearing).toHaveLength(4);
    }
  });

  it("keeps the elapsed time and staleness out of the visible row (R12-c)", () => {
    queue({
      activeRuns: [
        activeRun({ run_id: "r", ticket_id: "t", elapsed_seconds: 252, last_seen_at: ago(600_000) }),
      ],
    });
    const { container } = renderFloor();

    const row = rows(container)[0]!;
    expect(row.textContent).not.toMatch(/4m|252|stale/i);
    expect(row.getAttribute("aria-label")).toMatch(/4m/);
  });

  it("keeps the rows in the feed's order, not sorted (R12-d)", () => {
    // Descending ids on purpose: a list that re-sorts would come back
    // ascending and the office would shuffle against the feed.
    const runs = activeRuns(12).reverse();
    queue({ activeRuns: runs });
    const { container } = renderFloor();

    expect(rows(container).map((row) => row.dataset.runId)).toEqual(
      runs.map((run) => run.run_id),
    );
  });

  it("groups nothing and offers no filter at this volume", () => {
    // 12 rows is below the 50-row filter threshold, and the slot pool is
    // machine-wide, so there is no workspace filter to offer.
    queue({ activeRuns: activeRuns(12) });
    const { container } = renderFloor();

    expect(floor(container).querySelectorAll("ul")).toHaveLength(1);
    expect(
      floor(container).querySelectorAll(
        "input:not([type]), input[type='search'], input[type='text'], select",
      ),
    ).toHaveLength(0);
  });

  it("gives every row's workspace its own name", () => {
    queue({ activeRuns: activeRuns(12) });
    const { container } = renderFloor();

    const named = rows(container).map((row) => row.textContent ?? "");
    for (const workspace of ["loregarden", "blobert", "lore-eden"]) {
      expect(named.some((text) => text.includes(workspace))).toBe(true);
    }
  });
});

describe("more bodies than desks (R8-b, R8-c)", () => {
  // `runeplace` draws on the default layout, whose desk row is the ceiling.
  it("says how many have no desk, and still lists all of them", () => {
    queue({ activeRuns: activeRuns(15) });
    const { container } = renderFloor();

    expect(rows(container)).toHaveLength(15);
    expect(squash(floor(container).textContent ?? "")).toContain("without a desk");
  });

  it("says nothing about desks when every body has one", () => {
    queue({ activeRuns: activeRuns(5) });
    const { container } = renderFloor();

    expect(floor(container).textContent).not.toMatch(/without a desk/);
  });

  it("never truncates the list", () => {
    // No break, no slice, no truncation anywhere between the feed and the
    // list — the surplus count is the signal, not a shorter list.
    queue({ activeRuns: activeRuns(20) });
    const { container } = renderFloor();

    expect(rows(container)).toHaveLength(20);
  });
});

describe("the view is one surface, not a per-workspace slice", () => {
  it("shows every active workspace's runs together", () => {
    queue({ activeRuns: activeRuns(12) });
    const { container } = renderFloor();

    const list = within(floor(container));
    expect(list.getAllByTestId("floor-row")).toHaveLength(12);
  });
});
