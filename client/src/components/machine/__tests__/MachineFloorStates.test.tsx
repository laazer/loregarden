/**
 * Loading, empty, error over content, error with nothing, and the three
 * readings that are never each other.
 *
 * `lg-hive-workplace-900`, requirements **R17**–**R22**. The five states are
 * the thing a surface ships without and nobody notices, because it looks
 * finished. Here the three that look alike are kept apart by hand: empty is a
 * sentence naming zero runs over an office with nobody at the desks; error over
 * content is a dimmed office with a badge and one toast; and error with nothing
 * ever received is a full pane, because otherwise it renders as empty.
 *
 * Written before the view exists.
 */

import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  activeRun,
  activeRuns,
  ago,
  characters,
  floor,
  queue,
  renderFloor,
  rowFor,
  rows,
  NOW,
} from "./floorHarness";
import { navigateToTicket } from "../../../lib/useAppNavigation";
import { ApiError } from "../../../api/http";
import { pushToast } from "../../../state/toastStore";

jest.mock("../../../state/QueueStatusContext", () => ({
  ...jest.requireActual("../../../state/QueueStatusContext"),
  useQueueStatus: jest.fn(),
}));
jest.mock("../../../state/toastStore", () => ({
  ...jest.requireActual("../../../state/toastStore"),
  pushToast: jest.fn(),
}));
jest.mock("../../../lib/useAppNavigation", () => ({
  ...jest.requireActual("../../../lib/useAppNavigation"),
  navigateToTicket: jest.fn(),
}));

const mockToast = pushToast as jest.MockedFunction<typeof pushToast>;
const mockNavigate = navigateToTicket as jest.MockedFunction<typeof navigateToTicket>;

const EMPTY_SENTENCE = "No agents are running";

function squash(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

function furniture(container: HTMLElement): Element | null {
  return floor(container).querySelector('[data-testid="machine-floor-scene"]');
}

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers({ now: NOW });
});

afterEach(() => {
  jest.useRealTimers();
});

describe("loading (R17)", () => {
  it("draws the furniture, no characters and a three-row skeleton (R17-a)", () => {
    queue({ loading: true, error: null, activeRuns: [] });
    const { container } = renderFloor();

    expect(furniture(container)).not.toBeNull();
    expect(characters(container)).toHaveLength(0);
    const skeleton = floor(container).querySelector('[data-testid="pane-skeleton"]')!;
    expect(skeleton).not.toBeNull();
    expect(skeleton.querySelectorAll(".pane-skeleton-row")).toHaveLength(3);
  });

  it("draws no spinner (R17-a)", () => {
    // A spinner is a last resort, not a reflex: the floor's own shape is
    // known before the data lands.
    queue({ loading: true, error: null, activeRuns: [] });
    const { container } = renderFloor();

    expect(floor(container).querySelector('[role="progressbar"]')).toBeNull();
    expect(floor(container).querySelector('[class*="spinner"]')).toBeNull();
  });

  it("shows neither the empty sentence nor the stale badge (R17-b)", () => {
    queue({ loading: true, error: null, activeRuns: [] });
    const { container } = renderFloor();

    expect(floor(container).textContent).not.toContain(EMPTY_SENTENCE);
    expect(floor(container).querySelector('[data-testid="floor-stale-badge"]')).toBeNull();
  });

  it("shows no skeleton on a warm navigation (R17-c)", () => {
    // `QueueStatusProvider` is mounted above the layout, so arriving from
    // another page the runs are already held: `loading` is true and there is
    // nothing to wait for.
    queue({ loading: true, error: null, activeRuns: activeRuns(3) });
    const { container } = renderFloor();

    expect(floor(container).querySelector('[data-testid="pane-skeleton"]')).toBeNull();
    expect(characters(container)).toHaveLength(3);
    expect(rows(container)).toHaveLength(3);
  });
});

describe("empty (R18)", () => {
  beforeEach(() => {
    queue({ loading: false, error: null, activeRuns: [] });
  });

  it("says what would be here and how to get one, verbatim (R18-a)", () => {
    const { container } = renderFloor();

    expect(squash(floor(container).textContent ?? "")).toContain(EMPTY_SENTENCE);
  });

  it("makes Lanes an anchor to /machine/lanes (R18-a)", () => {
    const { container } = renderFloor();

    const link = floor(container).querySelector<HTMLAnchorElement>('a[href="/machine/lanes"]')!;
    expect(link).not.toBeNull();
    expect(link.textContent).toContain("Lanes");
  });

  it("draws the furniture with nobody at the desks (R18-c)", () => {
    const { container } = renderFloor();

    expect(furniture(container)).not.toBeNull();
    expect(characters(container)).toHaveLength(0);
  });

  it("shows no stale badge, is not dimmed, and pushes no toast (R18-b)", () => {
    const { container } = renderFloor();

    expect(floor(container).querySelector('[data-testid="floor-stale-badge"]')).toBeNull();
    expect(furniture(container)!.className).not.toMatch(/stale|dimmed/);
    expect(mockToast).not.toHaveBeenCalled();
  });

  it("still reads the summary line, at zero", () => {
    const { container } = renderFloor();

    expect(squash(floor(container).textContent ?? "")).toContain("0 running · 0 awaiting you");
  });
});

describe("error over existing content (R19)", () => {
  const WITH_RUNS = activeRuns(3);

  it("toasts once on the transition and not again on re-render (R19-a)", () => {
    // The fallback polls every 5s; a toast per poll is its own defect.
    queue({ error: null, activeRuns: WITH_RUNS });
    const { rerender } = renderFloor();
    expect(mockToast).not.toHaveBeenCalled();

    queue({ error: "Network request failed", activeRuns: WITH_RUNS });
    rerender(undefined as never);
    expect(mockToast).toHaveBeenCalledTimes(1);

    for (let n = 0; n < 3; n += 1) rerender(undefined as never);
    expect(mockToast).toHaveBeenCalledTimes(1);
  });

  it("names the floor in the toast", () => {
    queue({ error: null, activeRuns: WITH_RUNS });
    const { rerender } = renderFloor();
    queue({ error: "Network request failed", activeRuns: WITH_RUNS });
    rerender(undefined as never);

    const message = JSON.stringify(mockToast.mock.calls[0]);
    expect(message).toMatch(/floor|Network request failed/i);
  });

  it("toasts again after a success and a second failure (R19-a)", () => {
    queue({ error: "boom", activeRuns: WITH_RUNS });
    const { rerender } = renderFloor();
    expect(mockToast).toHaveBeenCalledTimes(1);

    queue({ error: null, activeRuns: WITH_RUNS });
    rerender(undefined as never);
    queue({ error: "boom again", activeRuns: WITH_RUNS });
    rerender(undefined as never);

    expect(mockToast).toHaveBeenCalledTimes(2);
  });

  it("badges the last successful update time, and it does not move (R19-b)", () => {
    queue({ error: null, activeRuns: WITH_RUNS });
    const { container, rerender } = renderFloor();

    queue({ error: "boom", activeRuns: WITH_RUNS });
    rerender(undefined as never);
    const badge = floor(container).querySelector('[data-testid="floor-stale-badge"]')!;
    const first = badge.textContent ?? "";

    expect(first).toMatch(/^Stale — last updated \d{2}:\d{2}:\d{2}$/);

    act(() => {
      jest.advanceTimersByTime(30_000);
    });
    rerender(undefined as never);

    expect(
      floor(container).querySelector('[data-testid="floor-stale-badge"]')!.textContent,
    ).toBe(first);
  });

  it("does not make the badge a live region (R19-b)", () => {
    // `StaleReadNotice`'s docblock: repeating text in a 5s live region denies
    // a screen-reader user the surface.
    queue({ error: "boom", activeRuns: WITH_RUNS });
    const { container } = renderFloor();

    const badge = floor(container).querySelector('[data-testid="floor-stale-badge"]')!;
    expect(badge.getAttribute("role")).not.toBe("status");
    expect(badge.getAttribute("role")).not.toBe("alert");
    expect(badge.getAttribute("aria-live")).toBeNull();
  });

  it("renders every character's activity as no current activity (R19-c)", () => {
    // A stalled feed must not read as three busy agents.
    queue({ error: "boom", activeRuns: WITH_RUNS });
    const { container } = renderFloor();

    const activities = [
      ...floor(container).querySelectorAll('[data-testid="floor-character-activity"]'),
    ];
    expect(activities).toHaveLength(3);
    for (const activity of activities) {
      expect(squash(activity.textContent ?? "")).toBe("no current activity");
    }
  });

  it("gives no character a working or walking motion class (R19-c)", () => {
    queue({ error: "boom", activeRuns: WITH_RUNS });
    const { container } = renderFloor();

    for (const character of characters(container)) {
      expect(character.className).not.toMatch(/working|walking/);
    }
  });

  it("dims the floor and leaves the rows activatable (R19-d)", async () => {
    jest.useRealTimers();
    queue({ error: "boom", activeRuns: WITH_RUNS });
    const { container } = renderFloor();

    expect(furniture(container)!.className).toMatch(/stale|dimmed/);

    await userEvent.click(rowFor(container, "run-0"));
    expect(mockNavigate).toHaveBeenCalledWith("ticket-0");
  });

  it("keeps the empty sentence out of the error state", () => {
    // Error and empty must not be the same pixel.
    queue({ error: "boom", activeRuns: WITH_RUNS });
    const { container } = renderFloor();

    expect(floor(container).textContent).not.toContain(EMPTY_SENTENCE);
  });
});

describe("error with nothing ever received (R20)", () => {
  const reload = jest.fn(async () => {});

  beforeEach(() => {
    queue({
      loading: false,
      error: "HTTP 500",
      failure: new ApiError(500, "HTTP 500"),
      reload,
      activeRuns: [],
    });
  });

  it("takes a full pane in a role=alert region, naming the error (R20-a)", () => {
    const { container } = renderFloor();

    const alert = floor(container).querySelector('[role="alert"]')!;
    expect(alert).not.toBeNull();
    expect(alert.textContent).toContain("The floor didn’t load");
    expect(alert.textContent).not.toContain("HTTP 500");
  });

  it("reads again from the pane, and does not repeat the failure as a toast", async () => {
    jest.useRealTimers();
    renderFloor();

    expect(mockToast).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("renders neither the floor nor the list (R20-a)", () => {
    const { container } = renderFloor();

    expect(furniture(container)).toBeNull();
    expect(floor(container).querySelector('[data-testid="floor-list"]')).toBeNull();
  });

  it("does not render the empty sentence (R20-b)", () => {
    // Without this arm a cold failure renders as a dimmed empty office with a
    // badge, which is exactly what empty must be distinguishable from.
    const { container } = renderFloor();

    expect(floor(container).textContent).not.toContain(EMPTY_SENTENCE);
  });

  it("does not render the stale badge either", () => {
    const { container } = renderFloor();

    expect(floor(container).querySelector('[data-testid="floor-stale-badge"]')).toBeNull();
  });

  it("gives way to the floor on a successful read (R20-c)", () => {
    const { container, rerender } = renderFloor();
    expect(floor(container).querySelector('[role="alert"]')).not.toBeNull();

    queue({ loading: false, error: null, activeRuns: activeRuns(2) });
    rerender(undefined as never);

    expect(floor(container).querySelector('[role="alert"]')).toBeNull();
    expect(rows(container)).toHaveLength(2);
  });

  it("does not take the full pane once a read has succeeded (R19 vs R20)", () => {
    // The warm/cold boundary: a failure *after* content is R19's dimmed floor,
    // not a pane that throws away data the operator can still read.
    queue({ loading: false, error: null, activeRuns: activeRuns(2) });
    const { container, rerender } = renderFloor();

    queue({ loading: false, error: "boom", activeRuns: [] });
    rerender(undefined as never);

    expect(floor(container).querySelector('[role="alert"]')).toBeNull();
  });
});

describe("unknown, stale and idle are three things (R21)", () => {
  const UNKNOWN = activeRun({
    run_id: "run-unknown",
    ticket_id: "t-u",
    agent_name: "",
    agent_id: "",
    last_seen_at: null,
  });
  const STALE = activeRun({
    run_id: "run-stale",
    ticket_id: "t-s",
    last_seen_at: ago(6 * 60_000),
  });
  const IDLE = activeRun({
    run_id: "run-idle",
    ticket_id: "t-i",
    status: "queued",
    last_seen_at: ago(30_000),
  });

  function activityOf(container: HTMLElement, runId: string): HTMLElement {
    return rowFor(container, runId).querySelector<HTMLElement>(
      '[data-testid="floor-row-activity"]',
    )!;
  }

  it("renders an em-dash for unknown, and says unknown in the label (R21-a)", () => {
    queue({ activeRuns: [UNKNOWN] });
    const { container } = renderFloor();

    expect(squash(activityOf(container, "run-unknown").textContent ?? "")).toBe("—");
    expect(rowFor(container, "run-unknown").getAttribute("aria-label")).toContain("unknown");
  });

  it("badges the unknown run's character (R21-a)", () => {
    queue({ activeRuns: [UNKNOWN] });
    const { container } = renderFloor();

    expect(
      floor(container).querySelector('[data-testid="floor-unknown-badge"]'),
    ).not.toBeNull();
  });

  it("renders no current activity for stale, with no pose and no badge (R21-b)", () => {
    queue({ activeRuns: [STALE] });
    const { container } = renderFloor();

    expect(squash(activityOf(container, "run-stale").textContent ?? "")).toBe(
      "no current activity",
    );
    const character = characters(container)[0]!;
    expect(character.className).not.toMatch(/working|walking/);
    expect(floor(container).querySelector('[data-testid="floor-unknown-badge"]')).toBeNull();
  });

  it("renders idle in normal text for a real reading of nothing (R21-c)", () => {
    queue({ activeRuns: [IDLE] });
    const { container } = renderFloor();

    const activity = activityOf(container, "run-idle");
    expect(squash(activity.textContent ?? "")).toBe("idle");
    expect(activity.className).not.toMatch(/unknown|italic/);
  });

  it("gives the three readings three distinct (text, class) pairs (R21-d)", () => {
    queue({ activeRuns: [UNKNOWN, STALE, IDLE] });
    const { container } = renderFloor();

    const pairs = ["run-unknown", "run-stale", "run-idle"].map((runId) => {
      const activity = activityOf(container, runId);
      return `${squash(activity.textContent ?? "")}|${activity.className}`;
    });

    expect(new Set(pairs).size).toBe(3);
  });

  it("never renders unknown as a zero or as idle", () => {
    // The specific collapse this exists to prevent: "no value" rendered as a
    // real reading of nothing.
    queue({ activeRuns: [UNKNOWN] });
    const { container } = renderFloor();

    const text = squash(activityOf(container, "run-unknown").textContent ?? "");
    expect(text).not.toBe("idle");
    expect(text).not.toBe("0");
    expect(text).not.toBe("");
  });

  it("does not badge a stale or idle character as unknown", () => {
    queue({ activeRuns: [STALE, IDLE] });
    const { container } = renderFloor();

    expect(floor(container).querySelectorAll('[data-testid="floor-unknown-badge"]'))
      .toHaveLength(0);
  });
});
