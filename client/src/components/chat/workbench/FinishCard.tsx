import { useQuery } from "@tanstack/react-query";
import { useLocation } from "react-router-dom";

import type { DoneLedger, LedgerItem, NodeStatus } from "../../../api/initiativeApi";
import { api } from "../../../api/client";
import { planQueryKey } from "../../../hooks/useInitiativePlanner";
import { isInitiativeDrivePath } from "../../../lib/appNavigation";
import { DRIVE_TO_DONE_PROMPT } from "../../../lib/dockChatPrompts";
import { navigateToTicket } from "../../../lib/useAppNavigation";
import { describeError } from "../../../state/toastStore";
import { KeepGoing } from "../../initiatives/keepGoing/KeepGoing";
import { Button } from "../../ui/Button";
import { WorkbenchCard } from "./WorkbenchCard";

/** Tickets named per group before "and N more": a group is a pointer, not a list to read. */
const NAMED = 4;

/**
 * The groups, in the order a finisher works them (`OPEN_ORDER` on the server,
 * after the two delivery gaps). Ready, running and waiting are counted, not
 * named: there are a hundred of them on a large initiative, and none of them
 * is a thing the operator does.
 */
const GROUPS: readonly {
  label: string;
  items: (ledger: DoneLedger) => LedgerItem[];
  named: boolean;
}[] = [
  { label: "Landed, not on main", items: (l) => l.landed_not_on_base, named: true },
  { label: "Done, no landing recorded", items: (l) => l.done_not_landed, named: true },
  ...(["blocked", "needs_person"] as NodeStatus[]).map((status) => ({
    label: status === "blocked" ? "Blocked" : "Needs you",
    items: (l: DoneLedger) => l.open_by_status[status] ?? [],
    named: true,
  })),
  ...(["ready", "running", "waiting"] as NodeStatus[]).map((status) => ({
    label: status[0].toUpperCase() + status.slice(1),
    items: (l: DoneLedger) => l.open_by_status[status] ?? [],
    named: false,
  })),
];

function settled(ledger: DoneLedger): number {
  return ledger.on_base.length + ledger.dropped.length;
}

function LedgerGroups({ ledger }: { ledger: DoneLedger }) {
  return (
    <>
      {GROUPS.map(({ label, items, named }) => {
        const list = items(ledger);
        if (!list.length) return null;
        return (
          <div key={label} className="chat-wb-group">
            <h4>
              {label} <span className="chat-wb-count">{list.length}</span>
            </h4>
            {named ? (
              <ul className="chat-wb-rows">
                {list.slice(0, NAMED).map((item) => (
                  <li key={item.id} className="chat-wb-row">
                    <Button
                      variant="plain"
                      className="chat-wb-row-link"
                      title={item.title}
                      onClick={() => navigateToTicket(item.id)}
                    >
                      {item.external_id}
                    </Button>
                  </li>
                ))}
                {list.length > NAMED ? (
                  <li className="chat-wb-note">and {list.length - NAMED} more</li>
                ) : null}
              </ul>
            ) : null}
          </div>
        );
      })}
    </>
  );
}

function InitiativeLedger({
  initiativeId,
  title,
  showSwitches,
}: {
  initiativeId: string;
  title: string;
  showSwitches: boolean;
}) {
  const plan = useQuery({
    queryKey: planQueryKey(initiativeId),
    queryFn: () => api.initiativePlan(initiativeId),
  });
  if (plan.isPending) {
    return <p className="chat-side-card-empty">Counting what is on main for {title}…</p>;
  }
  if (plan.isError) {
    return (
      <p className="chat-wb-warn" role="alert">
        {describeError(plan.error, `the ledger for ${title} did not load`)}{" "}
        <Button variant="plain" className="chat-side-card-link" onClick={() => void plan.refetch()}>
          Retry
        </Button>
      </p>
    );
  }
  const ledger = plan.data.done_ledger;
  if (ledger.total === 0) {
    return (
      <p className="chat-side-card-empty">
        {title} has no work items yet. Attach a milestone with work under it, and progress shows
        here.
      </p>
    );
  }
  const progress = ledger.finished ? "finished" : `${settled(ledger)} of ${ledger.total} on main`;
  return (
    <div className="chat-wb-finish">
      <p className="chat-wb-ticket">
        <span className="chat-wb-row-main">{title}</span>
        <span className="chat-wb-tag" title={progress}>
          {progress}
        </span>
      </p>
      <progress
        className="chat-wb-progress"
        value={settled(ledger)}
        max={ledger.total}
        aria-label={`${settled(ledger)} of ${ledger.total} work items settled on main`}
      />
      {showSwitches ? <KeepGoing initiativeId={initiativeId} plan={plan.data} layout="stack" /> : null}
      <LedgerGroups ledger={ledger} />
    </div>
  );
}

/**
 * "How close is this initiative to finished, and what is in the way?" Shown
 * while the chat is focused on one or more initiatives. Finished means on main:
 * a ticket marked done whose work never landed is counted as a gap here, not
 * as progress. Asking Baxter to finish it, and the switches for unattended work,
 * are here too, except on the initiative's Baxter tab, which has its own.
 */
export function FinishCard({
  initiatives,
  busy,
  onDrive,
}: {
  initiatives: readonly { id: string; title: string }[];
  /** A turn is in flight, or no workspace answers yet. */
  busy: boolean;
  onDrive: (prompt: string) => void;
}) {
  // That page has the switches and the ask above the thread, always in view;
  // a second set in this panel would only repeat them.
  const onPage = isInitiativeDrivePath(useLocation().pathname);
  if (!initiatives.length) return null;
  return (
    <WorkbenchCard
      title="Finish"
      meta={initiatives.length > 1 ? `${initiatives.length} initiatives` : undefined}
    >
      {initiatives.map((initiative) => (
        <InitiativeLedger
          key={initiative.id}
          initiativeId={initiative.id}
          title={initiative.title}
          showSwitches={!onPage}
        />
      ))}
      {onPage ? null : (
        <Button
          variant="primary"
          disabled={busy}
          title={busy ? "Baxter is working; this is available when the turn ends" : undefined}
          onClick={() => onDrive(DRIVE_TO_DONE_PROMPT)}
        >
          {busy ? "Baxter is working…" : "Ask Baxter to finish this"}
        </Button>
      )}
    </WorkbenchCard>
  );
}
