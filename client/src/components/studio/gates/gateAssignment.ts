/**
 * Where each gate command runs, for one workspace and the workflow in view.
 *
 * Two places assign a command today, and the runner reads both
 * (`gate_runner.collect_gate_commands`): the workspace's own transition
 * commands, which run when a ticket leaves *any* stage, and a stage's
 * `gate_commands`, which run only when a ticket leaves *that* stage, after the
 * workspace's. Gate Studio shows them as one matrix — a row per command, a
 * column per stage — so "what runs where" is one screen, and changes it there.
 *
 * Pure and synchronous: the views render it and the tests pin it without React.
 */
import type { StudioAgent, StudioWorkflow, StudioWorkflowStage } from "../../../api/types";

export type GateRowScope = "workspace" | "stages";

export interface GateRow {
  command: string;
  scope: GateRowScope;
  /** Stage keys the command runs on leaving. Every stage for a workspace row. */
  stageKeys: string[];
  /**
   * Stages that also list a workspace-wide command themselves: it runs twice
   * there. Always empty for a stage row.
   */
  duplicatedOn: string[];
}

/**
 * One row per distinct command: the workspace's first, in their run order, then
 * the stages'. `unassigned` keeps a stage command visible after its last stage
 * is unticked, so the operator can tick another before saving drops it.
 */
export function gateRows(
  workspaceCommands: string[],
  stages: StudioWorkflowStage[],
  unassigned: string[] = [],
): GateRow[] {
  const allKeys = stages.map((stage) => stage.key);
  const workspaceSet = new Set(workspaceCommands);
  const rows: GateRow[] = [];
  const seen = new Set<string>();
  for (const command of workspaceCommands) {
    if (seen.has(command)) continue;
    seen.add(command);
    rows.push({
      command,
      scope: "workspace",
      stageKeys: allKeys,
      duplicatedOn: stages.filter((stage) => stage.gate_commands.includes(command)).map((stage) => stage.key),
    });
  }
  const byCommand = new Map<string, string[]>();
  for (const stage of stages) {
    for (const command of stage.gate_commands) {
      if (workspaceSet.has(command)) continue;
      const keys = byCommand.get(command) ?? [];
      if (!keys.includes(stage.key)) keys.push(stage.key);
      byCommand.set(command, keys);
    }
  }
  for (const [command, stageKeys] of byCommand) {
    rows.push({ command, scope: "stages", stageKeys, duplicatedOn: [] });
  }
  for (const command of unassigned) {
    if (workspaceSet.has(command) || byCommand.has(command)) continue;
    rows.push({ command, scope: "stages", stageKeys: [], duplicatedOn: [] });
  }
  return rows;
}

/** Turn `command` on or off for one stage; a stage's other commands keep their order. */
export function setStageGate(
  stages: StudioWorkflowStage[],
  command: string,
  stageKey: string,
  on: boolean,
): StudioWorkflowStage[] {
  return stages.map((stage) => {
    if (stage.key !== stageKey) return stage;
    const has = stage.gate_commands.includes(command);
    if (on === has) return stage;
    return {
      ...stage,
      gate_commands: on
        ? [...stage.gate_commands, command]
        : stage.gate_commands.filter((existing) => existing !== command),
    };
  });
}

/** Rename a stage-scoped command everywhere it is assigned, keeping its position in each stage. */
export function renameStageGate(
  stages: StudioWorkflowStage[],
  from: string,
  to: string,
): StudioWorkflowStage[] {
  return stages.map((stage) => {
    if (!stage.gate_commands.includes(from)) return stage;
    const renamed = stage.gate_commands.map((command) => (command === from ? to : command));
    return { ...stage, gate_commands: renamed.filter((command, index) => renamed.indexOf(command) === index) };
  });
}

/** Remove a stage-scoped command from every stage. */
export function removeStageGate(stages: StudioWorkflowStage[], command: string): StudioWorkflowStage[] {
  return stages.map((stage) =>
    stage.gate_commands.includes(command)
      ? { ...stage, gate_commands: stage.gate_commands.filter((existing) => existing !== command) }
      : stage,
  );
}

/** The agents a stage runs: its own, its classify routes', its parallel set's — each once. */
export function stageAgentSlugs(stage: StudioWorkflowStage): string[] {
  const slugs = [
    stage.agent_id,
    ...stage.classify_routes.map((route) => route.agent_id),
    ...stage.parallel_agents.map((entry) => entry.agent_id),
  ].filter(Boolean);
  return slugs.filter((slug, index) => slugs.indexOf(slug) === index);
}

/** How many workflows run each agent, so an edit to a shared agent can say who else it reaches. */
export function agentWorkflowCounts(workflows: StudioWorkflow[]): Map<string, number> {
  const counts = new Map<string, number>();
  for (const wf of workflows) {
    const slugs = new Set(wf.stages.flatMap(stageAgentSlugs));
    slugs.forEach((slug) => counts.set(slug, (counts.get(slug) ?? 0) + 1));
  }
  return counts;
}

export interface StageGateSummary {
  stage: StudioWorkflowStage;
  /** Workspace-wide commands that also run when leaving this stage. */
  workspaceCount: number;
  agents: StudioAgent[];
  /** Agent slugs the stage names that the agent list does not have. */
  missingAgents: string[];
}

/** One pipeline card per stage, in the workflow's order. */
export function stageSummaries(
  stages: StudioWorkflowStage[],
  workspaceCommands: string[],
  agents: StudioAgent[],
): StageGateSummary[] {
  const bySlug = new Map(agents.map((agent) => [agent.slug, agent]));
  return [...stages]
    .sort((a, b) => a.order - b.order)
    .map((stage) => {
      const slugs = stageAgentSlugs(stage);
      return {
        stage,
        workspaceCount: new Set(workspaceCommands).size,
        agents: slugs.flatMap((slug) => bySlug.get(slug) ?? []),
        missingAgents: slugs.filter((slug) => !bySlug.has(slug)),
      };
    });
}

/** The stages an edit changed, by key: the save bar names them before publishing. */
export function changedStageKeys(before: StudioWorkflowStage[], after: StudioWorkflowStage[]): string[] {
  const prior = new Map(before.map((stage) => [stage.key, JSON.stringify(stage)]));
  return after.filter((stage) => prior.get(stage.key) !== JSON.stringify(stage)).map((stage) => stage.key);
}

