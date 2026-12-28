/**
 * Leaving the Machine page mid-walk and coming back.
 *
 * `lg-hive-office-3540`, criterion 11 (the visual_qa judgment: "navigate away from
 * the floor and back, mid-walk — does the body carry on from where it stood, with no
 * jump, no restart?").
 *
 * `hiveClockFloor.test.tsx`'s AC4 case unmounts the FLOOR and leaves
 * `HiveClockProvider` mounted, which is the shape criterion 2 names. A route change
 * is not that shape: `MachineFloorView.tsx:252` mounts the provider itself, so
 * leaving the page unmounts the clock and its `body:` ledger with it. On the way back
 * `useFloorMotion`'s layout effect sees `first === true`, `clock.recall` has nothing
 * to give it, and every body is parked at its desk — the walking body jumps from
 * mid-aisle to its chair in one frame.
 *
 * Measured on the branch client at 1440x900 (run_0a4034): a body at `left:
 * 12.4392%; top: 33%` before the route change was at `left: 22.5%; top: 13%`,
 * `data-at-desk="true"`, on the first frame after coming back.
 */

import { act } from "@testing-library/react";

import { activeRun, activeRuns, advanceClockTo, characterFor, queue, renderFloor } from "./floorHarness";

jest.mock("../../../state/QueueStatusContext", () => ({
  ...jest.requireActual("../../../state/QueueStatusContext"),
  useQueueStatus: jest.fn(),
}));

const realRaf = window.requestAnimationFrame;
const realCancel = window.cancelAnimationFrame;
const realMatchMedia = window.matchMedia;

afterEach(() => {
  window.requestAnimationFrame = realRaf;
  window.cancelAnimationFrame = realCancel;
  window.matchMedia = realMatchMedia;
});

function captureFrames() {
  const callbacks: FrameRequestCallback[] = [];
  window.requestAnimationFrame = jest.fn((cb: FrameRequestCallback) => {
    callbacks.push(cb);
    return callbacks.length;
  }) as unknown as typeof window.requestAnimationFrame;
  window.cancelAnimationFrame = jest.fn() as unknown as typeof window.cancelAnimationFrame;
  return (at: number) => {
    advanceClockTo(at);
    const pending = callbacks.splice(0, callbacks.length);
    act(() => {
      for (const cb of pending) cb(at);
    });
  };
}

function mockMotionAllowed() {
  window.matchMedia = jest.fn((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: jest.fn(),
    removeEventListener: jest.fn(),
    addListener: jest.fn(),
    removeListener: jest.fn(),
    dispatchEvent: jest.fn(),
  })) as unknown as typeof window.matchMedia;
}

it("resumes the walk after a route change away from the floor and back, rather than seating the body", () => {
  mockMotionAllowed();
  const pump = captureFrames();

  const seated = activeRuns(2);
  queue({ activeRuns: seated });
  const away = renderFloor();

  const walking = [...seated, activeRun({ run_id: "run-new", ticket_id: "t-new" })];
  queue({ activeRuns: walking });
  away.rerender();

  pump(16);
  const door = characterFor(away.container, "run-new");
  const [doorLeft, doorTop] = [door.style.left, door.style.top];

  pump(700);
  const mid = characterFor(away.container, "run-new");
  expect(mid.dataset.atDesk).toBe("false");
  expect([mid.style.left, mid.style.top]).not.toEqual([doorLeft, doorTop]);

  // The route change: `MachineFloorView` unmounts, and `HiveClockProvider` with it.
  away.unmount();
  advanceClockTo(1000);
  const back = renderFloor();
  pump(1016);

  const resumed = characterFor(back.container, "run-new");
  expect(resumed.dataset.atDesk).toBe("false");
  expect(resumed.className).toMatch(/walk-in/);
  expect([resumed.style.left, resumed.style.top]).not.toEqual([doorLeft, doorTop]);
});
