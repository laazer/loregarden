import { useMutation, useQueryClient } from "@tanstack/react-query";

import { api } from "../../../api/client";
import type { AutopilotView } from "../../../api/initiativeApi";
import { planQueryKey } from "../../../hooks/useInitiativePlanner";
import { AUTOPILOT_PARALLEL_CHOICES } from "../../../lib/scheduleFormat";
import { Select } from "../../ui/Select";

/**
 * "How much of this initiative may run at once?" The plan's `max_parallel`,
 * which caps both the autopilot and the tickets the Drive chat starts by name,
 * so it saves at once whether the autopilot is on or off.
 *
 * In flight the picker is disabled; a failure toasts through the mutation's
 * `errorTitle` and the picker keeps the server's number.
 */
export function ParallelCapControl({ initiativeId, autopilot }: { initiativeId: string; autopilot: AutopilotView }) {
  const qc = useQueryClient();
  const save = useMutation({
    meta: { errorTitle: "Change how many run at once" },
    mutationFn: (maxParallel: number) => api.setAutopilot(initiativeId, { max_parallel: maxParallel }),
    onSuccess: (plan) => qc.setQueryData(planQueryKey(initiativeId), plan),
  });
  const choices = AUTOPILOT_PARALLEL_CHOICES.includes(autopilot.max_parallel)
    ? AUTOPILOT_PARALLEL_CHOICES
    : [...AUTOPILOT_PARALLEL_CHOICES, autopilot.max_parallel].sort((a, b) => a - b);
  return (
    <div className="chat-wb-drive-row">
      <Select
        aria-label="Most tickets that run at once"
        value={String(autopilot.max_parallel)}
        disabled={save.isPending}
        onChange={(e) => save.mutate(Number(e.target.value))}
      >
        {choices.map((n) => (
          <option key={n} value={n}>
            {n} at once
          </option>
        ))}
      </Select>
      <span className="chat-wb-note">
        {save.isPending ? "Saving…" : `${autopilot.in_flight} running · caps the autopilot and this chat`}
      </span>
    </div>
  );
}
