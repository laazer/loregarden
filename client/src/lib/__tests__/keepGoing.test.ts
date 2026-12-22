import type { AutopilotView } from "../../api/initiativeApi";
import { keepGoingSummary } from "../keepGoing";
import { formatWhen } from "../scheduleFormat";

const OFF = { enabled: false, max_parallel: 2, in_flight: 0, available: true, next_start: null } as AutopilotView;

it.each([
  [false, false, "Nothing new starts by itself. If something stalls, it waits for you."],
  [true, false, "New tickets start by themselves, up to 2 at once. If something stalls, it waits for you."],
  [false, true, "Ready tickets wait until you or Baxter start them. Baxter steps in if something stalls."],
  [true, true, "New tickets start by themselves, up to 2 at once. Baxter steps in if something stalls."],
])("autopilot %s, wake %s", (enabled, wakes, expected) => {
  expect(keepGoingSummary({ ...OFF, enabled }, wakes)).toBe(expected);
});

it("does not say nothing starts when a schedule will start it", () => {
  const at = "2026-12-23T03:00:00Z";
  expect(keepGoingSummary({ ...OFF, next_start: at }, false)).toBe(
    `New tickets start ${formatWhen(at)}, on the schedule. If something stalls, it waits for you.`,
  );
});

it("counts what is running", () => {
  expect(keepGoingSummary({ ...OFF, in_flight: 3 }, false)).toMatch(/waits for you\. 3 running now\.$/);
});

it("promises nothing on a sandbox server", () => {
  expect(keepGoingSummary({ ...OFF, enabled: true, available: false }, true)).toMatch(/nothing runs by itself here/);
});
