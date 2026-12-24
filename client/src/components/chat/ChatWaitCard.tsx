import { useQuery } from "@tanstack/react-query";

import { api } from "../../api/client";
import { planQueryKey } from "../../hooks/useInitiativePlanner";
import type { ChatWait } from "../../lib/chatWait";
import { chatScopeInitiativeId } from "../../lib/chatScope";
import { ChatWaitLogButton } from "./ChatWaitLogDialog";
import { ChatWaitStatus } from "./ChatWaitStatus";

/**
 * The wait card on a Baxter thread. On an initiative's thread it also says
 * what a timeout leads to while nothing would wake Baxter: the countdown alone
 * read as "then it carries on", and the thread went quiet instead.
 */
export function ChatWaitCard({ wait, scope }: { wait: ChatWait; scope: string }) {
  const initiativeId = chatScopeInitiativeId(scope) ?? "";
  const plan = useQuery({
    queryKey: planQueryKey(initiativeId),
    queryFn: () => api.initiativePlan(initiativeId),
    enabled: Boolean(initiativeId),
    staleTime: 30_000,
    // Only the note depends on it; the switch's own card reports a failed read.
    meta: { suppressErrorToast: true },
  });
  const note =
    plan.data?.drive.enabled === false
      ? "Baxter won't continue by itself after that; send a message to pick it up."
      : undefined;
  return <ChatWaitStatus wait={wait} note={note} logAction={<ChatWaitLogButton wait={wait} />} />;
}
