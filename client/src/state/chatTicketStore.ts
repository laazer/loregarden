import { create } from "zustand";

/** What a chat surface knows about a ticket it is about to file. */
export interface ChatTicketDraft {
  /** The concrete workspace the chat is in; a surface without one offers no ticket. */
  workspaceSlug: string;
  title: string;
  /** The reply the ticket came from, when it came from one. */
  description?: string;
  /** The ticket the chat is about, whose place in the tree the new one defaults to. */
  ticketId?: string | null;
}

/**
 * The ticket a conversation is about to file.
 *
 * A chat supplies a title and at most a description. The server also needs a
 * parent and a criterion, which only the operator can give, so `/create` and
 * "Start as ticket" hand their draft here instead of posting it, and
 * `ChatTicketHost`, mounted once in `AppLayout`, opens the create form on it.
 */
interface ChatTicketState {
  draft: ChatTicketDraft | null;
  open: (draft: ChatTicketDraft) => void;
  close: () => void;
}

export const useChatTicketStore = create<ChatTicketState>((set) => ({
  draft: null,
  open: (draft) => set({ draft }),
  close: () => set({ draft: null }),
}));

export function startChatTicket(draft: ChatTicketDraft): void {
  useChatTicketStore.getState().open(draft);
}
