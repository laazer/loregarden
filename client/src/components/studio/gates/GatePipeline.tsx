import { Button } from "../../ui/Button";
import type { StageGateSummary } from "./gateAssignment";

const plural = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;

/**
 * The workflow's stages in order, each card saying what stands between a
 * ticket and the next stage: gate commands, exit actions, agent checks.
 * Selecting a card opens that stage's editor.
 */
export function GatePipeline({
  summaries,
  selected,
  onSelect,
}: {
  summaries: StageGateSummary[];
  selected: string | null;
  onSelect: (stageKey: string) => void;
}) {
  if (summaries.length === 0) {
    return <p className="studio-preview-hint">This workflow has no stages yet — add them in Workflow Studio.</p>;
  }
  return (
    <ol className="gate-pipeline" aria-label="Stages, in order">
      {summaries.map(({ stage, workspaceCount, agents, missingAgents }) => {
        const checks = agents.reduce((sum, agent) => sum + agent.gate_checks.length + agent.handoff_checks.length, 0);
        const exits = stage.exit_actions_enabled ? stage.exit_actions.length : 0;
        const isSelected = stage.key === selected;
        return (
          <li key={stage.key} className="gate-pipeline-step">
            <Button
              variant="plain"
              type="button"
              className={`gate-pipeline-card${isSelected ? " gate-pipeline-card--selected" : ""}`}
              aria-pressed={isSelected}
              onClick={() => onSelect(stage.key)}
            >
              <span className="gate-pipeline-name">
                {stage.name || stage.key}
                {stage.stage_type === "gate" ? <span className="gate-studio-tone gate-studio-tone--blocking">Gate stage</span> : null}
              </span>
              <span className="gate-pipeline-fact">
                {plural(workspaceCount + stage.gate_commands.length, "command")}
                {stage.gate_commands.length ? ` (${stage.gate_commands.length} stage-only)` : ""}
              </span>
              <span className="gate-pipeline-fact">{plural(exits, "exit action")}</span>
              <span className="gate-pipeline-fact">
                {plural(checks, "agent check")}
                {missingAgents.length ? ` · ${plural(missingAgents.length, "unknown agent")}` : ""}
              </span>
            </Button>
          </li>
        );
      })}
    </ol>
  );
}
