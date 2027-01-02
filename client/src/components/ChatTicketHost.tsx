import type { TicketTreeNode } from "../api/client";
import { navigateToTicket } from "../lib/useAppNavigation";
import { useChatTicketStore } from "../state/chatTicketStore";
import { pushToast } from "../state/toastStore";
import { CreateWorkItemFlow } from "./dashboard/CreateWorkItemFlow";

/** Stable identity: the form re-seeds an untouched draft when its tree changes. */
const NO_TREE: TicketTreeNode[] = [];

/**
 * The create form `startChatTicket` opens, mounted once in `AppLayout` so every
 * chat surface gets the same one: the chat's title and text filled in, the
 * parent and criteria left for the operator.
 */
export function ChatTicketHost() {
  const draft = useChatTicketStore((s) => s.draft);
  const close = useChatTicketStore((s) => s.close);
  if (!draft) return null;

  return (
    <CreateWorkItemFlow
      request={{
        workspaceSlug: draft.workspaceSlug,
        parent: null,
        prefill: { title: draft.title, description: draft.description ?? "" },
      }}
      workspaceIsAll={false}
      workspaces={[]}
      selectedTicketId={draft.ticketId ?? null}
      ticketTree={NO_TREE}
      onCreated={(ticket) => {
        navigateToTicket(ticket.id);
        pushToast({
          title: "Ticket created",
          message: ticket.external_id || ticket.title,
          tone: "success",
        });
      }}
      onClose={close}
    />
  );
}
