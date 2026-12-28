import type { ReactNode } from "react";

import type { TicketTreeNode } from "../api/client";
import { blockedOnStateLabel, stuckTicketTone } from "../utils/blockKinds";
import { STATUS_TONE_COLORS } from "../lib/statusTone";
import { TreeExpandChevron } from "./icons/TicketTreeIcons";
import { PriorityTag } from "./PriorityTag";
import { Button } from "./ui/Button";
import { WaitingOnLinks } from "./waiting/WaitingOnLinks";
import "./TicketTreeCompactRow.css";

/**
 * One line per ticket: chevron, priority, title, state.
 *
 * The card presentation spends three lines on each ticket, which at the
 * Console's sidebar width left room for about four of over a thousand. The
 * stage and workspace stay one hover away in the row's tooltip, and one click
 * away in the Workflow pane.
 */
export function TicketTreeCompactRowBody({
  node,
  expanded,
  onToggle,
  trail,
}: {
  node: TicketTreeNode;
  expanded: boolean;
  onToggle: (id: string) => void;
  trail: ReactNode;
}) {
  const hasChildren = node.children.length > 0;
  const stateLabel = blockedOnStateLabel(node.state, node.blocked_on, node.agent_retry);
  return (
    <div className="tree-compact">
      {hasChildren ? (
        <Button
          variant="plain"
          className="tree-chevron-btn"
          aria-label={expanded ? `Collapse ${node.title}` : `Expand ${node.title}`}
          onClick={(e) => {
            e.stopPropagation();
            onToggle(node.id);
          }}
        >
          <TreeExpandChevron expanded={expanded} />
        </Button>
      ) : (
        <span className="tree-compact-spacer" aria-hidden />
      )}
      <PriorityTag priority={node.priority} />
      <span className="tree-compact-title">{node.title}</span>
      {node.waiting_on?.length ? (
        <WaitingOnLinks
          refs={node.waiting_on}
          here={node.workspace_slug}
          shown={1}
          className="tree-compact-wait"
        />
      ) : null}
      <span
        className="tree-state-dot"
        style={{ background: STATUS_TONE_COLORS[stuckTicketTone(node)] }}
        aria-hidden
      />
      <span className="tree-compact-sr">
        {`P${node.priority}, ${stateLabel}`}
        {node.workflow_stage_name ? `, ${node.workflow_stage_name} ${node.workflow_stage_status}` : ""}
      </span>
      {trail}
    </div>
  );
}
