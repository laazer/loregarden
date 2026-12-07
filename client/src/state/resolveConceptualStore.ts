import { create } from "zustand";

/**
 * The piece whose conceptual flag is being resolved.
 *
 * `resolve_conceptual` is one of two clear actions a start hold offers, and it
 * is offered from two surfaces — the initiative board's tile and the ticket
 * page's attention strip. Both hand the ticket here rather than each mounting
 * a dialog of its own; `ResolveConceptualHost`, mounted once in `AppLayout`,
 * loads the piece (the modal needs its estimate range) and shows the form.
 *
 * The sibling of `ticketPeekStore`, which `add_criteria` uses the same way.
 */
interface ResolveConceptualState {
  /** The UUID or the shareable id; the ticket endpoint answers to both. */
  ticketId: string | null;
  open: (ticketId: string) => void;
  close: () => void;
}

export const useResolveConceptualStore = create<ResolveConceptualState>((set) => ({
  ticketId: null,
  open: (ticketId) => set({ ticketId }),
  close: () => set({ ticketId: null }),
}));

export function resolveConceptual(ticketId: string): void {
  useResolveConceptualStore.getState().open(ticketId);
}
