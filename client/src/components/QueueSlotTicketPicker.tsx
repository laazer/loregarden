/**
 * The picker that fills an empty slot.
 *
 * This replaces the old "Dispatch run" button, which sat above the board and
 * launched a ticket into whichever slot the server happened to pick. The board
 * already draws slots as lanes, so the lane is the affordance: pick a ticket
 * into *this* slot, then start it. Picking stages; it does not launch.
 *
 * Tickets come from every workspace, unfiltered. The slots are one shared pool,
 * so scoping the picker to a workspace would let you fill the machine from one
 * project while pretending the others were not competing for it.
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";

import { api } from "../api/client";
import type { TicketState } from "../api/types";
import { useQueueStatus } from "../state/QueueStatusContext";
import { useDialogDismiss } from "../hooks/useDialogDismiss";
import { usePolledReadFailure } from "../hooks/usePolledReadFailure";
import { LoadFailed, NoMatches, NothingYet } from "./garden/GardenState";
import { Input } from "./ui/Input";

/**
 * States worth offering. Blocked work is blocked for a reason, and done /
 * wont_do have nothing left to run.
 */
const DISPATCHABLE_STATES: TicketState[] = ["backlog", "in_progress"];

interface QueueSlotTicketPickerProps {
  slotNumber: number;
  /** Ticket ids already staged in other slots — offering them twice is a trap. */
  excludedTicketIds: string[];
  onPick: (ticket: {
    ticketId: string;
    code: string;
    title: string;
    workspaceName: string;
    workspaceSlug: string;
  }) => void;
  /**
   * Open state, when a caller owns it — the lane's menu does, so "Add ticket"
   * there opens this list instead of a second one. Omit both to keep the
   * picker's own button in charge.
   */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}

export function QueueSlotTicketPicker({
  slotNumber,
  excludedTicketIds,
  onPick,
  open: openProp,
  onOpenChange,
}: QueueSlotTicketPickerProps) {
  const { workspaces } = useQueueStatus();
  const [selfOpen, setSelfOpen] = useState(false);
  // Controlled when a caller passes `open`, so the lane's menu can offer "Add
  // ticket" and open *this* list rather than growing a second copy of it. The
  // button stays: the menu is a second door, not a replacement.
  const isControlled = openProp !== undefined;
  const open = isControlled ? openProp : selfOpen;
  const setOpen = (next: boolean) => {
    if (!isControlled) setSelfOpen(next);
    onOpenChange?.(next);
  };
  const [search, setSearch] = useState("");
  const containerRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  const tickets = useQuery({
    // The failure is drawn where the rows would be, so a toast would say it twice.
    meta: { suppressErrorToast: true },
    // No workspace filter: one pool, one pick list.
    queryKey: ["queue-slot-tickets"],
    queryFn: () => api.tickets({ state: DISPATCHABLE_STATES }),
    enabled: open,
  });

  const failure = usePolledReadFailure(tickets, "tickets", tickets.data !== undefined).blocking;

  // Escape goes through the shared dismiss stack, so a dialog opened over this
  // one takes the press instead. Outside-click stays here: it is decided by
  // this element's own bounds, which nothing shared can know.
  useDialogDismiss(open ? () => setOpen(false) : null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [open]);

  useEffect(() => {
    if (open) searchRef.current?.focus();
    else setSearch("");
  }, [open]);

  const workspaceNameBySlug = useMemo(
    () => new Map(workspaces.map((ws) => [ws.slug, ws.name])),
    [workspaces],
  );

  const visible = useMemo(() => {
    const query = search.trim().toLowerCase();
    return (tickets.data ?? [])
      .filter((ticket) => !excludedTicketIds.includes(ticket.id))
      .map((ticket) => ({
        ticket,
        workspaceName: workspaceNameBySlug.get(ticket.workspace_slug ?? "") ?? "",
        workspaceSlug: ticket.workspace_slug ?? "",
      }))
      .filter(
        ({ ticket, workspaceName }) =>
          !query ||
          ticket.title.toLowerCase().includes(query) ||
          (ticket.external_id ?? "").toLowerCase().includes(query) ||
          // Searchable by workspace, since the list spans all of them.
          workspaceName.toLowerCase().includes(query),
      );
  }, [tickets.data, excludedTicketIds, search, workspaceNameBySlug]);

  return (
    <div className="queue-slot-picker" ref={containerRef}>
      <button
        type="button"
        className="queue-slot-picker-btn"
        aria-expanded={open}
        aria-label={`Add a ticket to slot ${slotNumber}`}
        onClick={() => setOpen(!open)}
      >
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" aria-hidden>
          <path d="M12 5v14M5 12h14" />
        </svg>
        Add ticket
      </button>

      {open ? (
        <div className="queue-dispatch-menu" role="dialog" aria-label={`Add a ticket to slot ${slotNumber}`}>
          <Input
            ref={searchRef}
            type="search"
            aria-label="Search tickets"
            className="queue-dispatch-search"
            placeholder="Search tickets…"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />

          {failure ? (
            <LoadFailed line what="Tickets" error={failure.error} onRetry={tickets.refetch} />
          ) : tickets.isLoading ? (
            <div className="queue-dispatch-empty">Loading tickets…</div>
          ) : visible.length ? (
            <div className="queue-dispatch-list">
              {visible.map(({ ticket, workspaceName, workspaceSlug }) => (
                <button
                  key={ticket.id}
                  type="button"
                  className="queue-dispatch-item"
                  onClick={() => {
                    onPick({
                      ticketId: ticket.id,
                      code: ticket.external_id ?? "",
                      title: ticket.title,
                      workspaceName,
                      workspaceSlug,
                    });
                    setOpen(false);
                  }}
                >
                  <span className="queue-dispatch-item-code">{ticket.external_id}</span>
                  <span className="queue-dispatch-item-title">{ticket.title}</span>
                  <span className="queue-dispatch-item-state">
                    {workspaceName || ticket.state}
                  </span>
                </button>
              ))}
            </div>
          ) : search.trim() ? (
            <NoMatches
              line
              title={`No ticket matches “${search.trim()}”`}
              onClear={() => {
                setSearch("");
                searchRef.current?.focus();
              }}
            />
          ) : (
            <NothingYet line title="No tickets ready to run" action={null} />
          )}
        </div>
      ) : null}
    </div>
  );
}
