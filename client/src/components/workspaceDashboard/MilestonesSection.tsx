import type { UseQueryResult } from "@tanstack/react-query";
import { useState } from "react";

import type { TicketTreeNode } from "../../api/types";
import { collectMilestones, FINISHED, milestoneProgress } from "../../lib/workspaceDashboard";
import { Button } from "../ui/Button";
import { AllClear, NothingYet } from "../garden/GardenState";
import { DashboardSection } from "./DashboardSection";
import { OpenConsole } from "./OpenConsole";
import { FoldToggle } from "./FoldToggle";
import { TicketLink } from "../TicketLink";

/** Milestones listed before the rest fold away; stuck ones sort into them. */
const SHOWN = 6;

interface MilestonesSectionProps {
  workspaceSlug: string;
  /** The workspace's whole ticket tree; milestones are found in it at any depth. */
  query: UseQueryResult<TicketTreeNode[]>;
}

/**
 * "How far along is each milestone, and which ones are stuck?"
 *
 * Open milestones only by default: finished ones answer nothing a person
 * catching up needs, and are one click away. Stuck ones sort first.
 */
export function MilestonesSection({ workspaceSlug, query }: MilestonesSectionProps) {
  const [showFinished, setShowFinished] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const milestones = collectMilestones(query.data ?? []);
  const open = milestones.filter((node) => !FINISHED.has(node.state));
  const finishedCount = milestones.length - open.length;
  const shown = (showFinished ? milestones : open)
    .map((node) => ({ node, progress: milestoneProgress(node) }))
    .sort((a, b) => b.progress.blocked - a.progress.blocked || a.node.external_id.localeCompare(b.node.external_id));

  return (
    <DashboardSection
      id="wsd-milestones"
      title="Milestones"
      count={query.data ? `${open.length} open` : undefined}
      queries={[query]}
      what="Milestones"
      empty={milestones.length === 0}
      emptyState={<NothingYet line title="No milestones yet" action={<OpenConsole workspaceSlug={workspaceSlug} />} />}
      actions={
        finishedCount > 0 ? (
          <Button
            variant="plain"
            className="wsd-chip"
            aria-pressed={showFinished}
            onClick={() => setShowFinished((v) => !v)}
          >
            Show {finishedCount} finished
          </Button>
        ) : null
      }
    >
      {shown.length === 0 ? (
        <AllClear line title="Every milestone is finished" />
      ) : (
        <>
          <ul className="wsd-rows">
            {(expanded ? shown : shown.slice(0, SHOWN)).map(({ node, progress }) => {
              const percent = progress.total ? Math.round((progress.finished / progress.total) * 100) : 0;
              return (
                <li key={node.id} className="wsd-row wsd-row--stack">
                  <div className="wsd-row-line">
                    <TicketLink ticketId={node.id} className="wsd-row-link">
                      <span className="wsd-row-title">{node.title}</span>
                    </TicketLink>
                    <span className="wsd-row-aside wsd-mono">
                      {progress.total === 0 ? "empty" : `${progress.finished}/${progress.total}`}
                    </span>
                  </div>
                  <div
                    className="wsd-progress"
                    data-blocked={progress.blocked > 0 || undefined}
                    role="progressbar"
                    aria-label={`${node.external_id}: ${progress.finished} of ${progress.total} done`}
                    aria-valuemin={0}
                    aria-valuemax={progress.total}
                    aria-valuenow={progress.finished}
                  >
                    <span className="wsd-progress-fill" style={{ transform: `scaleX(${percent / 100})` }} />
                  </div>
                  {progress.inProgress || progress.blocked ? (
                    <span className="wsd-row-note">
                      {progress.inProgress ? <span>{progress.inProgress} in progress</span> : null}
                      {progress.blocked ? <span className="wsd-danger">{progress.blocked} blocked</span> : null}
                    </span>
                  ) : null}
                </li>
              );
            })}
          </ul>
          <FoldToggle total={shown.length} limit={SHOWN} expanded={expanded} onToggle={() => setExpanded((v) => !v)} />
        </>
      )}
    </DashboardSection>
  );
}
