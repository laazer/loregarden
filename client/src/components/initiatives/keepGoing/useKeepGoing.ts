import { useMutation, useQueryClient } from "@tanstack/react-query";

import { api } from "../../../api/client";
import type { AutopilotChange, InitiativePlan } from "../../../api/initiativeApi";
import { planQueryKey } from "../../../hooks/useInitiativePlanner";

/**
 * The two switches' writes. Each answers with the whole plan, which lands in
 * the plan's cache, so every surface showing the switches agrees.
 */
export function useKeepGoing(initiativeId: string) {
  const qc = useQueryClient();
  const onSuccess = (plan: InitiativePlan) => {
    qc.setQueryData(planQueryKey(initiativeId), plan);
    // The initiatives list shows each one's autopilot.
    void qc.invalidateQueries({ queryKey: ["initiatives"], exact: true });
  };
  const autopilot = useMutation({
    meta: { errorTitle: "Change the autopilot" },
    mutationFn: (change: AutopilotChange) => api.setAutopilot(initiativeId, change),
    onSuccess,
  });
  const drive = useMutation({
    meta: { errorTitle: "Change when Baxter wakes" },
    mutationFn: (enabled: boolean) => api.setDrive(initiativeId, enabled),
    onSuccess,
  });
  return { autopilot, drive };
}
