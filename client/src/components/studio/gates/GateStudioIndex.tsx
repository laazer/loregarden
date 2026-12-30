import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import type { OrchestrationProfileView } from "../../../api/gateTypes";
import type { StudioWorkflow, WorkflowUsageStats, WorkspaceSummary } from "../../../api/types";
import { gateStudioPath, studioPath } from "../../../lib/appNavigation";
import { useIndexSort, type IndexColumn } from "../../../lib/indexSort";
import { formatRelativeAge } from "../../../lib/timestamps";
import { matchesWorkflowFilter } from "../../../lib/workflowIndex";
import { Button } from "../../ui/Button";
import { PaneSkeleton } from "../../ui/PaneSkeleton";
import {
  IndexLoadError,
  IndexStatsWarning,
  NoMatch,
  SortableHead,
  StudioIndexFrame,
  type IndexQuery,
} from "../StudioIndex";
import { StudioWorkspacePicker } from "../StudioWorkspacePicker";
import { foldsAway, gateIndexRows, sortGateRows, type GateIndexRow, type GateSortKey } from "./gateIndex";
import { NothingYet } from "../../garden/GardenState";
import { usePolledReadFailure } from "../../../hooks/usePolledReadFailure";

const COLUMNS: IndexColumn<GateSortKey>[] = [
  { key: "name", label: "Workflow", numeric: false, first: "ascending" },
  { key: "stageGates", label: "Stage gates", numeric: true, first: "descending" },
  { key: "gateStages", label: "Gate stages", numeric: true, first: "descending" },
  { key: "exitActions", label: "Exit actions", numeric: true, first: "descending" },
  { key: "tickets", label: "Tickets", numeric: true, first: "descending" },
  { key: "lastUsed", label: "Last used", numeric: true, first: "descending" },
];

/**
 * Gate Studio's first screen, laid out like the Agent and Workflow indexes:
 * the workspace's own commands, then every workflow in a sortable table, the
 * one this workspace runs pinned first and workflows no ticket has used folded
 * under one row (unfolded while filtering, so a search by name finds them).
 */
export function GateStudioIndex({
  workspace,
  workspaces,
  onWorkspace,
  profile,
  workflows,
  usage,
}: {
  workspace: WorkspaceSummary;
  workspaces: WorkspaceSummary[];
  onWorkspace: (slug: string) => void;
  profile: OrchestrationProfileView;
  workflows: IndexQuery<StudioWorkflow[]>;
  usage: IndexQuery<WorkflowUsageStats[]>;
}) {
  const [query, setQuery] = useState("");
  const failure = usePolledReadFailure(workflows, workspace?.slug ?? "", Boolean(workflows.data)).blocking;
  const [unusedOpen, setUnusedOpen] = useState(false);
  const { sort, onSort } = useIndexSort<GateSortKey>({ key: "tickets", dir: "descending" });

  const commands = profile.gates_commands.length;
  const frame = (children: ReactNode, summary: string) => (
    <StudioIndexFrame
      id="gate-index-title"
      title="Gates"
      summary={summary}
      noun="workflow"
      query={query}
      onQuery={setQuery}
      controls={
        <StudioWorkspacePicker workspaces={workspaces} value={workspace.slug} onChange={onWorkspace} />
      }
    >
      <section className="gate-index-workspace" aria-labelledby="gate-index-workspace-title">
        <div>
          <h3 id="gate-index-workspace-title" className="gate-index-workspace-title">
            <Link
              className="studio-index-name"
              to={gateStudioPath({ workspaceSlug: workspace.slug, workflowSlug: null, controlId: null, workspaceWide: true })}
            >
              Workspace-wide commands
            </Link>
          </h3>
          <p className="studio-index-slug">
            Run when a ticket leaves any stage, in every workflow {workspace.slug} runs
          </p>
        </div>
        {profile.gates_enabled ? (
          <span className="gate-index-count">{`${commands} command${commands === 1 ? "" : "s"}`}</span>
        ) : (
          <span className="gate-studio-tone gate-studio-tone--advisory">{`Off · ${commands} set`}</span>
        )}
      </section>
      {children}
    </StudioIndexFrame>
  );

  if (failure) {
    return frame(
      <IndexLoadError what={`Workflows for ${workspace.slug}`} error={failure.error} query={workflows} />,
      workspace.slug,
    );
  }
  if (!workflows.data) return frame(<PaneSkeleton variant="list" label="Loading workflows…" />, workspace.slug);
  const usageReady = Boolean(usage.data);
  const allRows = gateIndexRows(workflows.data, usage.data ?? [], workspace);
  const rows = sortGateRows(
    allRows.filter((row) => matchesWorkflowFilter(row, query)),
    sort.key,
    sort.dir,
  );
  const fold = usageReady && !query.trim();
  const shown = fold ? rows.filter((row) => !foldsAway(row)) : rows;
  const unused = fold ? rows.filter(foldsAway) : [];
  const withGates = allRows.filter((row) => row.stageGates + row.gateStages + row.exitActions > 0).length;

  return frame(
    <>
      <IndexStatsWarning query={usage}>Ticket counts did not load</IndexStatsWarning>
      {allRows.length === 0 ? (
        <NothingYet
          title="No workflows yet"
          action={
            <Link className="btn-primary" to={studioPath("workflows")}>
              Create one in Workflow Studio
            </Link>
          }
        />
      ) : rows.length === 0 ? (
        <NoMatch noun="workflow" query={query} onClear={() => setQuery("")} />
      ) : (
        <table className="studio-index-table">
          <SortableHead columns={COLUMNS} sort={sort} onSort={onSort} />
          <tbody>
            {shown.map((row) => (
              <GateRow key={row.workflow.slug} row={row} workspace={workspace} usageReady={usageReady} />
            ))}
            {unused.length ? (
              <tr className="studio-index-fold">
                <td colSpan={COLUMNS.length}>
                  <Button
                    variant="plain"
                    className="studio-index-fold-toggle"
                    aria-expanded={unusedOpen}
                    onClick={() => setUnusedOpen((open) => !open)}
                  >
                    {unusedOpen ? "▾" : "▸"} {unused.length} {unused.length === 1 ? "workflow" : "workflows"} no
                    ticket has used
                  </Button>
                </td>
              </tr>
            ) : null}
            {unusedOpen
              ? unused.map((row) => (
                  <GateRow key={row.workflow.slug} row={row} workspace={workspace} usageReady={usageReady} />
                ))
              : null}
          </tbody>
        </table>
      )}
    </>,
    `${workspace.slug} · ${allRows.length} workflows, ${withGates} with gates of their own`,
  );
}

function GateRow({
  row,
  workspace,
  usageReady,
}: {
  row: GateIndexRow;
  workspace: WorkspaceSummary;
  usageReady: boolean;
}) {
  const count = (value: number) => (value ? value.toLocaleString() : <span className="studio-index-muted">—</span>);
  return (
    <tr>
      <th scope="row">
        <Link
          className="studio-index-name"
          to={gateStudioPath({ workspaceSlug: workspace.slug, workflowSlug: row.workflow.slug, controlId: null })}
        >
          {row.workflow.name || row.workflow.slug}
        </Link>
        <span className="studio-index-slug">
          {row.runsHere ? <span className="gate-studio-badge gate-index-runs">runs here</span> : null}
          {row.workflow.slug} · {row.stages} stage{row.stages === 1 ? "" : "s"}
        </span>
      </th>
      <td className="num" data-label="Stage gates">
        {count(row.stageGates)}
      </td>
      <td className="num" data-label="Gate stages">
        {count(row.gateStages)}
      </td>
      <td className="num" data-label="Exit actions">
        {count(row.exitActions)}
      </td>
      <td className="num" data-label="Tickets">
        {usageReady ? row.tickets.toLocaleString() : "—"}
      </td>
      <td className="num" data-label="Last used">
        {row.lastUsedAt ? (
          formatRelativeAge(row.lastUsedAt)
        ) : (
          <span className="studio-index-muted">{usageReady ? "never" : "—"}</span>
        )}
      </td>
    </tr>
  );
}
