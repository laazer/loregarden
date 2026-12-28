import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { useParams } from "react-router-dom";

import { api } from "../api/client";
import { InitiativeViewSwitch } from "../components/initiatives/InitiativeViewSwitch";
import { KeepGoingStrip } from "../components/initiatives/keepGoing/KeepGoingStrip";
import { PageTopbar } from "../components/TopbarPageSlot";
import { TicketRouteResolver } from "../components/TicketRouteResolver";
import { useInitiativeBaxterSession } from "../hooks/useInitiativeBaxterSession";
import { useInitiativeDriveUrl } from "../hooks/useChatSessionUrl";
import { initiativeChatScope } from "../lib/chatScope";
import { ticketUuidForRef } from "../lib/useAppNavigation";
import { useInitiativeAgentStore } from "../state/initiativeAgentStore";
import { useTicketRefStore } from "../state/ticketRefStore";
import { BaxterChatView } from "./BaxterChatPage";

export function InitiativeDriveRoute() {
  const { initiativeId = "" } = useParams<{ initiativeId: string }>();
  const uuid = useTicketRefStore((s) => ticketUuidForRef(initiativeId, s.uuidByRef));
  return (
    <TicketRouteResolver param="initiativeId" basePath="/initiatives">
      {uuid ? <InitiativeDrivePage initiativeId={uuid} /> : null}
    </TicketRouteResolver>
  );
}

/**
 * "Is this initiative finished on main, and what is Baxter doing about it?"
 *
 * The chat page's layout, on the initiative's own Baxter thread: the thread
 * in the middle, the switches for unattended work above it, and the workbench
 * beside it, led by the Finish card. It lives on the initiative, not in `/chat`, and it is the
 * same thread the dock's Triage mode shows, so the two never disagree.
 */
export function InitiativeDrivePage({ initiativeId }: { initiativeId: string }) {
  const chat = useInitiativeBaxterSession(initiativeId);
  useInitiativeDriveUrl(initiativeId, chat.sessionId, chat.openSession);
  const { data: initiatives = [] } = useQuery({ queryKey: ["initiatives"], queryFn: api.initiatives });
  const title = initiatives.find((i) => i.id === initiativeId)?.title;
  // Arriving here is choosing Baxter's triage: the dock, if opened, shows this thread too.
  const setAgent = useInitiativeAgentStore((s) => s.setAgent);
  useEffect(() => setAgent("baxter"), [setAgent]);
  return (
    <>
      <PageTopbar title={<span title={title}>{title ?? "Initiative"}</span>}>
        <InitiativeViewSwitch initiativeId={initiativeId} current="drive" />
      </PageTopbar>
      <KeepGoingStrip initiativeId={initiativeId} chat={chat} />
      <BaxterChatView scope={initiativeChatScope(initiativeId)} initiatives={initiatives} chat={chat} />
    </>
  );
}
