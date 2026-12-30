import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";

import { api } from "../api/client";
import { CreateInitiativeForm } from "../components/initiatives/CreateInitiativeForm";
import { InitiativeCard } from "../components/initiatives/InitiativeCard";
import { ticketAutopilotKey } from "../components/autopilot/ticketAutopilotKey";
import { InitiativeOverview } from "../components/initiatives/InitiativeOverview";
import { UnassignedMilestones } from "../components/initiatives/UnassignedMilestones";
import { PageTopbar } from "../components/TopbarPageSlot";
import { Button } from "../components/ui/Button";
import { sortByAttention } from "../lib/initiativeAttention";
import { navigateToInitiativeSuggestions } from "../lib/useAppNavigation";
import { describeError } from "../state/toastStore";
import { LoadFailed, NothingYet } from "../components/garden/GardenState";
import { usePolledReadFailure } from "../hooks/usePolledReadFailure";
import { StaleReadNotice } from "../components/ui/StaleReadNotice";
import "../components/initiatives/Initiatives.css";

const INITIATIVES_KEY = ["initiatives"] as const;
const ATTACHABLE_KEY = ["initiatives", "attachable-milestones"] as const;
/** The search param naming the initiative whose card is open below the overview. */
const OPEN_PARAM = "open";
const OPEN_CARD_ID = "initiative-open-card";

/**
 * Initiatives span workspaces, so this page ignores the workspace switcher: an
 * initiative shows every milestone it owns, whichever repository it lives in.
 */
export function InitiativesPage() {
  const qc = useQueryClient();
  const [creating, setCreating] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [picked, setPicked] = useState<Set<string>>(() => new Set());
  const [params, setParams] = useSearchParams();

  const initiatives = useQuery({
    queryKey: INITIATIVES_KEY,
    queryFn: api.initiatives,
    meta: { suppressErrorToast: true },
  });
  const attachable = useQuery({
    queryKey: ATTACHABLE_KEY,
    queryFn: api.attachableMilestones,
    meta: { suppressErrorToast: true },
  });
  const failure = usePolledReadFailure(initiatives, "initiatives", Boolean(initiatives.data?.length));
  const attachableFailure = usePolledReadFailure(attachable, "milestones", Boolean(attachable.data?.length));

  // One notice for the page: both reads feed the same cards.
  const stale = failure.stale ?? attachableFailure.stale;

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: INITIATIVES_KEY });
    // The Console's tree and lists show the same parent links.
    void qc.invalidateQueries({ queryKey: ["ticket-tree"] });
    void qc.invalidateQueries({ queryKey: ["tickets"] });
  };

  const create = useMutation({
    meta: { errorTitle: "Create initiative" },
    // Attach sequentially: each is a PATCH that re-derives the parent's rollup,
    // and SQLite serialises the writes anyway. A failure part-way leaves the
    // initiative with the milestones attached so far, and the error toast (via
    // `meta.errorTitle`) says which one stopped it.
    mutationFn: async (draft: { title: string; description: string }) => {
      const created = await api.createInitiative(draft);
      for (const milestoneId of picked) {
        const milestone = attachable.data?.find((m) => m.id === milestoneId);
        try {
          await api.setMilestoneInitiative(milestoneId, created.id);
        } catch (error) {
          throw new Error(
            `Created “${draft.title}”, but attaching ${milestone?.external_id ?? milestoneId} failed: ${describeError(error)}`,
          );
        }
      }
      return created;
    },
    onSuccess: () => {
      setCreating(false);
      setPicked(new Set());
    },
    onSettled: refresh,
  });

  const reparent = useMutation({
    meta: { errorTitle: "Update initiative milestones" },
    mutationFn: ({ milestoneId, initiativeId }: { milestoneId: string; initiativeId: string | null }) =>
      api.setMilestoneInitiative(milestoneId, initiativeId),
    onMutate: ({ milestoneId }) => setBusyId(milestoneId),
    onSettled: () => {
      setBusyId(null);
      refresh();
    },
  });

  const moveWork = useMutation({
    meta: { errorTitle: "Move work item" },
    mutationFn: ({ ticketId, parentId }: { ticketId: string; parentId: string }) =>
      api.setMilestoneInitiative(ticketId, parentId),
    onMutate: ({ ticketId }) => setBusyId(ticketId),
    onSettled: () => {
      setBusyId(null);
      refresh();
    },
  });

  const remove = useMutation({
    meta: { errorTitle: "Delete initiative" },
    mutationFn: (id: string) => api.deleteTicket(id),
    onMutate: (id) => setBusyId(id),
    onSettled: () => {
      setBusyId(null);
      refresh();
    },
  });

  // A row's switch; omitting max_parallel keeps the cap the initiative already has.
  const autopilot = useMutation({
    meta: { errorTitle: "Change the autopilot" },
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => api.setTicketAutopilot(id, { enabled }),
    onSuccess: (next, { id }) => qc.setQueryData(ticketAutopilotKey(id), next),
    onSettled: () => void qc.invalidateQueries({ queryKey: INITIATIVES_KEY }),
  });

  const list = sortByAttention(initiatives.data ?? []);
  // The card the URL names, by external id or id; else the one needing attention most.
  // A stale name (deleted, or a typo) falls back the same way rather than opening nothing.
  const wanted = params.get(OPEN_PARAM);
  const open = list.find((i) => i.external_id === wanted || i.id === wanted) ?? list[0];
  const openInitiative = (id: string) => {
    const target = list.find((i) => i.id === id);
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set(OPEN_PARAM, target?.external_id || id);
        return next;
      },
      { replace: true },
    );
  };
  // Every milestone a sprint's work could go back to: unclaimed ones and those in an initiative.
  // Done ones included — a milestone a sprint emptied rolled up as done, and reopens when work returns.
  const milestoneChoices = [
    ...(attachable.data ?? []),
    ...list.flatMap((i) => i.milestones.filter((m) => m.work_item_type === "milestone")),
  ];

  return (
    <div className="initiatives-page">
      <PageTopbar title="Initiatives">
        <Button variant="secondary" onClick={navigateToInitiativeSuggestions}>
          Suggest from open work
        </Button>
        <button
          type="button"
          className="btn-primary"
          disabled={creating}
          onClick={() => setCreating(true)}
        >
          New initiative
        </button>
      </PageTopbar>

      {creating && (
        <CreateInitiativeForm
          milestones={(attachable.data ?? []).filter((m) => picked.has(m.id))}
          isSaving={create.isPending}
          onCreate={(draft) => create.mutateAsync(draft)}
          onCancel={() => setCreating(false)}
        />
      )}

      {stale ? (
        <StaleReadNotice
          lead="This may be out of date: the last refresh failed."
          error={stale.error}
          fallback="The server did not answer."
        />
      ) : null}
      {failure.blocking ? (
        <LoadFailed what="Initiatives" error={failure.blocking.error} onRetry={initiatives.refetch} />
      ) : initiatives.isPending ? (
        <div aria-busy="true" aria-label="Loading initiatives">
          <div className="initiative-skeleton" />
        </div>
      ) : list.length === 0 ? (
        !creating && (
          <NothingYet
            title="No initiatives yet"
            action={
              <>
                <Button variant="primary" onClick={() => setCreating(true)}>
                  Create one
                </Button>
                <Button variant="secondary" onClick={navigateToInitiativeSuggestions}>
                  Suggest from open work
                </Button>
              </>
            }
          />
        )
      ) : (
        open && (
          <>
            {/* One initiative needs no overview: its card already says all of it. */}
            {list.length > 1 ? (
              <InitiativeOverview
                initiatives={list}
                openId={open.id}
                cardId={OPEN_CARD_ID}
                onOpen={openInitiative}
                onAutopilot={(id, enabled) => autopilot.mutate({ id, enabled })}
                autopilotBusyId={autopilot.isPending ? autopilot.variables.id : null}
              />
            ) : null}
            <div id={OPEN_CARD_ID}>
              <InitiativeCard
                key={open.id}
                initiative={open}
                attachable={attachable.data ?? []}
                busyId={busyId}
                onAttach={(milestoneId) => reparent.mutate({ milestoneId, initiativeId: open.id })}
                onDetach={(milestoneId) => reparent.mutate({ milestoneId, initiativeId: null })}
                milestoneChoices={milestoneChoices}
                onMoveWork={(ticketId, parentId) => moveWork.mutate({ ticketId, parentId })}
                onDelete={() => remove.mutate(open.id)}
                showActivity={list.length === 1}
              />
            </div>
          </>
        )
      )}

      {attachableFailure.blocking ? (
        <LoadFailed line what="Milestones" error={attachableFailure.blocking.error} onRetry={attachable.refetch} />
      ) : attachable.data === undefined ? (
        <div className="initiative-skeleton" aria-busy="true" aria-label="Loading milestones" />
      ) : (
        <UnassignedMilestones
          milestones={attachable.data}
          selected={picked}
          disabled={create.isPending || busyId !== null}
          onToggle={(id) =>
            setPicked((current) => {
              const next = new Set(current);
              if (next.has(id)) next.delete(id);
              else next.add(id);
              return next;
            })
          }
          // The form's title field autofocuses on mount, which scrolls it into view.
          onGroup={() => setCreating(true)}
        />
      )}
    </div>
  );
}
