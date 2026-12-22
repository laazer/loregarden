import { useId, useState, type FormEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";

import type {
  StudioAgent,
  StudioExitActionRequirementCatalog,
  StudioGateCheck,
  StudioHandoffCheck,
  StudioWorkflowStage,
} from "../../../api/types";
import { studioAgentPath } from "../../../lib/appNavigation";
import { Button } from "../../ui/Button";
import { Input } from "../../ui/Input";
import { GateHandoffEditor } from "../GateHandoffEditor";
import { StageExitActionsEditor } from "../StageExitActionsEditor";
import { plural } from "./gateAssignment";

/**
 * Everything that stands between a ticket and leaving one stage, editable in
 * place: the stage's own gate commands, its exit actions, and the checks of
 * each agent it runs (a gate stage's agent's gate checks are what it judges).
 */
export function StageGateEditor({
  stage,
  workspaceCommands,
  workflowCommands,
  workflowName,
  agents,
  missingAgents,
  agentWorkflowCount,
  catalog,
  readOnly,
  workspaceLink,
  onStageChange,
  onAgentChange,
  onClose,
}: {
  stage: StudioWorkflowStage;
  workspaceCommands: string[];
  /** Commands run on every handoff of this workflow, after the workspace's. */
  workflowCommands: string[];
  workflowName: string;
  /** The stage's agents, with any unsaved check edits applied. */
  agents: StudioAgent[];
  missingAgents: string[];
  agentWorkflowCount: (slug: string) => number;
  catalog: StudioExitActionRequirementCatalog | undefined;
  /** The workflow is built in: its stage cannot change here. */
  readOnly: boolean;
  workspaceLink: ReactNode;
  onStageChange: (patch: Partial<StudioWorkflowStage>) => void;
  onAgentChange: (slug: string, gates: StudioGateCheck[], handoffs: StudioHandoffCheck[]) => void;
  onClose: () => void;
}) {
  const id = useId();
  const name = stage.name || stage.key;
  return (
    <section
      className="gate-card gate-stage-editor"
      aria-labelledby={`${id}-title`}
      onKeyDown={(event) => {
        if (event.key === "Escape") onClose();
      }}
    >
      <div className="gate-card-head">
        <div>
          <div className="gate-studio-kind">{stage.stage_type === "gate" ? "Gate stage" : "Stage"}</div>
          <h3 id={`${id}-title`}>Leaving {name}</h3>
        </div>
        <Button variant="secondary" onClick={onClose}>
          Close
        </Button>
      </div>
      {readOnly ? (
        <p className="gate-hint">This workflow is built in, so its stages cannot change here. Agent checks still can.</p>
      ) : null}

      <h4 className="gate-stage-editor-heading">Gate commands</h4>
      <p className="gate-hint">
        {workspaceCommands.length || workflowCommands.length ? (
          <>
            {[
              workspaceCommands.length ? `${plural(workspaceCommands.length, "workspace-wide command")}` : "",
              workflowCommands.length ? `${plural(workflowCommands.length, "command")} on every handoff of ${workflowName}` : "",
            ]
              .filter(Boolean)
              .join(" and ")}{" "}
            run first ({workspaceLink}), then these:
          </>
        ) : (
          "No workspace-wide commands. These run when a ticket leaves this stage:"
        )}
      </p>
      <StageCommands
        idPrefix={id}
        commands={stage.gate_commands}
        readOnly={readOnly}
        onChange={(gate_commands) => onStageChange({ gate_commands })}
      />

      <h4 className="gate-stage-editor-heading">Exit actions</h4>
      <StageExitActionsEditor
        idPrefix={`${id}-${stage.key}`}
        enabled={stage.exit_actions_enabled}
        actions={stage.exit_actions}
        readOnly={readOnly}
        catalog={catalog}
        onChange={(enabled, actions) =>
          onStageChange({ exit_actions_enabled: enabled, exit_actions: enabled ? actions : [] })
        }
      />

      <h4 className="gate-stage-editor-heading">Agent checks</h4>
      <p className="gate-hint">Prompt text the agent reads before it hands off. Nothing enforces it.</p>
      {agents.length === 0 && missingAgents.length === 0 ? (
        <p className="studio-preview-hint">This stage runs no agent.</p>
      ) : null}
      {missingAgents.map((slug) => (
        <p key={slug} className="gate-load-error" role="alert">
          This stage names agent {slug}, which does not exist — its checks cannot be shown.
        </p>
      ))}
      {agents.map((agent) => (
        <AgentChecks
          key={agent.slug}
          agent={agent}
          usedBy={agentWorkflowCount(agent.slug)}
          onChange={(gates, handoffs) => onAgentChange(agent.slug, gates, handoffs)}
        />
      ))}
    </section>
  );
}

function StageCommands({
  idPrefix,
  commands,
  readOnly,
  onChange,
}: {
  idPrefix: string;
  commands: string[];
  readOnly: boolean;
  onChange: (commands: string[]) => void;
}) {
  const [draft, setDraft] = useState("");
  const trimmed = draft.trim();
  const add = (event: FormEvent) => {
    event.preventDefault();
    if (!trimmed || commands.includes(trimmed)) return;
    onChange([...commands, trimmed]);
    setDraft("");
  };
  return (
    <>
      {commands.length === 0 ? <p className="studio-preview-hint">None on this stage.</p> : null}
      <ol className="gate-stage-commands">
        {commands.map((command, index) => (
          <li key={command}>
            <code className="gate-mono">{command}</code>
            {!readOnly ? (
              <Button
                variant="secondary"
                aria-label={`Remove ${command} from this stage`}
                onClick={() => onChange(commands.filter((_, i) => i !== index))}
              >
                Remove
              </Button>
            ) : null}
          </li>
        ))}
      </ol>
      {!readOnly ? (
        <form className="gate-matrix-add" onSubmit={add} aria-label="Add a gate command to this stage">
          <label htmlFor={`${idPrefix}-stage-command`} className="gate-sr-only">
            New command for this stage
          </label>
          <Input
            id={`${idPrefix}-stage-command`}
            className="gate-mono gate-matrix-add-input"
            placeholder="Command to run on leaving this stage"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
          />
          <Button type="submit" variant="secondary" disabled={!trimmed || commands.includes(trimmed)}>
            Add to stage
          </Button>
        </form>
      ) : null}
    </>
  );
}

function AgentChecks({
  agent,
  usedBy,
  onChange,
}: {
  agent: StudioAgent;
  usedBy: number;
  onChange: (gates: StudioGateCheck[], handoffs: StudioHandoffCheck[]) => void;
}) {
  const locked = Boolean(agent.read_only);
  return (
    <div className="gate-agent-checks">
      <div className="gate-card-head">
        <strong>{agent.name || agent.slug}</strong>
        <span className="gate-hint">
          {usedBy > 1 ? `Shared by ${usedBy} workflows — an edit here changes all of them. ` : ""}
          <Link to={studioAgentPath(agent.slug)}>Open in Agent Studio</Link>
        </span>
      </div>
      {locked ? (
        <>
          <p className="gate-hint">This agent is read-only here; open it in Agent Studio.</p>
          <ul className="gate-stage-commands">
            {agent.gate_checks.map((check, index) => (
              <li key={`g${index}`}>{[check.title, check.impact].filter(Boolean).join(" — ") || check.kind}</li>
            ))}
            {agent.handoff_checks.map((check, index) => (
              <li key={`h${index}`}>{check.prompt || check.kind}</li>
            ))}
          </ul>
          {agent.gate_checks.length + agent.handoff_checks.length === 0 ? (
            <p className="studio-preview-hint">No checks.</p>
          ) : null}
        </>
      ) : (
        <GateHandoffEditor gateChecks={agent.gate_checks} handoffChecks={agent.handoff_checks} onChange={onChange} />
      )}
    </div>
  );
}
