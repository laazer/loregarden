/**
 * Gate Studio's index: every workflow with what can stop a ticket in it, built
 * on Workflow Studio's index rows so the two lists count tickets, fold unused
 * workflows and sort the same way.
 */
import type { StudioWorkflow, WorkflowUsageStats, WorkspaceSummary } from "../../../api/types";
import type { SortDirection } from "../../../lib/indexSort";
import { isUnused, workflowIndexRows, type WorkflowIndexRow } from "../../../lib/workflowIndex";
import { runsHere } from "./gateControlModel";

export interface GateIndexRow extends WorkflowIndexRow {
  /**
   * Distinct commands the workflow itself runs: on every handoff of it, or on
   * leaving one or more chosen stages. Workspace-wide commands are not counted.
   */
  stageGates: number;
  gateStages: number;
  exitActions: number;
  runsHere: boolean;
}

export type GateSortKey = "name" | "stageGates" | "gateStages" | "exitActions" | "tickets" | "lastUsed";

export function gateIndexRows(
  workflows: readonly StudioWorkflow[],
  usage: readonly WorkflowUsageStats[],
  workspace: WorkspaceSummary,
): GateIndexRow[] {
  return workflowIndexRows(workflows, usage).map((row) => ({
    ...row,
    stageGates: new Set([...row.workflow.gate_commands, ...row.workflow.stages.flatMap((stage) => stage.gate_commands)])
      .size,
    gateStages: row.workflow.stages.filter((stage) => stage.stage_type === "gate").length,
    exitActions: row.workflow.stages.reduce(
      (sum, stage) => sum + (stage.exit_actions_enabled ? stage.exit_actions.length : 0),
      0,
    ),
    runsHere: runsHere(row.workflow, workspace),
  }));
}

/** Folded under one row: no ticket has run on it, and it is not this workspace's own. */
export function foldsAway(row: GateIndexRow): boolean {
  return isUnused(row) && !row.runsHere;
}

const COMPARE: Record<GateSortKey, (a: GateIndexRow, b: GateIndexRow) => number> = {
  name: (a, b) => a.workflow.name.localeCompare(b.workflow.name),
  stageGates: (a, b) => a.stageGates - b.stageGates,
  gateStages: (a, b) => a.gateStages - b.gateStages,
  exitActions: (a, b) => a.exitActions - b.exitActions,
  tickets: (a, b) => a.tickets - b.tickets,
  lastUsed: (a, b) => (a.lastUsedAt ?? "").localeCompare(b.lastUsedAt ?? ""),
};

/** The workspace's own workflow first, then by `key`; ties to more tickets, then name. */
export function sortGateRows(rows: readonly GateIndexRow[], key: GateSortKey, direction: SortDirection): GateIndexRow[] {
  const sign = direction === "ascending" ? 1 : -1;
  return [...rows].sort(
    (a, b) =>
      Number(b.runsHere) - Number(a.runsHere) ||
      sign * COMPARE[key](a, b) ||
      b.tickets - a.tickets ||
      a.workflow.name.localeCompare(b.workflow.name),
  );
}
