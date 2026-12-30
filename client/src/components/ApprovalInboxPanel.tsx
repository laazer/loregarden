import type { CSSProperties } from "react";

import { useDialogDismiss } from "../hooks/useDialogDismiss";
import { useDialogFocusTrap } from "../hooks/useDialogFocusTrap";
import { type Approval } from "../api/client";
import { navigateToReview, navigateToTicket } from "../lib/useAppNavigation";
import { useNotificationStore } from "../state/notificationStore";
import { useUiStore, type InboxSectionKey } from "../state/uiStore";
import { floorField } from "../lib/hive/floorText";
import { Button } from "./ui/Button";
import { IconCloseButton } from "./IconCloseButton";
import { InboxSection } from "./inbox/InboxSection";
import { ApprovalsList, usePendingApprovalCount } from "./inbox/ApprovalsList";
import { InboxClear } from "./inbox/InboxClear";
import { NothingYet } from "./garden/GardenState";
import { PaneSkeleton } from "./ui/PaneSkeleton";

function toneAccent(tone: string): string {
  if (tone === "error") return "var(--rdl)";
  if (tone === "success") return "var(--grn)";
  if (tone === "warning") return "var(--aml)";
  return "var(--txm)";
}

function formatWhen(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

/**
 * Combined approvals + queue notifications drawer.
 *
 * Approvals need action; notifications are a durable log of run events that
 * survive toast dismiss and clear individually or all at once.
 *
 * The approvals half now lives in `inbox/ApprovalsList`, because a view pane
 * wants exactly that half and none of what makes this a drawer. What stays here
 * is what is genuinely singular: the open flag, the overlay, the notification
 * log, and the navigation out of a card into the ticket it is blocking.
 *
 * ## Scoped to one run
 *
 * The Machine Floor's blocked and awaiting rows open this drawer *about one
 * run*, and an unfiltered drawer is not an action: measured 2026-11-27 it held
 * 14 pending approvals, 9 of them over a week old, the oldest from 2026-10-03.
 * So while `inboxFocusRun` is set, that run's workspace section is the only one
 * expanded and focus lands in the card holding its ticket.
 *
 * The scoping is **derived** from that field at render time and never written
 * into `inboxCollapsed`, which IS persisted: one scoped open must not rewrite
 * the operator's saved folding for good.
 */
export function ApprovalInboxPanel() {
  const inboxOpen = useUiStore((s) => s.inboxOpen);
  const setInboxOpen = useUiStore((s) => s.setInboxOpen);
  const inboxCollapsed = useUiStore((s) => s.inboxCollapsed);
  const toggleSection = useUiStore((s) => s.toggleInboxSection);
  const focusRun = useUiStore((s) => s.inboxFocusRun);
  const isCollapsed = (key: InboxSectionKey) => inboxCollapsed.includes(key);
  /**
   * Which workspace groups are folded.
   *
   * Scoped: everything but the run's own, derived, so closing the drawer
   * restores the operator's own folding exactly. Unscoped: the persisted set.
   */
  const isWorkspaceCollapsed = (slug: string): boolean => {
    if (focusRun?.workspaceSlug) return slug !== focusRun.workspaceSlug;
    return isCollapsed(`approvals/${slug}`);
  };
  const notifications = useNotificationStore((s) => s.notifications);
  const dismissNotification = useNotificationStore((s) => s.dismiss);
  const clearNotifications = useNotificationStore((s) => s.clear);

  // Every workspace: an approval is blocking a run, and hiding one because the
  // sidebar is pointed elsewhere is how a run sits parked for an afternoon.
  // `coldFailure` comes back beside the count because the two zeros are not the
  // same zero, and only the hook holding the query can tell them apart.
  const {
    count: approvalCount,
    coldFailure: approvalsColdFailure,
    answered: approvalsAnswered,
    pendingTicketIds,
  } = usePendingApprovalCount("", inboxOpen);

  /**
   * Inspect opens the ticket's Approvals tab, which lists this card with the
   * rest of the tree's. It used to send any card without human criteria to
   * the Diff tab, so a merge-conflict or permission card landed on "No diff
   * captured yet" with the card itself nowhere on screen.
   */
  const inspectApproval = (approval: Approval) => {
    if (!approval.ticket_id) return;
    navigateToTicket(approval.ticket_id, { tab: "approvals" });
    setInboxOpen(false);
  };

  // Playtest / Open in Review: the page it opens is the one on screen, so the
  // drawer closes as it does for Inspect.
  const openReview = (approval: Approval) => {
    navigateToReview(approval);
    setInboxOpen(false);
  };

  // Escape and the overlay agree: both close the inbox. Above the early
  // return, because a hook that runs only while the panel is open changes
  // the hook count between renders.
  useDialogDismiss(inboxOpen ? () => setInboxOpen(false) : null);
  // The drawer is modal over the page behind it, so Tab stays inside it and
  // focus goes back to whatever opened it. Above the early return for the same
  // reason as the line above.
  const panelRef = useDialogFocusTrap();


  if (!inboxOpen) return null;

  const notificationCount = notifications.length;
  const totalCount = approvalCount + notificationCount;
  // A cold approvals failure counts as zero, so without the third conjunct a
  // server that is down renders "Inbox clear":
  // a confident false statement that outlives the toast. Taking the other
  // branch mounts `ApprovalsList`, which reports the failure where the cards
  // would be. A failed refetch over data the drawer already has is not a cold
  // failure, so the cards and the counts stay exactly as they were.
  const empty = approvalCount === 0 && notificationCount === 0 && !approvalsColdFailure;
  // The run the Floor asked about has nothing waiting on it. Only once the
  // server has answered: before that, "no approval is waiting" is a guess.
  const runWithNoApproval =
    focusRun !== null && approvalsAnswered && !pendingTicketIds.includes(focusRun.ticketId)
      ? focusRun
      : null;

  return (
    <>
      {/* Presentational, so it stays out of the tab order — the panel beside it
          is what a keyboard operator lands on, and Escape is the way back out. */}
      <div className="inbox-overlay" role="presentation" onClick={() => setInboxOpen(false)} />
      <aside ref={panelRef} className="inbox-panel" aria-label="Approvals and notifications">
        <div style={{ padding: "18px 20px", borderBottom: "1px solid var(--bd)" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <span className="pane-title">Inbox</span>
            <span className="count-pill">{totalCount}</span>
            <div style={{ flex: 1 }} />
            <IconCloseButton onClick={() => setInboxOpen(false)} />
          </div>
        </div>
        <div className="inbox-panel-body">
          {runWithNoApproval ? (
            <div className="inbox-scoped-miss">
              <p className="inbox-scoped-miss__text">
                {`No approval waiting for ${floorField(runWithNoApproval.agentId)} on ` +
                  `${floorField(runWithNoApproval.stageKey)} — ` +
                  `“${floorField(runWithNoApproval.ticketTitle)}” is ` +
                  `${runWithNoApproval.status}.`}
              </p>
              <Button
                variant="secondary"
                compact
                onClick={() => {
                  navigateToTicket(runWithNoApproval.ticketId);
                  setInboxOpen(false);
                }}
              >
                Open the ticket
              </Button>
            </div>
          ) : null}
          {empty && !approvalsAnswered ? (
            <PaneSkeleton variant="list" label="Loading the inbox…" />
          ) : !empty || runWithNoApproval ? (
            <>
              <InboxSection
                heading="h2"
                title="Approvals"
                label="Pending approvals"
                count={approvalCount}
                collapsed={isCollapsed("approvals")}
                onToggle={() => toggleSection("approvals")}
                // Folded, the list's own error line is out of sight and the
                // count reads zero.
                notice={approvalsColdFailure ? "Could not load" : undefined}
              >
                <ApprovalsList
                  workspaceSlug=""
                  isActive={inboxOpen}
                  onInspect={inspectApproval}
                  onOpenReview={openReview}
                  focusTicketId={focusRun?.ticketId ?? null}
                  groupFolding={{
                    isCollapsed: isWorkspaceCollapsed,
                    onToggle: (slug) => toggleSection(`approvals/${slug}`),
                  }}
                />
              </InboxSection>

              <InboxSection
                heading="h2"
                title="Notifications"
                label="Run notifications"
                count={notificationCount}
                collapsed={isCollapsed("notifications")}
                onToggle={() => toggleSection("notifications")}
                actions={
                  notificationCount > 0 ? (
                    <button
                      type="button"
                      className="btn-secondary inbox-clear-btn"
                      onClick={() => clearNotifications()}
                    >
                      Clear all
                    </button>
                  ) : null
                }
              >
                {notifications.map((n) => (
                  <article
                    key={n.id}
                    className="inbox-notification-card"
                    style={{ "--bud": toneAccent(n.tone) } as CSSProperties}
                  >
                    <div className="inbox-notification-top">
                      <div>
                        <div className="inbox-notification-title bud">{n.title}</div>
                        {n.message ? (
                          <div className="inbox-notification-message">{n.message}</div>
                        ) : null}
                        <div className="inbox-notification-meta">{formatWhen(n.createdAt)}</div>
                      </div>
                      <button
                        type="button"
                        className="btn-secondary inbox-clear-btn"
                        aria-label="Dismiss notification"
                        onClick={() => dismissNotification(n.id)}
                      >
                        Clear
                      </button>
                    </div>
                    {n.ticketId ? (
                      <button
                        type="button"
                        className="btn-secondary inbox-notification-link"
                        onClick={() => {
                          navigateToTicket(n.ticketId!, { tab: "diff" });
                          setInboxOpen(false);
                        }}
                      >
                        Open ticket
                      </button>
                    ) : null}
                  </article>
                ))}
                {notifications.length === 0 ? (
                  <NothingYet line title="No notifications yet" action={null} />
                ) : null}
              </InboxSection>
            </>
          ) : (
            <InboxClear onLeave={() => setInboxOpen(false)} />
          )}
        </div>
      </aside>
    </>
  );
}
