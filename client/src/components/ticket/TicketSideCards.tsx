import type { TicketDetail, TicketTreeNode, WorkItemType } from "../../api/client";
import type { TicketWork } from "../../hooks/useTicketWork";
import { DRIVE_TICKET_TO_DONE_PROMPT } from "../../lib/dockChatPrompts";
import { WorkbenchCard } from "../chat/workbench/WorkbenchCard";
import { ApprovalsView } from "../dashboard/ApprovalsView";
import { TicketMergeQueueStrip } from "../mergeQueue/TicketMergeQueueStrip";
import { Button } from "../ui/Button";
import { TicketDoneCheck } from "./TicketDoneCheck";
import { TicketFailurePanel } from "./TicketFailurePanel";
import { TicketWorkflowColumn } from "./TicketWorkflowColumn";
import "../chat/ChatSideCard.css";
import "./TicketSideCards.css";

type SubTicketParent = { id: string; title: string; work_item_type: WorkItemType; workspace_slug?: string };

/**
 * The ticket's own components, floating beside its chat as separate cards.
 *
 * Not copies: each card is the ticket page's component (its workflow column,
 * failure panel, approvals and merge-queue strip, criteria included) or a body
 * the chat primitives share (`TicketDoneCheck`), so a fix to one is a fix to all.
 * Finish leads, because finishing the ticket is what the thread is for.
 */
export function TicketSideCards({
  ticket,
  work,
  overlay,
  busy,
  controls,
  expandedIds,
  onDrive,
  onCollapse,
  onOpenTicket,
  onToggleChild,
  onAddChild,
}: {
  ticket: TicketDetail;
  work: TicketWork;
  /** A narrow window: the cards float over the thread, so Escape and a click outside close them. */
  overlay: boolean;
  /** A turn is in flight. */
  busy: boolean;
  controls: React.ReactNode;
  expandedIds: Set<string>;
  onDrive: (prompt: string) => void;
  onCollapse: () => void;
  onOpenTicket: (id: string) => void;
  onToggleChild: (id: string) => void;
  onAddChild: (parent: SubTicketParent | TicketTreeNode) => void;
}) {
  const failing = work.hasRunErrors || ticket.state === "blocked";
  return (
    <>
      {overlay ? (
        <Button
          variant="plain"
          className="chat-side-card-scrim"
          aria-label="Close the ticket cards"
          tabIndex={-1}
          onClick={onCollapse}
        />
      ) : null}
      <aside className="chat-side-card ticket-side-cards" aria-label="Ticket cards">
        <header className="chat-side-card-head">
          <h2>Ticket</h2>
          {controls}
        </header>

        <WorkbenchCard title="Finish">
          <TicketDoneCheck ticketId={ticket.id} />
          <Button
            variant="primary"
            disabled={busy}
            title={busy ? "Baxter is working; this is available when the turn ends" : undefined}
            onClick={() => {
              if (overlay) onCollapse();
              onDrive(DRIVE_TICKET_TO_DONE_PROMPT);
            }}
          >
            {busy ? "Baxter is working…" : "Ask Baxter to finish this"}
          </Button>
        </WorkbenchCard>

        {failing ? (
          <TicketFailurePanel
            ticket={ticket}
            runs={work.ticketRuns.data ?? []}
            isActive={work.hasActiveRun || ticket.workflow_stage_status === "running"}
            onOpenRunLog={work.setLogRunId}
          />
        ) : null}

        {work.pendingApprovalCount > 0 ? (
          <WorkbenchCard title="Needs you" meta={String(work.pendingApprovalCount)}>
            <ApprovalsView ticket={ticket} />
          </WorkbenchCard>
        ) : null}

        <TicketMergeQueueStrip ticketId={ticket.id} />

        <TicketWorkflowColumn
          ticket={ticket}
          work={work}
          expandedIds={expandedIds}
          onOpenTicket={onOpenTicket}
          onToggleChild={onToggleChild}
          onAddChild={onAddChild}
        />
      </aside>
    </>
  );
}
