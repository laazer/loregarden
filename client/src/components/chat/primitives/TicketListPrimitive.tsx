import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";

import { api } from "../../../api/client";
import type { TicketTreeNode } from "../../../api/types";
import type { TicketListPart } from "./types";
import { PrimitiveCard } from "./PrimitiveCard";
import { CHAT_TICKET_LIST, ChildTicketsList } from "../../dashboard/ChildTicketsList";
import { peekTicket } from "../../../state/ticketPeekStore";
import { OpenTicketButton } from "./ResourceActionButton";
import { PlayButton, StopButton } from "./RunControlButton";
import { ticketQueryRetry, ticketRefetchInterval } from "./ticketLiveQuery";
import { toTicketTreeNode } from "./ticketTreeNodes";
import { ticketIsRunning, useTicketRunControls } from "../../../hooks/useTicketRunControls";

function filterTree(nodes: TicketTreeNode[], ids: Set<string>): TicketTreeNode[] {
  const out: TicketTreeNode[] = [];
  for (const node of nodes) {
    const kids = filterTree(node.children, ids);
    if (ids.has(node.id) || kids.length > 0) {
      out.push({ ...node, children: kids });
    }
  }
  return out;
}

export function TicketListPrimitive({ part }: { part: TicketListPart }) {
  const parentId = part.parent_ticket_id ?? undefined;
  const controls = useTicketRunControls(parentId);
  const parentQuery = useQuery({
    queryKey: ["ticket", parentId],
    queryFn: () => api.ticket(parentId!),
    enabled: Boolean(parentId),
    retry: ticketQueryRetry,
    refetchInterval: ticketRefetchInterval,
  });
  // `undefined`, `null` and `""` all mean "every workspace"; normalised once so
  // three spellings of one answer do not become three cache entries.
  const scope = part.workspace_slug ?? "";
  const treeQuery = useQuery({
    // `scope` is in the key: two panes on two workspaces must not share one
    // cached tree, or whichever landed first would be shown to both.
    queryKey: ["ticket-tree", parentId ?? "all", part.ticket_ids ?? [], scope],
    queryFn: async () => {
      if (parentId) {
        // No workspace filter here: a parent already names exactly which
        // children belong to this list, and narrowing them further could only
        // remove rows the caller explicitly asked for.
        const children = await api.tickets({ parent_ticket_id: parentId });
        return children.map(toTicketTreeNode);
      }
      return api.ticketTree(scope === "" ? {} : { workspace: scope });
    },
    enabled: !parentId || !parentQuery.isError,
    refetchInterval: parentQuery.isError ? false : 5000,
  });

  const idSet = useMemo(() => new Set(part.ticket_ids ?? []), [part.ticket_ids]);
  const nodes = useMemo(() => {
    const raw = treeQuery.data ?? [];
    if (!part.ticket_ids?.length || parentId) return raw;
    return filterTree(raw, idSet);
  }, [treeQuery.data, part.ticket_ids, parentId, idSet]);

  const running = ticketIsRunning(parentQuery.data?.workflow_stage_status);
  const missingParent = Boolean(parentId && parentQuery.isError);

  return (
    <PrimitiveCard
      kind="ticket_list"
      title={part.title ?? parentQuery.data?.title ?? "Ticket list"}
      refLine={parentId ? parentQuery.data?.external_id : null}
      subtitle={`${nodes.length} tickets`}
      footerHint={
        parentId && !missingParent
          ? running
            ? "Stop pauses the parent's running stage"
            : "Run continues the parent's work"
          : null
      }
      loading={treeQuery.isLoading || (Boolean(parentId) && parentQuery.isLoading)}
      error={
        missingParent
          ? parentQuery.error instanceof Error
            ? parentQuery.error.message
            : "Ticket not found"
          : treeQuery.error
            ? treeQuery.error instanceof Error
              ? treeQuery.error.message
              : "Failed to load"
            : null
      }
      resourceAction={
        parentId && !missingParent ? (
          <OpenTicketButton ticketId={parentId} label="Open parent ticket" />
        ) : null
      }
      actions={
        parentId && !missingParent ? (
          running ? (
            <StopButton disabled={controls.isStopping} onClick={() => void controls.stop()} />
          ) : (
            <PlayButton disabled={controls.isStarting} onClick={() => void controls.start()} />
          )
        ) : null
      }
    >
      {!missingParent ? <ChildTicketsList nodes={nodes} onSelect={peekTicket} {...CHAT_TICKET_LIST} /> : null}
    </PrimitiveCard>
  );
}
