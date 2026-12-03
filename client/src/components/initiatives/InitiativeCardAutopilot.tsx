import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "../../api/client";
import type { InitiativeView, SubtreeAutopilot } from "../../api/client";
import type { AutopilotChange } from "../../api/initiativeApi";
import { usePolledReadFailure } from "../../hooks/usePolledReadFailure";
import { describeError } from "../../state/toastStore";
import { AutopilotControls } from "../autopilot/AutopilotControls";
import { ticketAutopilotKey } from "../autopilot/ticketAutopilotKey";
import { AutopilotTimingSummary } from "../autopilot/AutopilotTiming";
import { Button } from "../ui/Button";
import { StaleReadNotice } from "../ui/StaleReadNotice";
import { StatusChip } from "../ui/StatusChip";

function statusLine(view: SubtreeAutopilot): string {
  const { autopilot } = view;
  const open = `${view.open_items} of ${view.total_items} item${view.total_items === 1 ? "" : "s"} open`;
  if (autopilot.enabled) {
    const next = view.next_up.length > 0 ? `, ${view.next_up.length} ready to start next` : "";
    return `${autopilot.in_flight} of ${autopilot.max_parallel} running${next}. ${open}.`;
  }
  const waiting = view.waiting_on_person.length;
  const forYou = waiting > 0 ? ` ${waiting} wait${waiting === 1 ? "s" : ""} on a person and never go to an agent.` : "";
  return `Turn it on to start ready work as prerequisites land, critical path first. ${open}.${forYou}`;
}

/**
 * The initiative's autopilot switch, on its card.
 *
 * Answers "is something working this initiative for me, and can I start or
 * stop it from here?" without opening the plan. The actions are the switch,
 * the parallel cap and Timing; "Plan & board" in the card's header has the
 * rest (what starts next, what needs you, the critical path).
 */
export function InitiativeCardAutopilot({ initiative }: { initiative: InitiativeView }) {
  const qc = useQueryClient();
  const query = useQuery({
    queryKey: ticketAutopilotKey(initiative.id),
    queryFn: () => api.ticketAutopilot(initiative.id),
    // What is running moves whenever an item lands.
    refetchInterval: 30_000,
    // The section renders its own failure, with a retry.
    meta: { suppressErrorToast: true },
  });
  const change = useMutation({
    meta: { errorTitle: "Change the autopilot" },
    mutationFn: (body: AutopilotChange) => api.setTicketAutopilot(initiative.id, body),
    onSuccess: (next) => {
      qc.setQueryData(ticketAutopilotKey(initiative.id), next);
      // The overview's Autopilot column and the plan page read the same switch.
      void qc.invalidateQueries({ queryKey: ["initiatives"] });
    },
  });

  const view = query.data;
  const busy = change.isPending;
  // A failed poll over a loaded switch keeps the switch and says it may be stale.
  const failure = usePolledReadFailure(query, initiative.id, view !== undefined);
  const titleId = `initiative-autopilot-${initiative.id}`;

  return (
    <section className="initiative-autopilot" aria-labelledby={titleId} aria-busy={query.isPending || busy}>
      <div className="initiative-autopilot-head">
        <div className="initiative-autopilot-heading">
          <h3 id={titleId} className="initiative-autopilot-title">
            Autopilot
          </h3>
          {view ? (
            view.autopilot.paused_reason ? (
              <StatusChip tone="bad" label="Stopped itself" />
            ) : view.autopilot.enabled ? (
              <StatusChip tone="run" label="On" />
            ) : (
              <span className="initiative-muted">Off</span>
            )
          ) : null}
        </div>
        {view ? (
          <AutopilotControls
            scopeId={initiative.id}
            view={view.autopilot}
            busy={busy}
            unit="tickets"
            onTitle={(parallel) => `Start ready work, up to ${parallel} at once`}
            className="initiative-autopilot-controls"
            onChange={(body) => change.mutate(body)}
            onTiming={(body) => change.mutateAsync(body)}
          />
        ) : null}
      </div>

      {view ? (
        <>
          <p className="initiative-autopilot-status">{statusLine(view)}</p>
          <AutopilotTimingSummary view={view.autopilot} className="initiative-autopilot-status" />
          {view.autopilot.available ? null : (
            <p className="initiative-hint">
              This is a sandbox server on a copy of the database, so the autopilot is off and starts no agent runs here.
            </p>
          )}
          {failure.stale ? (
            <StaleReadNotice
              lead="The autopilot may be out of date — the last refresh failed."
              error={failure.stale.error}
              fallback="The server did not answer."
              testId="initiative-autopilot-refresh-failed"
            />
          ) : null}
          {view.autopilot.paused_reason ? (
            <p className="initiative-autopilot-alert" role="alert">
              Stopped itself: {view.autopilot.paused_reason}
            </p>
          ) : null}
        </>
      ) : failure.blocking ? (
        <div className="initiative-autopilot-controls">
          <p className="initiative-autopilot-alert" role="alert">
            Could not load the autopilot: {describeError(failure.blocking.error, "the request failed")}
          </p>
          <Button variant="secondary" compact onClick={() => void query.refetch()}>
            Retry
          </Button>
        </div>
      ) : (
        <div className="initiative-autopilot-skeleton" aria-hidden />
      )}
    </section>
  );
}
