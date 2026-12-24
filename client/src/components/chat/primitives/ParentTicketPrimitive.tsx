import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";

import { api } from "../../../api/client";
import type { ParentTicketPart } from "./types";
import { PrimitiveCard } from "./PrimitiveCard";
import { CHAT_TICKET_LIST, ChildTicketsList } from "../../dashboard/ChildTicketsList";
import { peekTicket } from "../../../state/ticketPeekStore";
import { OpenTicketButton } from "./ResourceActionButton";
import { PlayButton, StopButton } from "./RunControlButton";
import {
  TicketCardBody,
  TicketPriorityBadge,
  childProgressSegments,
  stageProgressSegments,
} from "./TicketCardMeta";
import { toTicketTreeNode } from "./ticketTreeNodes";
import { ticketIsRunning, useTicketRunControls } from "../../../hooks/useTicketRunControls";
import { ticketQueryRetry, ticketRefetchInterval } from "./ticketLiveQuery";
import { ticketStateChip } from "../../../lib/ticketStates";


export function ParentTicketPrimitive({ part }: { part: ParentTicketPart }) {
  const { data, isLoading, error } = useQuery({
    queryKey: ["ticket", part.ticket_id],
    queryFn: () => api.ticket(part.ticket_id),
    retry: ticketQueryRetry,
    refetchInterval: ticketRefetchInterval,
  });
  const childrenQuery = useQuery({
    queryKey: ["tickets", "children", part.ticket_id],
    queryFn: () => api.tickets({ parent_ticket_id: part.ticket_id }),
    enabled: Boolean(part.ticket_id) && !error,
    refetchInterval: error ? false : 5000,
    retry: ticketQueryRetry,
  });
  const controls = useTicketRunControls(part.ticket_id);
  const children = useMemo(() => childrenQuery.data ?? [], [childrenQuery.data]);
  const nodes = useMemo(() => children.map(toTicketTreeNode), [children]);
  const running = ticketIsRunning(data?.workflow_stage_status);
  const title = data?.title ?? part.title ?? "Parent ticket";

  // Parents report children done/total; fall back to stage progress when none yet.
  const progress = children.length
    ? childProgressSegments(children)
    : stageProgressSegments(data?.stages);

  return (
    <PrimitiveCard
      className="lg-primitive-ticket-card--parent"
      title={title}
      kind="parent_ticket"
      lead={data ? <TicketPriorityBadge priority={data.priority} /> : null}
      refLine={
        data
          ? children.length
            ? `${data.external_id} · ${progress.done} of ${progress.total} children done`
            : `${data.external_id} · ${data.workspace_slug}`
          : part.ticket_id
      }
      status={data ? ticketStateChip(data.state) : null}
      copyRef={data?.external_id ?? part.ticket_id}
      footerHint={data ? (running ? "Stop pauses the running stage" : "Continue runs its next ready work") : null}
      loading={isLoading}
      error={error ? (error instanceof Error ? error.message : "Failed to load") : null}
      resourceAction={<OpenTicketButton ticketId={part.ticket_id} compact />}
      actions={
        running ? (
          <StopButton disabled={controls.isStopping} onClick={() => void controls.stop()} />
        ) : (
          <PlayButton
            label="Continue run"
            disabled={controls.isStarting || !data}
            onClick={() => void controls.start()}
          />
        )
      }
    >
      {data ? (
        <TicketCardBody
          headless
          title={title}
          priority={data.priority}
          state={data.state}
          workspaceSlug={data.workspace_slug}
          stageName={data.workflow_stage_name || undefined}
          stageStatus={data.workflow_stage_status}
          segments={progress.segments}
          progressLabel={progress.total ? `${progress.done}/${progress.total}` : null}
        />
      ) : null}
      {nodes.length ? <ChildTicketsList nodes={nodes} onSelect={peekTicket} {...CHAT_TICKET_LIST} /> : null}
    </PrimitiveCard>
  );
}
