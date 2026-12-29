import { useState } from "react";

import { dockerApi } from "../api/dockerApi";
import type { DockerCapacityStatus, DockerLeaseRow } from "../api/dockerTypes";
import { useAgentAction } from "../lib/agentActions/useAgentAction";
import { describeError, pushToast } from "../state/toastStore";

/**
 * Ending a lease from the Machine board or Home: confirm, send once, refresh, and say what
 * happened. Also offered to agents as `capacity.release` while either is on
 * screen, through the same call.
 */
export function useLeaseRelease(status: DockerCapacityStatus | null, onChanged: () => void) {
  const [confirming, setConfirming] = useState<DockerLeaseRow | null>(null);
  const [pendingId, setPendingId] = useState<string | null>(null);

  const release = async (leaseId: string, reason: string) => {
    setPendingId(leaseId);
    try {
      return await dockerApi.releaseLease(leaseId, reason);
    } finally {
      setPendingId(null);
      onChanged();
    }
  };

  useAgentAction("capacity.release", async ({ lease_id, reason }) => {
    const listed = [...(status?.holders ?? []), ...(status?.waiting ?? [])];
    if (!listed.some((row) => row.lease_id === lease_id)) {
      throw new Error(`lease ${lease_id} is not on the Machine board`);
    }
    return release(lease_id, reason);
  });

  const confirm = async (reason: string) => {
    if (!confirming || pendingId) return;
    const row = confirming;
    try {
      const result = await release(row.lease_id, reason);
      setConfirming(null);
      if (!result.released) {
        pushToast({
          tone: "info",
          title: "Already ended",
          message: `${row.holder.what || "That lease"} had ended before this reached it.`,
        });
      }
    } catch (error) {
      pushToast({
        tone: "error",
        title: row.status === "waiting" ? "Could not drop from the line" : "Could not release",
        message: describeError(error, "The capacity ledger did not answer; try again."),
      });
    }
  };

  return { confirming, setConfirming, pendingId, confirm };
}
