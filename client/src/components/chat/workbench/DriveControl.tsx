import { useMutation, useQueryClient } from "@tanstack/react-query";

import type { DriveView } from "../../../api/driveTypes";
import { DRIVE_OUTCOME_LABEL, DRIVE_TRIGGER_LABEL } from "../../../api/driveTypes";
import { api } from "../../../api/client";
import { planQueryKey } from "../../../hooks/useInitiativePlanner";
import { Button } from "../../ui/Button";
import { relativeTime } from "../relativeTime";

function lastWakeLine(drive: DriveView): string {
  const wake = drive.last_wake;
  if (!wake) return drive.enabled ? "Drive has not needed to wake the thread yet." : "";
  const what = wake.trigger ? DRIVE_TRIGGER_LABEL[wake.trigger] : "Drive";
  return `Last wake ${relativeTime(wake.created_at)}: ${what} · ${DRIVE_OUTCOME_LABEL[wake.outcome]}`;
}

/**
 * "Will this thread keep working the initiative when I am not here?" The
 * switch that lets Drive wake the initiative's triage thread on a stall (the
 * breaker trips, an item blocks, a landing sits off main, the autopilot idles
 * with ready work), and what its last wake did or why it stopped itself.
 *
 * In flight the switch is disabled and says what it is doing, so a second
 * click cannot fire. A failure toasts through the mutation's `errorTitle` and
 * leaves the switch as the server has it.
 */
export function DriveControl({ initiativeId, drive }: { initiativeId: string; drive: DriveView }) {
  const qc = useQueryClient();
  const toggle = useMutation({
    meta: { errorTitle: "Change Drive" },
    mutationFn: (enabled: boolean) => api.setDrive(initiativeId, enabled),
    onSuccess: (plan) => qc.setQueryData(planQueryKey(initiativeId), plan),
  });
  const next = !drive.enabled;
  const label = toggle.isPending
    ? next
      ? "Turning Drive on…"
      : "Turning Drive off…"
    : drive.enabled
      ? "Drive on"
      : "Drive off";
  const last = lastWakeLine(drive);
  return (
    <div className="chat-wb-drive">
      <div className="chat-wb-drive-row">
        <Button
          variant="plain"
          className="chat-wb-drive-switch"
          role="switch"
          aria-checked={drive.enabled}
          disabled={toggle.isPending || (!drive.enabled && !drive.has_thread)}
          title={
            drive.has_thread || drive.enabled
              ? "Wake this thread when the initiative stalls"
              : "Open a chat focused on this initiative first: Drive wakes that thread"
          }
          onClick={() => toggle.mutate(next)}
        >
          <span className="chat-wb-drive-knob" aria-hidden />
          {label}
        </Button>
        <span className="chat-wb-note">wakes this thread on a stall</span>
      </div>
      {drive.stopped_reason && !drive.enabled ? (
        <p className="chat-wb-warn">
          Drive stopped itself: {drive.stopped_reason}. The thread says what it needs.
        </p>
      ) : null}
      {last ? <p className="chat-wb-note">{last}</p> : null}
      {drive.enabled && !drive.available ? (
        <p className="chat-wb-note">
          This server runs no autopilot clock (a sandbox), so nothing will wake the thread here.
        </p>
      ) : null}
    </div>
  );
}
