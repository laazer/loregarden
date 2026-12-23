import { useEffect, useMemo, useState, type ReactNode } from "react";

import type { TicketDetail, TicketTreeNode, WorkItemType } from "../../api/client";
import { useApprovalResolution } from "../../hooks/useApprovalResolution";
import { WORKBENCH_OVERLAY_QUERY } from "../../hooks/useChatWorkbench";
import { useMediaQuery } from "../../hooks/useMediaQuery";
import { useTicketApprovals } from "../../hooks/useTicketApprovals";
import { useTicketChatSession } from "../../hooks/useTicketChatSession";
import type { TicketWork } from "../../hooks/useTicketWork";
import { canSendMessage, isTurnInFlight, sendCardAnswer, showsChatWalker } from "../../lib/chatSession";
import { postedQuestionIds } from "../../lib/operatorQuestions";
import { COMPOSER_PLACEHOLDER, TICKET_NOT_STARTED_PROMPTS } from "../../lib/dockChatPrompts";
import { TRIAGE_AGENT_NAME } from "../../lib/triageAgent";
import { placeRunSteps } from "../../lib/ticketChatSteps";
import type { TimelineVisit } from "../../lib/ticketTimeline";
import { navigateToReview } from "../../lib/useAppNavigation";
import { describeError } from "../../state/toastStore";
import { formatApprovalResolveError } from "../../utils/approvalErrors";
import { BaxterHero, BaxterWelcomeIntro } from "../chat/BaxterWelcome";
import { ChatPromptRow } from "../chat/ChatPromptRow";
import { ChatWaitStatus } from "../chat/ChatWaitStatus";
import { ChatWaitLogButton } from "../chat/ChatWaitLogDialog";
import { useTicketTimeline, VisitItem } from "../dashboard/TicketTimeline";
import { PendingApprovalsSection } from "../PendingApprovalsSection";
import { StudioChatComposer, StudioChatMessages } from "../studio/StudioChat";
import { Button } from "../ui/Button";
import { TicketSideCards } from "./TicketSideCards";
import "./TicketChatView.css";

type SubTicketParent = { id: string; title: string; work_item_type: WorkItemType; workspace_slug?: string };

const KIND = "ticket-triage";

/** The welcome's one line on where the ticket stands and what is waiting on you. */
function standing(ticket: TicketDetail, approvals: number): string {
  const parts: string[] = [];
  if (approvals) parts.push(`${approvals} approval${approvals === 1 ? "" : "s"} waiting`);
  const stage = ticket.workflow_stage_name;
  if (ticket.state === "done") parts.push("Done");
  else if (ticket.state === "blocked") parts.push(stage ? `Blocked at ${stage}` : "Blocked");
  else if (ticket.workflow_stage_status === "running") parts.push(stage ? `${stage} running` : "Running");
  else parts.push(stage ? `At ${stage}, nothing running` : "Nothing running");
  return parts.join(" · ");
}

/**
 * The ticket page's Chat view: Baxter's thread on this ticket, laid out as the
 * main chat is, with the ticket's own cards floating beside it.
 *
 * The same thread the dock shows on this ticket (`useTicketChatSession`), not a
 * second conversation; on this view the dock steps aside so there is one
 * composer. The thread's job is to finish the ticket on main
 * (`agents/ticket_drive_prompt.py`); Ask Baxter to finish this, on the Finish card, says go.
 */
export function TicketChatView({
  ticket,
  work,
  expandedIds,
  onOpenTicket,
  onToggleChild,
  onAddChild,
}: {
  ticket: TicketDetail;
  work: TicketWork;
  expandedIds: Set<string>;
  onOpenTicket: (id: string) => void;
  onToggleChild: (id: string) => void;
  onAddChild: (parent: SubTicketParent | TicketTreeNode) => void;
}) {
  const session = useTicketChatSession(ticket.id);
  const approvals = useTicketApprovals(ticket.id);
  const resolve = useApprovalResolution(ticket.id);
  const overlay = useMediaQuery(WORKBENCH_OVERLAY_QUERY);
  const [cardsOpen, setCardsOpen] = useState(!overlay);
  const [draft, setDraft] = useState("");

  // Floating over the thread, the cards are a detour: Escape puts them away.
  useEffect(() => {
    if (!overlay || !cardsOpen) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setCardsOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [overlay, cardsOpen]);

  const send = (text: string) => {
    const body = text.trim();
    if (!body || !canSendMessage(session)) return;
    setDraft("");
    void session.send(body, { queueIfBusy: session.isBusy }).catch(() => {
      // silent-ok: the send mutation's meta.errorTitle toasts the failure, and
      // session.error renders it under the composer.
      setDraft(body);
    });
  };
  const stop = () =>
    void session.stop().catch(() => {
      // silent-ok: stop is a mutation with meta.errorTitle; the global toast reports it.
    });

  // A question an agent asked is posted into the thread as its own card; listing
  // it again in the trailing ask would show the same question twice.
  const carded = useMemo(() => postedQuestionIds(session.messages), [session.messages]);
  const pending = (approvals.data ?? []).filter((approval) => !carded.has(approval.id));
  // The thread is the ticket's whole story: what was said, and between it the
  // stages that ran, each where it ended. A stage still running sits after every
  // message, so what is live is always the newest thing and streams in place.
  const live = work.hasActiveRun || ticket.workflow_stage_status === "running";
  const { ledger, timeline } = useTicketTimeline(ticket.id, live);
  const placed = useMemo(() => placeRunSteps(session.messages, timeline.visits), [session.messages, timeline.visits]);
  const stageNames = useMemo(() => new Map(ticket.stages.map((s) => [s.key, s.name])), [ticket.stages]);
  const newestKey = timeline.visits.at(-1)?.key ?? null;
  const steps = (visits: readonly TimelineVisit[]): ReactNode =>
    visits.length ? (
      <ol className="tl-list ticket-chat-steps" aria-label="Stages that ran">
        {visits.map((visit) => (
          <VisitItem
            key={visit.key}
            visit={visit}
            stageName={stageNames.get(visit.visit.stage_key) ?? visit.visit.stage_key}
            ticketId={ticket.id}
            isLatest={visit.key === newestKey}
            // The failure card beside the thread carries the failed output;
            // here each attempt keeps its own excerpt.
            shownAbove={null}
            openFailed={false}
            onOpenRunLog={work.setLogRunId}
          />
        ))}
      </ol>
    ) : null;
  // Empty is nothing said and nothing run: until the ledger answers, the thread
  // may yet have stages in it, so the welcome waits for it.
  const empty =
    !session.isLoading &&
    !ledger.isPending &&
    session.messages.length === 0 &&
    timeline.visits.length === 0 &&
    pending.length === 0 &&
    !session.isBusy;
  const toggle = (
    <Button
      variant="plain"
      className="chat-side-card-icon-btn"
      aria-pressed={cardsOpen}
      aria-label={cardsOpen ? "Hide the ticket cards" : "Show the ticket cards"}
      title={cardsOpen ? "Hide the ticket cards" : "Show the ticket cards"}
      onClick={() => setCardsOpen(!cardsOpen)}
    >
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
        <rect x="3" y="4" width="18" height="16" rx="2" />
        <path d="M15 4v16" />
      </svg>
    </Button>
  );

  return (
    <div className="ticket-chat">
      <div className="ticket-chat-main">
        {cardsOpen ? null : <div className="ticket-chat-controls">{toggle}</div>}
        <div className="ticket-chat-thread">
          {session.loadError ? (
            <p className="ticket-chat-note" role="alert">
              This ticket's conversation could not be loaded. It retries on its own; you can still send.
            </p>
          ) : null}
          {ledger.isError ? (
            <div className="ticket-chat-note ticket-chat-note--row" role="alert">
              <span>
                The stages that ran could not be loaded: {describeError(ledger.error, "The request failed.")}
              </span>
              <Button variant="secondary" compact onClick={() => void ledger.refetch()} disabled={ledger.isFetching}>
                Try again
              </Button>
            </div>
          ) : null}
          {empty ? (
            <div className="baxter-chat-welcome">
              <BaxterWelcomeIntro
                now={new Date()}
                summary={standing(ticket, pending.length)}
                note={
                  <p className="baxter-chat-scope-note">
                    Baxter drives {ticket.external_id} to done on main: its blockers, its criteria, its landing.
                  </p>
                }
              />
              <BaxterHero>
                <StudioChatComposer
                  value={draft}
                  onChange={setDraft}
                  onSubmit={() => send(draft)}
                  onStop={stop}
                  placeholder={COMPOSER_PLACEHOLDER[KIND]}
                  sendLabel="Ask Baxter"
                  isSending={session.isBusy}
                  isStopping={session.isStopping}
                  error={session.error}
                  variant="dock"
                  iconOnlySend={false}
                />
                <ChatPromptRow prompts={TICKET_NOT_STARTED_PROMPTS} disabled={isTurnInFlight(session)} onPick={send} />
              </BaxterHero>
            </div>
          ) : (
            <StudioChatMessages
              messages={session.messages}
              emptyMessage={session.isLoading ? "" : undefined}
              isThinking={showsChatWalker(session.isBusy, session.runStatus) && pending.length === 0}
              trailingStatus={session.runStatus === "waiting" && session.wait ? <ChatWaitStatus wait={session.wait} logAction={<ChatWaitLogButton wait={session.wait} />} /> : null}
              thinkingMessage="Baxter is looking…"
              activeTurnId={session.activeTurnId}
              assistantLabel="Baxter"
              showAssistantAvatar={false}
              className="ticket-chat-messages"
              leadingContent={steps(placed.leading)}
              afterTurn={(message) => steps(placed.after.get(message.id) ?? [])}
              trailingActivity={steps(placed.trailing)}
              role="group"
              aria-label="Conversation"
              onPrimitiveSubmit={(content, options) =>
                sendCardAnswer(session, content, options?.answersQuestion, { agentName: TRIAGE_AGENT_NAME })
              }
              trailingAsk={
                pending.length ? (
                  <PendingApprovalsSection
                    variant="ask"
                    approvals={pending}
                    ticketExternalId={ticket.external_id}
                    submittingApprovalId={resolve.isPending ? (resolve.variables?.id ?? null) : null}
                    submitError={resolve.isError ? formatApprovalResolveError(resolve.error) : null}
                    onApprove={(approval, payload) => resolve.mutate({ id: approval.id, action: "approve", ...payload })}
                    onRecheck={(approval, payload) => resolve.mutate({ id: approval.id, action: "recheck", ...payload })}
                    onReject={(approval, payload) => resolve.mutate({ id: approval.id, action: "reject", ...payload })}
                    onIgnore={(approval, reason) => resolve.mutate({ id: approval.id, action: "ignore", response: reason })}
                    onOpenReview={navigateToReview}
                  />
                ) : null
              }
            />
          )}
        </div>
        {empty ? null : (
        <div className="ticket-chat-dock">
          <StudioChatComposer
            value={draft}
            onChange={setDraft}
            onSubmit={() => send(draft)}
            onStop={stop}
            placeholder={COMPOSER_PLACEHOLDER[KIND]}
            isSending={session.isBusy}
            sendsWhileBusy={canSendMessage(session)}
            isStopping={session.isStopping}
            error={session.error}
            variant="dock"
          />
        </div>
        )}
      </div>
      {cardsOpen ? (
        <TicketSideCards
          ticket={ticket}
          work={work}
          overlay={overlay}
          busy={isTurnInFlight(session)}
          controls={toggle}
          expandedIds={expandedIds}
          onDrive={send}
          onCollapse={() => setCardsOpen(false)}
          onOpenTicket={onOpenTicket}
          onToggleChild={onToggleChild}
          onAddChild={onAddChild}
        />
      ) : null}
    </div>
  );
}
