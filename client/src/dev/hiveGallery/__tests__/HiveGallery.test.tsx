/**
 * Behavioral & break-pass tests for the Hive scene gallery page (`HiveGallery.tsx`):
 * - F1: full replay with fake clock + fake timers, zero network requests, readout & feed checks
 * - F2: `findUsabilityProblems` returns `[]` on every case section
 * - F3: keyboard Tab order + per-case Replay restarts only that case and keeps focus
 * - F4: row click opens fixture JSON via `window.open`, never `RunLogModal` or `fetch`
 * - F5: D11 empty, out-of-bounds alert, and per-case error boundary isolation
 * - D2: `HiveGallery.tsx` has no per-case-id branching
 */

import fs from "node:fs";
import path from "node:path";

import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { STATUS_NOW_LINE, unknownActivity } from "../../../components/dashboard/hive/hiveMapText";
import { FEED_ROWS } from "../../../lib/hive/agentMap";
import { findUsabilityProblems } from "../../../lib/usabilityCheck";
import type { Clock } from "../../../lib/wallClock";
import { HiveGallery } from "../HiveGallery";
import { GALLERY_CASES, type GalleryCase } from "../cases";

function makeFakeClock(initialMs = 1_700_000_000_000): { clock: Clock; advance: (ms: number) => void } {
  let nowMs = initialMs;
  return {
    clock: { now: () => nowMs },
    advance(ms: number) {
      nowMs += ms;
      jest.advanceTimersByTime(ms);
    },
  };
}

function getReadoutValue(section: HTMLElement, term: string): string {
  const dl = section.querySelector("dl");
  if (!dl) throw new Error("Missing <dl> readout");
  const dts = Array.from(dl.querySelectorAll("dt"));
  const dt = dts.find((el) => el.textContent?.trim() === term);
  if (!dt) throw new Error(`Missing <dt>${term}</dt>`);
  const dd = dt.nextElementSibling;
  if (!dd || dd.tagName !== "DD") throw new Error(`Missing <dd> for ${term}`);
  return dd.textContent?.trim() ?? "";
}

function sectionFor(id: string): HTMLElement {
  const heading = document.getElementById(`case-${id}`);
  if (!heading) throw new Error(`Missing heading #case-${id}`);
  const section = heading.closest("section");
  if (!section) throw new Error(`Missing <section> for #case-${id}`);
  return section;
}

describe("HiveGallery (R-F, D1–D12)", () => {
  const origFetch = global.fetch;
  const origWebSocket = global.WebSocket;
  const origOpen = window.open;
  let fetchSpy: jest.Mock;
  let wsSpy: jest.Mock;
  let openSpy: jest.Mock;

  beforeEach(() => {
    jest.useFakeTimers();
    fetchSpy = jest.fn(() => {
      throw new Error("HiveGallery must never call fetch");
    });
    wsSpy = jest.fn(() => {
      throw new Error("HiveGallery must never open a WebSocket");
    });
    openSpy = jest.fn();
    global.fetch = fetchSpy as unknown as typeof fetch;
    global.WebSocket = wsSpy as unknown as typeof WebSocket;
    window.open = openSpy;
  });

  afterEach(() => {
    jest.useRealTimers();
    global.fetch = origFetch;
    global.WebSocket = origWebSocket;
    window.open = origOpen;
  });

  it("replays all 7 cases to their final frames with zero network calls and zero usability problems (F1, F2)", () => {
    const { clock, advance } = makeFakeClock();
    render(<HiveGallery clock={clock} />);

    // Page top (D5)
    expect(screen.getByRole("heading", { level: 1, name: "Hive scene gallery" })).toBeTruthy();
    const nav = screen.getByRole("navigation", { name: "Cases" });
    const navLinks = within(nav).getAllByRole("link");
    expect(navLinks.map((a) => a.getAttribute("href"))).toEqual(GALLERY_CASES.map((c) => `#case-${c.id}`));

    // Advance past every case's last poll (midnight is 38 polls * 2000ms = 76s; step in 1s increments).
    act(() => {
      for (let i = 0; i < 80; i += 1) {
        advance(1000);
      }
    });

    expect(fetchSpy).not.toHaveBeenCalled();
    expect(wsSpy).not.toHaveBeenCalled();
    expect(screen.queryAllByRole("alert")).toHaveLength(0);

    // Every section passes findUsabilityProblems (F2) and holds its final frame.
    for (const c of GALLERY_CASES) {
      const section = sectionFor(c.id);
      expect(findUsabilityProblems(section)).toEqual([]);
      expect(within(section).getByText("Final frame · held")).toBeTruthy();
      expect(within(section).getByText(`Expect: ${c.expect}`)).toBeTruthy();
      // In-flight line must NOT be aria-live (D11).
      const statusLine = within(section).getByText("Final frame · held");
      expect(statusLine.getAttribute("aria-live")).toBeNull();
    }

    // Spot-check each case's <dl> readout against R-D final frames (F1).
    const burst = sectionFor("burst");
    expect(getReadoutValue(burst, "Shown act")).toContain("python3");
    expect(getReadoutValue(burst, "Lag")).toBe("0 ms");
    expect(getReadoutValue(burst, "Failures skipped")).toBe("0");
    expect(getReadoutValue(burst, "Phase")).toBe("active");
    expect(getReadoutValue(burst, "Activity")).toBe("calls");
    const burstFeed = within(burst).getByText("Latest calls").closest("section") as HTMLElement;
    expect(within(burstFeed).getAllByRole("button")).toHaveLength(FEED_ROWS);

    const dwell = sectionFor("failure-dwell");
    expect(getReadoutValue(dwell, "Shown act")).toContain("sed");
    expect(getReadoutValue(dwell, "Lag")).toBe("600 ms");
    expect(getReadoutValue(dwell, "Failures skipped")).toBe("0");
    expect(getReadoutValue(dwell, "Phase")).toBe("active");

    const skipped = sectionFor("failures-skipped");
    expect(getReadoutValue(skipped, "Shown act")).toContain("create ticket");
    expect(getReadoutValue(skipped, "Lag")).toBe("0 ms");
    expect(getReadoutValue(skipped, "Failures skipped")).toBe("1");

    const waiting = sectionFor("waiting");
    expect(getReadoutValue(waiting, "Phase")).toBe("waiting");
    expect(within(waiting).getByText(STATUS_NOW_LINE.awaiting_permission)).toBeTruthy();

    const ended = sectionFor("ended-mid-act");
    expect(getReadoutValue(ended, "Lag")).toBe("0 ms");
    expect(getReadoutValue(ended, "Phase")).toBe("ended");
    expect(within(ended).getByText("✕ cancelled")).toBeTruthy();

    const noCalls = sectionFor("no-call-lines");
    expect(getReadoutValue(noCalls, "Shown act")).toBe("none");
    expect(getReadoutValue(noCalls, "Activity")).toBe("unknown");
    expect(within(noCalls).getByText(unknownActivity("cursor"))).toBeTruthy();

    const midnight = sectionFor("midnight");
    const midnightFeed = within(midnight).getByText("Latest calls").closest("section") as HTMLElement;
    const midnightRows = within(midnightFeed).getAllByRole("button");
    expect(midnightRows[0].textContent).toContain("00:00:00");
    expect(midnightRows[1].textContent).toContain("23:58:47");
  });

  it("reaches every Replay button by Tab and replays only that case while keeping focus (F3)", async () => {
    const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime });
    const { clock, advance } = makeFakeClock();
    render(<HiveGallery clock={clock} />);

    act(() => {
      for (let i = 0; i < 80; i += 1) advance(1000);
    });

    const expectedReplayLabels = GALLERY_CASES.map((c) => `Replay ${c.title}`);
    const reachedReplayLabels: string[] = [];
    // Walk focusable controls via Tab (index links + per-case controls).
    for (let step = 0; step < 200 && reachedReplayLabels.length < expectedReplayLabels.length; step += 1) {
      await user.tab();
      const active = document.activeElement as HTMLElement | null;
      const label = active?.getAttribute("aria-label") ?? "";
      if (label.startsWith("Replay ")) {
        reachedReplayLabels.push(label);
      }
    }
    expect(reachedReplayLabels).toEqual(expectedReplayLabels);

    // Activate Replay on failure-dwell; only failure-dwell resets to poll 1 of 3.
    const dwell = sectionFor("failure-dwell");
    const burst = sectionFor("burst");
    const replayBtn = within(dwell).getByRole("button", { name: "Replay Failure pre-empts a newer act" });
    replayBtn.focus();
    await user.keyboard("{Enter}");

    expect(within(dwell).getByText("Replaying · poll 1 of 3")).toBeTruthy();
    expect(getReadoutValue(dwell, "Poll")).toBe("1 of 3");
    expect(within(burst).getByText("Final frame · held")).toBeTruthy();
    expect(document.activeElement).toBe(replayBtn);
  });

  it("opens the fixture JSON in a new tab on row click, never RunLogModal or fetch (F4, D10)", () => {
    const { clock, advance } = makeFakeClock();
    render(<HiveGallery clock={clock} cases={[GALLERY_CASES[1]]} />);

    act(() => {
      for (let i = 0; i < 6; i += 1) advance(1000);
    });

    const section = sectionFor("failure-dwell");
    const feed = within(section).getByText("Latest calls").closest("section") as HTMLElement;
    // The feed's first button is the live view's "Failed only" toggle, since this case has a failure.
    fireEvent.click(within(feed).getAllByRole("button", { name: /Open its log$/ })[0]);

    expect(openSpy).toHaveBeenCalledWith(
      "/src/test/fixtures/hive-runs/failed-call.json",
      "_blank",
      "noopener",
    );
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("renders D11 empty copy when cases is empty, and isolates an out-of-bounds case (F5)", () => {
    const { clock } = makeFakeClock();
    const { unmount } = render(<HiveGallery clock={clock} cases={[]} />);
    expect(
      screen.getByText(
        "No cases declared. Add a row to src/dev/hiveGallery/cases.ts naming a fixture in src/test/fixtures/hive-runs/.",
      ),
    ).toBeTruthy();
    unmount();

    const badCase: GalleryCase = {
      id: "broken-window",
      rule: "R2",
      title: "Broken window",
      fixture: "FAILED_CALL",
      fromLine: 10,
      toLine: 999,
      expect: "never",
    };
    render(<HiveGallery clock={clock} cases={[badCase, GALLERY_CASES[1]]} />);

    const badSection = sectionFor("broken-window");
    const alert = within(badSection).getByRole("alert");
    expect(alert.textContent).toContain("Case broken-window can't replay:");
    expect(within(badSection).getByRole("button", { name: "Replay Broken window" })).toBeTruthy();

    const goodSection = sectionFor("failure-dwell");
    expect(within(goodSection).queryByRole("alert")).toBeNull();
  });

  it("has no per-case-id branching in HiveGallery.tsx (D2)", () => {
    const src = fs.readFileSync(path.resolve(__dirname, "../HiveGallery.tsx"), "utf8");
    for (const id of ["failure-dwell", "failures-skipped", "ended-mid-act", "no-call-lines"]) {
      expect(src).not.toContain(`"${id}"`);
      expect(src).not.toContain(`'${id}'`);
    }
  });
});
