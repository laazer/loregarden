import { useQuery } from "@tanstack/react-query";

import { api } from "../../../api/client";
import type { BaxterChatSessionBinding } from "../../../hooks/useBaxterChatSession";
import { planQueryKey } from "../../../hooks/useInitiativePlanner";
import { usePolledReadFailure } from "../../../hooks/usePolledReadFailure";
import { describeError } from "../../../state/toastStore";
import { Button } from "../../ui/Button";
import { StaleReadNotice } from "../../ui/StaleReadNotice";
import { AskBaxterToFinish } from "./AskBaxterToFinish";
import { KeepGoing } from "./KeepGoing";

/**
 * The switches above the initiative's Baxter thread, always in view: in the
 * workbench they sat in a panel that is closed on most window widths.
 */
export function KeepGoingStrip({ initiativeId, chat }: { initiativeId: string; chat: BaxterChatSessionBinding }) {
  const plan = useQuery({
    queryKey: planQueryKey(initiativeId),
    queryFn: () => api.initiativePlan(initiativeId),
    // Either switch can turn itself off, and the running count moves.
    refetchInterval: 30_000,
    // The strip renders its own failure, with a retry.
    meta: { suppressErrorToast: true },
  });
  const failure = usePolledReadFailure(plan, initiativeId, plan.data !== undefined);
  if (failure.blocking) {
    return (
      <div className="keep-going keep-going--strip">
        <p className="keep-going-alert" role="alert">
          Could not load what runs by itself: {describeError(failure.blocking.error, "the request failed")}{" "}
          <Button variant="secondary" compact onClick={() => void plan.refetch()}>
            Retry
          </Button>
        </p>
      </div>
    );
  }
  if (!plan.data) {
    return (
      <div className="keep-going keep-going--strip keep-going--loading" aria-busy="true">
        <p className="keep-going-note">Checking what runs by itself…</p>
      </div>
    );
  }
  return (
    <>
      {failure.stale ? (
        <StaleReadNotice
          lead="These switches may be out of date — the last refresh failed."
          error={failure.stale.error}
          fallback="The server did not answer."
          testId="keep-going-refresh-failed"
        />
      ) : null}
      <KeepGoing
        initiativeId={initiativeId}
        plan={plan.data}
        layout="strip"
        action={<AskBaxterToFinish chat={chat} />}
      />
    </>
  );
}
