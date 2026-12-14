import { QueryClientContext, useMutation, useQuery } from "@tanstack/react-query";
import { useContext, useEffect, useId, useMemo, useRef, useState } from "react";

/**
 * The panel renders outside a QueryClientProvider in some hosts, and every `qc`
 * use below already branches on null. `useQueryClient` throws in that case, so
 * read the context itself: one unconditional hook call, same two outcomes.
 */
function useSafeQueryClient() {
  return useContext(QueryClientContext) ?? null;
}

import {
  api,
  type RuntimeOptions,
  type TicketStudioDraftItem,
  type TicketStudioSession,
  type WorkspaceRuntimeSettings,
  type WorkspaceSummary,
} from "../../api/client";
import { isStudioNewResource } from "../../lib/appNavigation";
import { HOME_BAXTER_PROMPT_KEY } from "../../lib/homeBaxter";
import { scrollIntoScroller } from "../../lib/scrollWithin";
import { TRIAGE_AGENT_NAME } from "../../lib/triageAgent";
import {
  navigateToStudio,
  navigateToStudioTicketSession,
  navigateToStudioTicketSessionNew,
  useStudioResourceFromRoute,
} from "../../lib/useAppNavigation";
import { BaxterAvatar } from "../chat/BaxterAvatar";
import { FinalizationConfirmation } from "../FinalizationConfirmation";
import { ParentTicketSelector } from "../ParentTicketSelector";
import { workItemTypeLabel } from "../../lib/workItemHierarchy";
import { runtimeSummaryLabel } from "../WorkspaceRuntimeFields";
import { TriageModelModal } from "../TriageModelModal";
import { describeError, pushToast } from "../../state/toastStore";
import { ImportTicketsModal } from "../ImportTicketsModal";
import { Input } from "../ui/Input";
import { Textarea } from "../ui/Textarea";
import { FinalizeImportDialog } from "./FinalizeImportDialog";
import { ReferenceRepoPicker, ReferenceReposSection } from "./ReferenceRepos";
import { TicketStudioChatMessages, TicketStudioComposer } from "./TicketStudioChat";
import { TicketStudioDraftModal } from "./TicketStudioDraftModal";
import { TicketStudioPlanReview, type PlanCommitState } from "./TicketStudioPlanReview";
import { overCapCommitTitle } from "../../lib/studioPlanReview";
import { StudioWorkspacePicker } from "./StudioWorkspacePicker";
import { DEFAULT_RUNTIME } from "../../lib/runtimeSettings";
import { errorDetail } from "../../utils/errorDetail";
function emptySessionDraft(): { title: string; brief: string; parent_ticket_id: string } {
  return { title: "", brief: "", parent_ticket_id: "" };
}

export interface TicketStudioPanelProps {
  workspaces?: WorkspaceSummary[];
  runtimeOptions?: RuntimeOptions;
  workspaceSlug?: string;
  onClose?: () => void;
}

export function TicketStudioPanel({
  workspaces = [],
  runtimeOptions,
  workspaceSlug: propsWorkspaceSlug,
  onClose: _onClose,
}: TicketStudioPanelProps = {}) {
  const qc = useSafeQueryClient();
  const routeSessionId = useStudioResourceFromRoute();
  const isNewSession = isStudioNewResource(routeSessionId);
  const selectedSessionId =
    routeSessionId && !isStudioNewResource(routeSessionId) ? routeSessionId : null;
  const [workspaceSlug, setWorkspaceSlug] = useState(propsWorkspaceSlug ?? workspaces[0]?.slug ?? "loregarden");
  const [newDraft, setNewDraft] = useState(emptySessionDraft);
  const [newReferenceRepoIds, setNewReferenceRepoIds] = useState<string[]>([]);
  const [chatDraft, setChatDraft] = useState("");
  const [modelModalOpen, setModelModalOpen] = useState(false);
  const [smartImportOpen, setSmartImportOpen] = useState(false);
  const [localDraft, setLocalDraft] = useState<TicketStudioDraftItem[]>([]);
  const [draftDirty, setDraftDirty] = useState(false);
  const [answerDraft, setAnswerDraft] = useState<string[]>([]);
  const [expandedDraftIndex, setExpandedDraftIndex] = useState<number | null>(null);
  const clarifyCardRef = useRef<HTMLDivElement | null>(null);
  const [finalizeOpen, setFinalizeOpen] = useState(false);
  // True from the moment the commit POST leaves until it settles. The session
  // queries poll on it as well as on `run_status`, which tracks the SCOPER's
  // background turn only: `commit_session` is a synchronous POST that starts no
  // run, so `run_status` stays "idle" throughout and nothing would re-read the
  // ledger while the plan is landing. The in-flight counts need that poll, not
  // one read at the end — `begin_ledger` writes the totals only after the POST
  // begins, so the cache entry the commit starts from is all zeros.
  // State rather than `commitSession.isPending` read inline: the mutation is
  // declared below the queries, and a `refetchInterval` callback that react-query
  // may evaluate during their own render would reach it in its temporal dead zone.
  const [commitInFlight, setCommitInFlight] = useState(false);
  const fieldId = useId();

  const sessions = useQuery({
    queryKey: ["ticket-studio-sessions", workspaceSlug],
    queryFn: () => api.ticketStudioSessions(workspaceSlug),
    enabled: !!workspaceSlug && !!qc,
    // A scoper turn runs in the background now, so the reply arrives by polling
    // rather than in the response to whatever started it.
    refetchInterval: (query) =>
      commitInFlight ||
      (query.state.data ?? []).some((s) => s.run_status && s.run_status !== "idle")
        ? 2000
        : false,
  });

  const sessionById = useQuery({
    queryKey: ["ticket-studio-session", selectedSessionId],
    queryFn: () => api.ticketStudioSession(selectedSessionId!),
    enabled: Boolean(selectedSessionId) && !!qc,
    refetchInterval: (query) =>
      commitInFlight || (query.state.data && query.state.data.run_status !== "idle")
        ? 2000
        : false,
  });

  const studioWorkflows = useQuery({
    queryKey: ["studio-workflows"],
    queryFn: api.studioWorkflows,
    enabled: !!qc,
  });

  const selectedSession = useMemo(() => {
    if (!selectedSessionId) return null;
    return (
      sessions.data?.find((session) => session.id === selectedSessionId) ??
      sessionById.data ??
      null
    );
  }, [selectedSessionId, sessions.data, sessionById.data]);

  useEffect(() => {
    const workspace = sessionById.data?.workspace_slug;
    if (!workspace || workspace === workspaceSlug) return;
    setWorkspaceSlug(workspace);
  }, [sessionById.data?.workspace_slug, workspaceSlug]);

  useEffect(() => {
    if (!selectedSessionId || sessionById.isLoading || sessionById.isFetching) return;
    if (sessionById.isError) {
      navigateToStudio("tickets", true);
    }
  }, [selectedSessionId, sessionById.isError, sessionById.isLoading, sessionById.isFetching]);

  useEffect(() => {
    if (!isNewSession) return;
    const next = emptySessionDraft();
    try {
      const brief = sessionStorage.getItem(HOME_BAXTER_PROMPT_KEY);
      if (brief?.trim()) {
        next.brief = brief.trim();
        next.title = brief.trim().slice(0, 72);
        sessionStorage.removeItem(HOME_BAXTER_PROMPT_KEY);
      }
    } catch {
      /* silent-ok: private mode blocks sessionStorage; the draft simply does
         not prefill from the home composer and the user types it here. */
    }
    setNewDraft(next);
    setNewReferenceRepoIds([]);
  }, [isNewSession]);

  useEffect(() => {
    if (!selectedSession) {
      setLocalDraft([]);
      setDraftDirty(false);
      setAnswerDraft([]);
      setFinalizeOpen(false);
      return;
    }
    setLocalDraft(selectedSession.draft);
    setDraftDirty(false);
    setAnswerDraft(selectedSession.clarifying_answers);
    setExpandedDraftIndex(null);
    setFinalizeOpen(false);
  }, [selectedSession?.id, selectedSession?.draft, selectedSession?.updated_at, selectedSession?.clarifying_answers, selectedSession?.is_preview]);

  // The message list scrolls to its own tail, which now sits above the questions. Land on the
  // open round instead, so a new round is what the operator sees. Re-asserts on message count
  // as well as the questions, because messages arrive a commit later and re-run that scroll.
  const openQuestionsKey = (selectedSession?.clarifying_questions ?? []).join(" ");
  const messageCount = selectedSession?.messages.length ?? 0;
  useEffect(() => {
    if (!openQuestionsKey) return;
    // "end", not "nearest": the card can be taller than the chat body, and landing on its
    // foot keeps the newest question and the save control on screen.
    // Within the chat body only — see `scrollWithin` for what `scrollIntoView` did to the app frame.
    if (clarifyCardRef.current) scrollIntoScroller(clarifyCardRef.current, "end");
  }, [openQuestionsKey, messageCount]);

  // Asking for clarifications and answering them both return the updated session
  // and land it the same way: swap it into the cached list, then re-seed the
  // answer draft from what the server stored.
  const applyClarificationResult = (updated: TicketStudioSession) => {
    if (qc) {
      qc.setQueryData(["ticket-studio-sessions", workspaceSlug], (current: TicketStudioSession[] | undefined) =>
        current ? current.map((s) => (s.id === updated.id ? updated : s)) : [updated],
      );
    }
    setAnswerDraft(updated.clarifying_answers);
  };

  const requestClarifications = useMutation({
    meta: { errorTitle: "Request clarifications" },
    mutationFn: () => api.requestTicketStudioClarifications(selectedSessionId!),
    onSuccess: applyClarificationResult,
  });

  const saveClarifications = useMutation({
    meta: { errorTitle: "Save answers" },
    mutationFn: () => api.saveTicketStudioClarifications(selectedSessionId!, answerDraft),
    onSuccess: applyClarificationResult,
  });

  const createSession = useMutation({
    meta: { errorTitle: "Create studio session" },
    mutationFn: async () => {
      const created = await api.createTicketStudioSession({
        workspace_slug: workspaceSlug,
        title: newDraft.title.trim(),
        brief: newDraft.brief.trim(),
        parent_ticket_id: newDraft.parent_ticket_id || null,
        reference_repo_ids: newReferenceRepoIds,
      });
      if (newReferenceRepoIds.length > 0) {
        // With reference repos attached the survey comes first: the operator picks
        // which parts to pursue before anything is scoped into tickets.
        try {
          return await api.generateTicketStudioSurvey(created.id);
        } catch (error) {
          // The session is real and worth keeping, but the survey it was
          // created for is not there — say so instead of opening an empty one.
          pushToast({
            tone: "warning",
            title: "Session created without its survey",
            message: describeError(error, "The reference survey could not be generated"),
          });
          return created;
        }
      }
      try {
        // auto_scope: the server generates the breakdown itself when the scoper
        // has nothing to ask, so the chain is not lost if this page goes away.
        return await api.requestTicketStudioClarifications(created.id, true);
      } catch (error) {
        // The session exists, so keep it rather than throwing the operator's
        // brief away — but the scoper never ran, and a studio that opens empty
        // with no word said is indistinguishable from one with nothing to ask.
        pushToast({
          tone: "warning",
          title: "Session created without a breakdown",
          message: describeError(error, "Scoping did not start; retry it from the session"),
        });
        return created;
      }
    },
    onSuccess: (updated) => {
      if (qc) {
        qc.invalidateQueries({ queryKey: ["ticket-studio-sessions", workspaceSlug] });
        qc.setQueryData(["ticket-studio-sessions", workspaceSlug], (current: TicketStudioSession[] | undefined) =>
          current ? current.map((s) => (s.id === updated.id ? updated : s)) : [updated],
        );
      }
      navigateToStudioTicketSession(updated.id, true);
      setAnswerDraft(updated.clarifying_answers);
      setNewDraft(emptySessionDraft());
      setNewReferenceRepoIds([]);
    },
  });

  const startSmartImport = useMutation({
    meta: { errorTitle: "Start smart import" },
    mutationFn: async (filePaths: string[]) => {
      const preview = await api.previewTicketImportPaths({
        workspace_slug: workspaceSlug,
        file_paths: filePaths,
      });
      if (preview.tickets.length === 0) {
        throw new Error(
          preview.errors[0] || "No importable tickets found in the selected files.",
        );
      }
      const created = await api.createTicketStudioSession({
        workspace_slug: workspaceSlug,
        title:
          preview.tickets.length === 1
            ? preview.tickets[0].title
            : `Smart import (${preview.tickets.length} tickets)`,
        brief: `Imported from ${filePaths.length} file${filePaths.length === 1 ? "" : "s"} via smart import.`,
        is_preview: true,
        imported_tickets: preview.tickets,
      });
      try {
        // auto_scope: the server generates the breakdown itself when the scoper
        // has nothing to ask, so the chain is not lost if this page goes away.
        return await api.requestTicketStudioClarifications(created.id, true);
      } catch (error) {
        // The session exists, so keep it rather than throwing the operator's
        // brief away — but the scoper never ran, and a studio that opens empty
        // with no word said is indistinguishable from one with nothing to ask.
        pushToast({
          tone: "warning",
          title: "Session created without a breakdown",
          message: describeError(error, "Scoping did not start; retry it from the session"),
        });
        return created;
      }
    },
    onSuccess: (session) => {
      if (qc) {
        qc.invalidateQueries({ queryKey: ["ticket-studio-sessions", workspaceSlug] });
      }
      setSmartImportOpen(false);
      navigateToStudioTicketSession(session.id);
    },
  });

  const smartImportError = errorDetail(startSmartImport.error);

  const sendMessage = useMutation({
    meta: { errorTitle: "Send message" },
    mutationFn: (content: string) => api.sendTicketStudioMessage(selectedSessionId!, content),
    onSuccess: (updated) => {
      if (qc) {
        qc.setQueryData(["ticket-studio-sessions", workspaceSlug], (current: TicketStudioSession[] | undefined) =>
          current ? current.map((s) => (s.id === updated.id ? updated : s)) : [updated],
        );
      }
      setChatDraft("");
    },
  });

  const cacheSession = (updated: TicketStudioSession) => {
    if (!qc) return;
    qc.setQueryData(["ticket-studio-sessions", workspaceSlug], (current: TicketStudioSession[] | undefined) =>
      current ? current.map((s) => (s.id === updated.id ? updated : s)) : [updated],
    );
    qc.setQueryData(["ticket-studio-session", updated.id], updated);
  };

  // The scoper turn is an in-process model call with no run behind it, so the
  // only thing that unlocks a hung session is settling its pending row — and
  // until this existed, nothing but a server restart could.
  const stopTurn = useMutation({
    meta: { errorTitle: "Stop turn" },
    mutationFn: () => api.stopTicketStudioTurn(selectedSessionId!),
    onSuccess: (updated) => {
      cacheSession(updated);
    },
  });

  const generateScope = useMutation({
    meta: { errorTitle: "Generate scope" },
    mutationFn: () => api.generateTicketStudioScope(selectedSessionId!),
    onSuccess: (updated) => {
      if (qc) {
        qc.setQueryData(["ticket-studio-sessions", workspaceSlug], (current: TicketStudioSession[] | undefined) =>
          current ? current.map((s) => (s.id === updated.id ? updated : s)) : [updated],
        );
      }
    },
  });

  const saveDraft = useMutation({
    meta: { errorTitle: "Save draft" },
    mutationFn: () => api.updateTicketStudioDraft(selectedSessionId!, localDraft),
    onSuccess: (updated) => {
      if (qc) {
        qc.setQueryData(["ticket-studio-sessions", workspaceSlug], (current: TicketStudioSession[] | undefined) =>
          current ? current.map((s) => (s.id === updated.id ? updated : s)) : [updated],
        );
      }
      setDraftDirty(false);
    },
  });

  const commitSession = useMutation({
    meta: { errorTitle: "Create tickets" },
    mutationFn: (sessionId: string) => api.commitTicketStudioSession(sessionId),
    onMutate: () => setCommitInFlight(true),
    onSuccess: () => {
      if (qc) {
        qc.invalidateQueries({ queryKey: ["tickets", workspaceSlug] });
        qc.invalidateQueries({ queryKey: ["ticket-tree", workspaceSlug] });
      }
    },
    // On SETTLED, not onSuccess: a commit that fails is exactly the one whose
    // ledger has to be read back, because the counts in UI-STATE-ERROR's
    // sentence are the item number a half-commit's recovery needs. Both keys,
    // because `selectedSession` reads the list entry first and falls back to the
    // by-id one — invalidating only the list leaves the other stale.
    onSettled: () => {
      setCommitInFlight(false);
      if (qc) {
        qc.invalidateQueries({ queryKey: ["ticket-studio-sessions", workspaceSlug] });
        if (selectedSessionId) {
          qc.invalidateQueries({ queryKey: ["ticket-studio-session", selectedSessionId] });
        }
      }
    },
  });

  const deleteSession = useMutation({
    meta: { errorTitle: "Delete session" },
    mutationFn: (id: string) => api.deleteTicketStudioSession(id),
    onSuccess: () => {
      if (qc) {
        qc.invalidateQueries({ queryKey: ["ticket-studio-sessions", workspaceSlug] });
      }
      navigateToStudio("tickets", true);
    },
  });

  const saveRuntime = useMutation({
    meta: { errorTitle: "Save runtime settings" },
    mutationFn: (runtime: WorkspaceRuntimeSettings) =>
      api.setTicketStudioRuntime(selectedSessionId!, runtime),
    onSuccess: (saved) => {
      if (qc) {
        qc.setQueryData(["ticket-studio-sessions", workspaceSlug], (current: TicketStudioSession[] | undefined) =>
          current
            ? current.map((s) => (s.id === selectedSessionId ? { ...s, runtime: saved } : s))
            : current,
        );
      }
    },
  });

  // The panel outlives a session switch, so the mutation may be reporting on a
  // session other than the one on screen.
  const commit =
    selectedSessionId && commitSession.variables === selectedSessionId ? commitSession : null;

  const isPreview = selectedSession?.is_preview ?? false;
  // What the plan review surface reports, in its own vocabulary. `done` keeps a
  // committed plan read-only with no create button, which is also what stops a
  // second commit of a plan that already landed.
  //
  // A PREVIEW session's failure is not a half-landed plan: it finalizes an
  // import, its error is reported by `FinalizationConfirmation` below, and its
  // recovery is the confirmation dialog rather than the ledger's resume. So it
  // never reaches `error` here — the half-commit region would otherwise quote
  // ledger counts for a commit that keeps no ledger.
  const planCommitState: PlanCommitState = commit?.isPending
    ? "pending"
    : commit?.isError && !isPreview
      ? "error"
      : selectedSession?.status === "committed" || commit?.isSuccess
        ? "done"
        : "idle";
  // A failed commit is the surface's own alert region; a failed draft READ is a
  // StaleReadNotice over the last-good rows. They are different states, so the
  // commit error is handed over only when it is the one that happened.
  const planError = commit?.isError && !isPreview ? commit.error : sessionById.error;

  const importedTickets = selectedSession?.imported_tickets ?? [];
  const isReadOnly = selectedSession?.status === "committed";
  const selectedCount = localDraft.filter((item) => item.selected).length;
  // The commit is one batch, so one over-cap draft is refused server-side with
  // nothing on screen saying which row. Named here instead, before the request;
  // the row's own mark is in the table's Title cell.
  const overCapTitle = overCapCommitTitle(localDraft);
  const runtime = selectedSession?.runtime ?? DEFAULT_RUNTIME;
  const modelLabel = runtimeSummaryLabel(runtime, runtimeOptions);
  const hasOpenQuestions = (selectedSession?.clarifying_questions.length ?? 0) > 0;
  const clarifyingResolved = selectedSession?.clarifying_resolved ?? true;
  const answersDirty =
    hasOpenQuestions &&
    answerDraft.some(
      (answer, index) => answer.trim() !== (selectedSession?.clarifying_answers[index] ?? "").trim(),
    );
  const answersComplete =
    !hasOpenQuestions ||
    (selectedSession?.clarifying_questions.every((_, index) => answerDraft[index]?.trim()) ?? false);
  // Saving answers hands straight back to the scoper, so it is a thinking turn like any other.
  // The server's run_status is what keeps this true across a reload — the mutation
  // flags only cover the gap before the first poll reports the turn running.
  const isAssistantThinking =
    (selectedSession?.run_status ?? "idle") !== "idle" ||
    sendMessage.isPending ||
    requestClarifications.isPending ||
    generateScope.isPending ||
    createSession.isPending ||
    saveClarifications.isPending;

  const updateDraftItem = (index: number, patch: Partial<TicketStudioDraftItem>) => {
    setLocalDraft((items) => items.map((item, idx) => (idx === index ? { ...item, ...patch } : item)));
    setDraftDirty(true);
  };

  const expandedDraftItem =
    expandedDraftIndex != null ? (localDraft[expandedDraftIndex] ?? null) : null;

  const selectedWorkspace = workspaces.find((ws) => ws.slug === workspaceSlug);

  const renderDraftPanel = () => (
    <aside
      className={`ticket-studio-drafts${selectedSession ? " ticket-studio-drafts--plan" : ""}`}
    >
      <div className="ticket-studio-drafts-header">
        <span className="ticket-studio-drafts-title">Draft tickets</span>
        {isPreview && (
          <span data-testid="preview-state-indicator" className="preview-badge">
            Preview
          </span>
        )}
        {selectedSession && (
          <span className="ticket-studio-selected-badge">{selectedCount} selected</span>
        )}
        {selectedSession && !isReadOnly && draftDirty && (
          <button
            type="button"
            className="btn-secondary btn-compact"
            style={{ marginLeft: "auto" }}
            disabled={saveDraft.isPending}
            onClick={() => saveDraft.mutate()}
          >
            Save edits
          </button>
        )}
      </div>

      {importedTickets.length > 0 && (
        <div style={{ marginBottom: 16, paddingBottom: 16, borderBottom: "1px solid var(--bd)" }}>
          <div style={{ fontSize: "var(--fs-micro)", fontWeight: 600, color: "var(--txm)", marginBottom: 8, textTransform: "uppercase", letterSpacing: 0.5 }}>
            Imported Tickets
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {importedTickets.map((ticket) => (
              <div
                key={ticket.external_id}
                data-testid="imported-ticket-item"
                className="ticket-imported-item"
              >
                <div style={{ fontWeight: 500, marginBottom: 2 }}>
                  {ticket.title}
                </div>
                <div style={{ fontSize: "var(--fs-micro)", color: "var(--txm)", display: "flex", gap: 8 }}>
                  <span className={`ticket-draft-type ${ticket.work_item_type}`}>
                    {workItemTypeLabel(ticket.work_item_type)}
                  </span>
                  {ticket.priority && <span>P{ticket.priority}</span>}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {selectedSession && (
        <ReferenceReposSection
          session={selectedSession}
          isReadOnly={isReadOnly}
          onSessionUpdated={cacheSession}
        />
      )}

      {!selectedSession ? (
        <p className="studio-preview-hint">Start a scoping session to generate draft tickets.</p>
      ) : (
        /*
         * The plan review table, which replaces the `ticket-draft-card` list for
         * every session: `UI-QUESTION` conditions it on nothing, the per-workspace
         * grouping and the filter bar are both specified "always on", and six
         * fields over hundreds of rows trips `findUsabilityProblems`' `tabular-list`
         * whatever the workspace count. Its footer carries the one action, so the
         * panel's own commit button went with the card list.
         */
        <TicketStudioPlanReview
          items={localDraft}
          documents={selectedSession.documents}
          planWorkspaces={selectedSession.plan_workspaces}
          commitState={planCommitState}
          ledger={selectedSession.commit_ledger}
          isLoading={sessionById.isLoading}
          error={planError}
          onToggleInclude={(ref, include) => {
            const index = localDraft.findIndex((item) => item.ref === ref);
            if (index >= 0) updateDraftItem(index, { selected: include });
          }}
          onOpenItem={(ref) => {
            const index = localDraft.findIndex((item) => item.ref === ref);
            if (index >= 0) setExpandedDraftIndex(index);
          }}
          onCommit={() => {
            if (isPreview) setFinalizeOpen(true);
            else commitSession.mutate(selectedSession.id);
          }}
          /*
           * Resuming re-posts the same commit: the server skips every ref its
           * ledger already holds, which is what makes a second press safe. Only
           * the plan commit keeps that ledger, so a preview import is offered no
           * resume and keeps its footer instead.
           */
          onResume={isPreview ? undefined : () => commitSession.mutate(selectedSession.id)}
          onScope={() => generateScope.mutate()}
          commitBlockedReason={
            overCapTitle ?? (draftDirty ? "Save draft edits before committing" : undefined)
          }
          commitActionLabel={isPreview ? "Confirm to finalize" : undefined}
          sessionWorkspace={selectedSession.workspace_slug}
        />
      )}

      {commit && !commit.isIdle && (
        <FinalizationConfirmation
          result={commit.data ?? null}
          isLoading={commit.isPending}
          error={commit.isError ? (commit.error as Error).message : null}
          onClose={() => commit.reset()}
        />
      )}
    </aside>
  );

  return (
    <>
      <div className="ticket-studio-shell">
        <aside className="ticket-studio-rail">
          <div className="studio-library-section-label">Workspace</div>
          <StudioWorkspacePicker
            workspaces={workspaces}
            value={workspaceSlug}
            onChange={(slug) => {
              setWorkspaceSlug(slug);
              navigateToStudio("tickets");
            }}
          />

          <button
            type="button"
            className="studio-library-cta"
            style={{ marginBottom: 8 }}
            onClick={() => navigateToStudioTicketSessionNew()}
          >
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4">
              <path d="M12 5v14M5 12h14" />
            </svg>
            New scope
          </button>

          <button
            type="button"
            className="btn-secondary ticket-studio-smart-import-btn"
            style={{ marginBottom: 16 }}
            onClick={() => {
              startSmartImport.reset();
              setSmartImportOpen(true);
            }}
          >
            Smart import
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
              <path d="M12 3v12m0 0 4-4m-4 4-4-4M5 21h14" />
            </svg>
          </button>

          <div className="studio-library-section-label">Sessions</div>
          <div className="ticket-studio-session-list">
            {(sessions.data ?? []).map((session) => (
              <button
                key={session.id}
                type="button"
                className={`ticket-studio-session-item${selectedSessionId === session.id ? " active" : ""}`}
                onClick={() => navigateToStudioTicketSession(session.id)}
              >
                <div className="ticket-studio-session-title">{session.title}</div>
                <div className="ticket-studio-session-meta">
                  {session.status !== "committed" && (
                    <span className="ticket-studio-status-draft">{session.status}</span>
                  )}
                  <span>
                    {session.draft.length} draft ticket{session.draft.length === 1 ? "" : "s"}
                  </span>
                </div>
              </button>
            ))}
          </div>
        </aside>

        <div className="ticket-studio-chat">
          {!selectedSessionId ? (
            <>
              <div className="ticket-studio-chat-header">
                <h2 className="ticket-studio-chat-title">New feature scope</h2>
                <p className="ticket-studio-chat-sub">
                  Describe a feature and let the Planner agent decompose it into milestones, capabilities, and tasks.
                </p>
              </div>
              <div className="ticket-studio-chat-body ticket-studio-chat-body--new">
                <div className="ticket-studio-new-scope">
                  <div className="studio-field">
                    <label htmlFor={`${fieldId}-title`} className="studio-field-label">Feature title</label>
                    <Input
                      id={`${fieldId}-title`}
                      className="studio-input"
                      value={newDraft.title}
                      onChange={(e) => setNewDraft({ ...newDraft, title: e.target.value })}
                      placeholder="e.g. Ticket Studio"
                    />
                  </div>

                  <ParentTicketSelector
                    workspaceSlug={workspaceSlug}
                    value={newDraft.parent_ticket_id || null}
                    onChange={(parentId) =>
                      setNewDraft((draft) => ({ ...draft, parent_ticket_id: parentId ?? "" }))
                    }
                    allowNone
                    noneLabel="None (root feature or milestone)"
                    label="Optional parent"
                    hint="Scope under an existing milestone, feature, or capability."
                  />

                  <div className="studio-field">
                    <label htmlFor={`${fieldId}-brief`} className="studio-field-label">Feature brief</label>
                    <Textarea
                      id={`${fieldId}-brief`}
                      className="studio-textarea"
                      value={newDraft.brief}
                      onChange={(e) => setNewDraft({ ...newDraft, brief: e.target.value })}
                      placeholder="Problem, users, constraints, success metrics, technical notes…"
                    />
                  </div>

                  <ReferenceRepoPicker
                    workspaceSlug={workspaceSlug}
                    selectedIds={newReferenceRepoIds}
                    onChange={setNewReferenceRepoIds}
                    disabled={createSession.isPending}
                  />

                  <button
                    type="button"
                    className="studio-library-cta"
                    style={{ width: "fit-content" }}
                    disabled={!newDraft.title.trim() || createSession.isPending}
                    onClick={() => createSession.mutate()}
                  >
                    {createSession.isPending ? "Starting scope…" : "Start scoping session"}
                  </button>
                  {createSession.isError && (
                    <p className="modal-hint" style={{ color: "var(--rdl)", marginTop: 8 }}>
                      {(createSession.error as Error).message}
                    </p>
                  )}
                </div>
              </div>
            </>
          ) : selectedSession ? (
            <>
              <div className="ticket-studio-chat-header">
                <div style={{ display: "flex", alignItems: "flex-start", gap: 14 }}>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <h2 className="ticket-studio-chat-title">{selectedSession.title}</h2>
                    <p className="ticket-studio-chat-sub">
                      {isReadOnly ? "Committed to workspace" : "Chat with the scoper to refine scope"}
                      {selectedSession.parent_ticket_title ? (
                        <>
                          {" "}
                          · under <span style={{ color: "var(--tx)" }}>{selectedSession.parent_ticket_title}</span>
                        </>
                      ) : null}
                    </p>
                  </div>
                  {!isReadOnly && (
                    <button
                      type="button"
                      className="ticket-studio-delete-btn"
                      disabled={deleteSession.isPending}
                      onClick={() => deleteSession.mutate(selectedSession.id)}
                    >
                      Delete
                      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                        <path d="M3 6h18M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6" />
                      </svg>
                    </button>
                  )}
                </div>
              </div>

              <div className="ticket-studio-chat-body">
                {selectedSession.summary && (
                  <div className="ticket-studio-msg-row">
                    <BaxterAvatar variant="head" state="idle" label={TRIAGE_AGENT_NAME} />
                    <div className="lg-chat-reply">
                      <div>{selectedSession.summary}</div>
                    </div>
                  </div>
                )}

                {hasOpenQuestions && isReadOnly && (
                  <div className="ticket-studio-clarify-card">
                    <div className="studio-card-title">Clarifying questions</div>
                    <ul style={{ margin: "6px 0 0", paddingLeft: 18, fontSize: "var(--fs-small)", color: "var(--txm)" }}>
                      {selectedSession.clarifying_questions.map((q, index) => (
                        <li key={q}>
                          <div>{q}</div>
                          {selectedSession.clarifying_answers[index] && (
                            <div style={{ color: "var(--txl)", marginTop: 2 }}>
                              {selectedSession.clarifying_answers[index]}
                            </div>
                          )}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                <TicketStudioChatMessages
                  messages={selectedSession.messages}
                  emptyMessage="Review the brief for questions, then generate tickets."
                  isThinking={isAssistantThinking}
                  activeTurnId={selectedSession.active_turn_id}
                  thinkingMessage={`${TRIAGE_AGENT_NAME} is thinking…`}
                />

                {/* Last in the chat body: an open round of questions is the newest thing
                    the scoper said, so it reads — and scrolls to — as the latest event. */}
                {hasOpenQuestions && !isReadOnly && (
                  <div ref={clarifyCardRef} className="ticket-studio-clarify-card" data-testid="clarify-card">
                    <div className="studio-card-title" style={{ marginBottom: 8 }}>
                      Clarifying questions
                    </div>
                    <p className="studio-card-hint" style={{ marginTop: 0 }}>
                      Answer these before generating tickets.
                    </p>
                    {selectedSession.clarifying_questions.map((question, index) => (
                      <div key={question} className="studio-field" style={{ marginBottom: 10 }}>
                        <label htmlFor={`${fieldId}-answer-${index}`} className="studio-field-label">{question}</label>
                        <Textarea
                          id={`${fieldId}-answer-${index}`}
                          className="studio-textarea"
                          style={{ minHeight: 56 }}
                          value={answerDraft[index] ?? ""}
                          disabled={saveClarifications.isPending}
                          onChange={(e) =>
                            setAnswerDraft((current) => {
                              const next = [...current];
                              next[index] = e.target.value;
                              return next;
                            })
                          }
                        />
                      </div>
                    ))}
                    <button
                      type="button"
                      className="btn-secondary btn-compact"
                      disabled={!answersComplete || saveClarifications.isPending || !answersDirty}
                      onClick={() => saveClarifications.mutate()}
                    >
                      {saveClarifications.isPending ? "Saving…" : "Save answers"}
                    </button>
                    {!clarifyingResolved && (
                      <p className="modal-hint" style={{ margin: "8px 0 0", color: "var(--amb)" }}>
                        Answers go straight back to the scoper.
                      </p>
                    )}
                  </div>
                )}
              </div>

              {!isReadOnly && (
                <TicketStudioComposer
                    value={chatDraft}
                    onChange={setChatDraft}
                    onSubmit={() => sendMessage.mutate(chatDraft.trim())}
                    placeholder="Ask to refine scope, split work, or tighten acceptance criteria…"
                    isSending={isAssistantThinking}
                    onStop={() => stopTurn.mutate()}
                    isStopping={stopTurn.isPending}
                    disabled={isAssistantThinking}
                    modelLabel={`Model · ${modelLabel}`}
                    modelDisabled={!runtimeOptions}
                    onModelClick={() => setModelModalOpen(true)}
                    onReviewBrief={() => requestClarifications.mutate()}
                    onGenerateTickets={() => generateScope.mutate()}
                    reviewPending={requestClarifications.isPending}
                    generatePending={generateScope.isPending}
                    generateDisabled={!clarifyingResolved || isAssistantThinking}
                    generateTitle={!clarifyingResolved ? "Answer clarifying questions first" : undefined}
                />
              )}
            </>
          ) : null}
        </div>

        {/* No column of "nothing yet" beside the new-scope form: the drafts
            panel appears once there is a session or an import preview to show. */}
        {selectedSession ? renderDraftPanel() : null}
      </div>

      <TicketStudioDraftModal
        item={expandedDraftItem}
        allItems={localDraft}
        workflowOptions={studioWorkflows.data ?? []}
        planWorkspaces={selectedSession?.plan_workspaces ?? []}
        isOpen={expandedDraftIndex != null}
        readOnly={isReadOnly || isPreview}
        onClose={() => setExpandedDraftIndex(null)}
        onSave={
          isReadOnly || isPreview
            ? undefined
            : (updated) => {
                if (expandedDraftIndex == null) return;
                updateDraftItem(expandedDraftIndex, updated);
              }
        }
      />

      <ImportTicketsModal
        open={smartImportOpen}
        workspaceSlug={workspaceSlug}
        initialBrowsePath={selectedWorkspace?.repo_path?.trim() || "."}
        initialMode="smart"
        lockMode
        isLoading={startSmartImport.isPending}
        errorMessage={smartImportError}
        onClose={() => {
          if (startSmartImport.isPending) return;
          setSmartImportOpen(false);
          startSmartImport.reset();
        }}
        onContinue={async (filePaths) => {
          await startSmartImport.mutateAsync(filePaths);
        }}
      />

      <TriageModelModal
        open={modelModalOpen}
        runtime={runtime}
        runtimeOptions={runtimeOptions}
        isSaving={saveRuntime.isPending}
        onClose={() => setModelModalOpen(false)}
        onSave={async (next) => {
          await saveRuntime.mutateAsync(next);
        }}
      />

      <FinalizeImportDialog
        open={isPreview && finalizeOpen}
        ticketCount={selectedCount}
        importedTickets={importedTickets}
        onCancel={() => setFinalizeOpen(false)}
        onConfirm={() => {
          // The result and any refusal show in the drafts panel, which the dialog covers.
          setFinalizeOpen(false);
          if (selectedSession) commitSession.mutate(selectedSession.id);
        }}
      />
    </>
  );
}
