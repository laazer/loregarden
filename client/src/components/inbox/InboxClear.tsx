import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";

import { api } from "../../api/client";
import { useHeldFailure } from "../../hooks/useHeldFailure";
import { AllClear, LoadFailed } from "../garden/GardenState";
import { Button } from "../ui/Button";
import "./InboxClear.css";

/** Work items, narrowed to the same tickets the button counts. */
const BLOCKED_ON_YOU = "/work-items?view=blocked&blocked=person";
const IN_PROGRESS = "/work-items?view=in_flight";

/**
 * The inbox with no approval and no notification in it.
 *
 * It claims only that the inbox is clear. A ticket blocked on a person files no
 * approval, so "nothing needs you" was false here while 14 of them waited
 * (2026-12-30); they are the way on from this drawer instead.
 */
export function InboxClear({ onLeave }: { onLeave: () => void }) {
  const navigate = useNavigate();
  const blocked = useQuery({
    // Its failure is drawn in the button's place, with a retry.
    meta: { suppressErrorToast: true },
    queryKey: ["inbox-blocked-tickets"],
    queryFn: () => api.tickets({ state: "blocked" }),
    refetchInterval: 15_000,
  });
  const failure = useHeldFailure(blocked, "inbox-blocked-tickets");
  // Read off each row, as Work items does: the server's own `blocked_on` filter
  // left out two of the fourteen the page then listed.
  const count = blocked.data?.filter((ticket) => ticket.blocked_on === "person").length;
  const go = (to: string) => {
    navigate(to);
    onLeave();
  };

  let onward = null;
  if (count) {
    onward = (
      <Button variant="primary" onClick={() => go(BLOCKED_ON_YOU)}>
        {count === 1 ? "1 blocked ticket needs you" : `${count} blocked tickets need you`}
      </Button>
    );
  } else if (count === 0) {
    onward = (
      <Button variant="secondary" onClick={() => go(IN_PROGRESS)}>
        See work in progress
      </Button>
    );
  } else if (failure) {
    onward = <LoadFailed line what="Blocked tickets" error={failure.error} onRetry={blocked.refetch} />;
  }

  return (
    <div className="inbox-clear">
      <AllClear title="Inbox clear" onward={onward} />
    </div>
  );
}
