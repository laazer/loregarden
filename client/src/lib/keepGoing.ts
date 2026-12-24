import type { AutopilotView } from "../api/initiativeApi";
import { formatWhen } from "./scheduleFormat";

/**
 * What an initiative does while nobody is looking, in one or two sentences:
 * whether new work starts, and who deals with a stall. Neither switch answers
 * that alone, so it is written from both.
 */
export function keepGoingSummary(autopilot: AutopilotView, wakesOnStall: boolean): string {
  if (!autopilot.available) {
    return "This is a sandbox server on a copy of the database, so nothing runs by itself here.";
  }
  const running = autopilot.in_flight > 0 ? ` ${autopilot.in_flight} running now.` : "";
  const stall = wakesOnStall
    ? "Baxter steps in if something stalls."
    : "If something stalls, it waits for you.";
  return `${startsSentence(autopilot, wakesOnStall)} ${stall}${running}`;
}

function startsSentence(autopilot: AutopilotView, wakesOnStall: boolean): string {
  if (autopilot.enabled) return `New tickets start by themselves, up to ${autopilot.max_parallel} at once.`;
  if (autopilot.next_start) return `New tickets start ${formatWhen(autopilot.next_start)}, on the schedule.`;
  return wakesOnStall
    ? "Ready tickets wait until you or Baxter start them."
    : "Nothing new starts by itself.";
}
