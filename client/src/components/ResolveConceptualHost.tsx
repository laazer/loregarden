import { useQuery } from "@tanstack/react-query";

import { api } from "../api/client";
import { useResolveConceptualStore } from "../state/resolveConceptualStore";
import { ResolveConceptualModal } from "./ResolveConceptualModal";

/**
 * The dialog `resolveConceptual` opens, mounted once in `AppLayout`.
 *
 * The form needs the piece's own estimate range to say what a legal baseline
 * is, and the two surfaces that offer the action — a board tile and the ticket
 * page's attention strip — hold a summary rather than the detail. So the
 * ticket is loaded here, on the same `["ticket", id]` key the rest of the app
 * uses, which is also the key the modal invalidates on success.
 */
export function ResolveConceptualHost() {
  const ticketId = useResolveConceptualStore((s) => s.ticketId);
  const close = useResolveConceptualStore((s) => s.close);

  const ticket = useQuery({
    queryKey: ["ticket", ticketId],
    queryFn: () => api.ticket(ticketId ?? ""),
    enabled: ticketId !== null,
    meta: { errorTitle: "Load the piece to resolve" },
  });

  // No inner skeleton (AC10): the form is local to one loaded ticket, so the
  // dialog opens once there is something to fill in rather than drawing an
  // empty one. A load failure toasts through the shared query handler and the
  // dialog stays shut, so nothing offers a submit that cannot be checked.
  return (
    <ResolveConceptualModal
      ticket={ticket.data ?? null}
      isOpen={ticketId !== null && ticket.data !== undefined}
      onClose={close}
    />
  );
}
