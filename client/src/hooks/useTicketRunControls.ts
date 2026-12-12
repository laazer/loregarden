import { useMutation, useQueryClient } from "@tanstack/react-query";

import { api, type TicketDetail } from "../api/client";
import { isStageRunning } from "../components/chat/primitives/ticketProgress";
import { notifyIfQueued } from "../lib/notifyIfQueued";

export interface StartRunVars {
  stageKey?: string;
  autoApprove?: boolean;
  timeoutSeconds?: number;
  slotNumber?: number | null;
}

export interface OrchestrateVars {
  /** The ticket the run was started for, so a pending flag is not shown on another ticket. */
  ticketId: string;
  options?: Parameters<typeof api.orchestrate>[1];
}

/** What a frame does after a start or stop, beyond the cache refresh every frame gets. */
export interface TicketRunCallbacks {
  onStageStarted?: (detail: TicketDetail) => void;
  onStageStartFailed?: () => void;
  onOrchestrated?: (detail: TicketDetail) => void;
}

/**
 * Starting and stopping one ticket's work, for every frame that offers it: the
 * ticket page's bar and Workflow card, the chat cards' Play/Stop, and the
 * agent actions. One place says when a start became a wait (admission) and
 * which caches a start or stop makes stale, so no frame shows an old state.
 */
export function useTicketRunControls(ticketId: string | null | undefined, callbacks: TicketRunCallbacks = {}) {
  const qc = useQueryClient();

  const refresh = (id: string | null | undefined) => {
    if (!id) return;
    void qc.invalidateQueries({ queryKey: ["ticket", id] });
    void qc.invalidateQueries({ queryKey: ["ticket-tree"] });
    void qc.invalidateQueries({ queryKey: ["tickets"] });
    void qc.invalidateQueries({ queryKey: ["runs", id] });
  };

  const requireTicket = (): string => {
    if (!ticketId) throw new Error("No ticket to run");
    return ticketId;
  };

  const startRun = useMutation({
    meta: { errorTitle: "Start run" },
    mutationFn: (vars?: StartRunVars) =>
      api.startRun(requireTicket(), {
        stage_key: vars?.stageKey,
        auto_approve: vars?.autoApprove,
        timeout_seconds: vars?.timeoutSeconds,
        slot_number: vars?.slotNumber ?? null,
      }),
    onSuccess: (detail) => {
      notifyIfQueued(detail);
      refresh(ticketId);
      callbacks.onStageStarted?.(detail);
    },
    onError: () => callbacks.onStageStartFailed?.(),
  });

  const orchestrate = useMutation({
    meta: { errorTitle: "Start orchestration" },
    mutationFn: ({ ticketId: id, options }: OrchestrateVars) => api.orchestrate(id, options),
    onSuccess: (detail, { ticketId: id }) => {
      notifyIfQueued(detail);
      refresh(id);
      callbacks.onOrchestrated?.(detail);
    },
  });

  const stopTicket = useMutation({
    meta: { errorTitle: "Stop run" },
    mutationFn: () => api.stopTicket(requireTicket()),
    onSuccess: () => refresh(ticketId),
  });

  return {
    startRun,
    orchestrate,
    stopTicket,
    /** A stage when one is named, otherwise the ticket's whole workflow from its cursor. */
    start: (stageKey?: string) =>
      stageKey
        ? startRun.mutateAsync({ stageKey })
        : orchestrate.mutateAsync({ ticketId: requireTicket(), options: {} }),
    stop: () => stopTicket.mutateAsync(),
    isStarting: startRun.isPending || orchestrate.isPending,
    isStopping: stopTicket.isPending,
  };
}

export type TicketRunControls = ReturnType<typeof useTicketRunControls>;

export function ticketIsRunning(stageStatus: string | undefined): boolean {
  return isStageRunning(stageStatus as "running" | "awaiting" | undefined);
}
