import { useQueries, useQuery } from "@tanstack/react-query";
import { useMemo } from "react";

import { api } from "../api/client";
import { waitingByWorkspace } from "../lib/workspaceStanding";

/**
 * What waits on a person, and what is moving, in each of these workspaces.
 *
 * Approvals and stopped tickets are one read each for every workspace; the
 * ticket counts are one small read per workspace, under the key its dashboard
 * uses, so opening a row starts from what the table already loaded.
 */
export function useWorkspaceStanding(slugs: string[]) {
  const approvals = useQuery({
    meta: { errorTitle: "Load approvals" },
    queryKey: ["approvals"],
    queryFn: () => api.approvals(),
  });
  const stuck = useQuery({
    meta: { errorTitle: "Load blocked tickets" },
    queryKey: ["tickets", "workspaces-table", "stuck"],
    queryFn: () => api.tickets({ state: ["blocked", "parked"] }),
  });
  const statuses = useQueries({
    queries: slugs.map((slug) => ({
      queryKey: ["ticket-status-summary", slug],
      queryFn: () => api.ticketStatusSummary(slug),
    })),
  });
  const waiting = useMemo(
    () => (approvals.data && stuck.data ? waitingByWorkspace(approvals.data, stuck.data) : undefined),
    [approvals.data, stuck.data],
  );
  return { waiting, waitingFailed: approvals.isError || stuck.isError, statuses };
}
