/**
 * lg-hive-office-3537, AC6 — the Floor still answers its question at the
 * largest real volume, and the sizing fix must leave that true.
 *
 * Thirteen is not a round number: it is the maximum concurrent bodies ever
 * observed over 11,597 agent runs on the live database, all-time and over the
 * last 30 days (measured at the ui-design stage). The existing suites exercise
 * 5, 15 and 20 bodies against the DEFAULT layout's desk row; none of them
 * exercises the real ceiling against the OFFICEPLACE floor this ticket is
 * resizing, so the clause AC6 names — all 13 seated, no "+N without a desk" —
 * was unpinned before this file.
 *
 * Nothing here is a sizing assertion: jsdom lays nothing out, and the measured
 * half is `client/scripts/probe-hive-floor-letterbox.mjs`. What these pin is
 * that the surface's ANSWER survives the volume — the question in the DOM, the
 * jump that reaches the first waiting row, and every body on a desk.
 */

import { within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  activeRun,
  activeRuns,
  characters,
  floor,
  queue,
  renderFloor,
  rowFor,
  rows,
} from "./floorHarness";
import { MACHINE_FLOOR_QUESTION } from "../MachineFloorView";
import { OFFICEPLACE_DESK_ROW } from "../../../lib/hive/layouts/officeplaceLayout";
import { DEFAULT_HIVE_SKIN } from "../../../lib/hive/skins";

jest.mock("../../../state/QueueStatusContext", () => ({
  ...jest.requireActual("../../../state/QueueStatusContext"),
  useQueueStatus: jest.fn(),
}));

/** The maximum concurrent bodies over 11,597 live agent runs. */
const REAL_MAX_BODIES = 13;

function squash(text: string): string {
  return text.replace(/\s+/g, " ").trim().toLowerCase();
}

describe("AC6 — the largest real volume seats every body", () => {
  it("is the officeplace floor that this ticket resizes, not another skin", () => {
    // Kills: a volume test that passes against the default layout's desk row
    // while the officeplace floor — the one being resized — is never rendered.
    expect(DEFAULT_HIVE_SKIN).toBe("officeplace");
  });

  it("draws a desk row with room for the real maximum", () => {
    // Kills: a surplus assertion that holds only because the feed was small.
    // If the drawn desk row ever falls under the live ceiling, the clause below
    // becomes unsatisfiable and this says so first.
    expect(OFFICEPLACE_DESK_ROW.length).toBeGreaterThanOrEqual(REAL_MAX_BODIES);
  });

  it("seats all 13 bodies with no '+N without a desk' line", () => {
    queue({ activeRuns: activeRuns(REAL_MAX_BODIES) });
    const { container } = renderFloor();

    expect(characters(container)).toHaveLength(REAL_MAX_BODIES);
    expect(rows(container)).toHaveLength(REAL_MAX_BODIES);
    expect(floor(container).textContent).not.toMatch(/without a desk/);
  });

  it("gives each of the 13 its own seat, not thirteen bodies on one spot", () => {
    // Kills: a desk allocator that hands every body the same seat and so never
    // runs out — which would also satisfy "no surplus line".
    queue({ activeRuns: activeRuns(REAL_MAX_BODIES) });
    const { container } = renderFloor();

    const positions = characters(container).map((el) => {
      const { left, top } = el.style;
      return `${left}|${top}`;
    });
    expect(new Set(positions).size).toBe(REAL_MAX_BODIES);
  });

  it("still carries the question in its h2 at that volume, from the exported constant", () => {
    // Kills: the question drifting from `MACHINE_FLOOR_QUESTION`, and the
    // heading being demoted to a <p> — AC6 names the h2 specifically, and the
    // existing suite only asserts the string appears somewhere in the subtree.
    queue({ activeRuns: activeRuns(REAL_MAX_BODIES) });
    const { container } = renderFloor();

    const heading = floor(container).querySelector("h2");
    expect(heading).not.toBeNull();
    expect(squash(heading?.textContent ?? "")).toBe(squash(MACHINE_FLOOR_QUESTION));
  });

  it("moves focus from the jump to the first waiting row, with twelve others on the floor", async () => {
    // Kills: a jump that focuses the first row rather than the first AWAITING
    // row. At volume the two differ by eleven rows, so a wrong implementation
    // cannot land on the right element by luck.
    const runs = activeRuns(REAL_MAX_BODIES);
    runs[7] = activeRun({
      ...runs[7],
      run_id: "run-await",
      ticket_id: "ticket-await",
      status: "awaiting_permission",
    });
    queue({ activeRuns: runs });
    const { container } = renderFloor();

    const jump = within(floor(container)).getByTestId<HTMLButtonElement>("floor-awaiting-jump");
    expect(jump).toBeEnabled();
    expect(jump).toHaveTextContent("1 awaiting you");

    await userEvent.click(jump);

    expect(document.activeElement).toBe(rowFor(container, "run-await"));
    expect(document.activeElement).not.toBe(rowFor(container, "run-0"));
  });
});
