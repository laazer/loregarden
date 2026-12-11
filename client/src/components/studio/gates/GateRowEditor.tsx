import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import type { StudioWorkflowStage } from "../../../api/types";
import { Button } from "../../ui/Button";
import { Input } from "../../ui/Input";
import { Textarea } from "../../ui/Textarea";
import { hasUnbalancedQuotes } from "../gateCommand";
import type { GateRow, GateRowScope } from "./gateAssignment";

/**
 * One gate command: its text, where it runs, and removing it. Changes go into
 * the view's draft; nothing is written until the save bar's Save and publish.
 */
export function GateRowEditor({
  row,
  stages,
  workflowName,
  workflowReadOnly,
  workspaceSlug,
  workspaceLink,
  onRename,
  onScope,
  onRemove,
  onClose,
}: {
  row: GateRow;
  stages: StudioWorkflowStage[];
  workflowName: string;
  /** A stage-scoped command cannot change, and a command cannot become one. */
  workflowReadOnly: boolean;
  workspaceSlug: string;
  /** Link to the workspace-wide editor, for testing, ordering and self-repair. */
  workspaceLink: ReactNode;
  onRename: (from: string, to: string) => void;
  onScope: (command: string, scope: GateRowScope) => void;
  onRemove: (command: string) => void;
  onClose: () => void;
}) {
  const id = useId();
  const [text, setText] = useState(row.command);
  const field = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    setText(row.command);
    field.current?.focus({ preventScroll: true });
  }, [row.command]);

  const workspace = row.scope === "workspace";
  const locked = !workspace && workflowReadOnly;
  const trimmed = text.trim();
  const unbalanced = hasUnbalancedQuotes(trimmed);
  const canApply = Boolean(trimmed) && trimmed !== row.command && !unbalanced && !locked;
  const stageNames = row.stageKeys.map((key) => stages.find((stage) => stage.key === key)?.name || key);

  return (
    <section
      className="gate-card gate-row-editor"
      aria-labelledby={`${id}-title`}
      onKeyDown={(event) => {
        if (event.key === "Escape") onClose();
      }}
    >
      <div className="gate-card-head">
        <h3 id={`${id}-title`}>Edit gate</h3>
        <Button variant="secondary" onClick={onClose}>
          Close
        </Button>
      </div>
      <label htmlFor={`${id}-command`} className="studio-stage-field-label">
        Command
      </label>
      <Textarea
        id={`${id}-command`}
        ref={field}
        className="gate-mono"
        rows={2}
        value={text}
        disabled={locked}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && canApply) onRename(row.command, trimmed);
        }}
      />
      {unbalanced ? (
        <p className="gate-load-error" role="alert">
          This command has an unclosed quote, so it cannot run.
        </p>
      ) : null}
      <div className="gate-row-editor-actions">
        <Button variant="secondary" disabled={!canApply} onClick={() => onRename(row.command, trimmed)}>
          Apply text
        </Button>
      </div>

      <fieldset className="gate-row-editor-scope" disabled={workflowReadOnly}>
        <legend className="studio-stage-field-label">Runs</legend>
        <label>
          <Input
            type="radio"
            name={`${id}-scope`}
            checked={workspace}
            onChange={() => onScope(row.command, "workspace")}
          />{" "}
          On every handoff in {workspaceSlug}, whatever the workflow
        </label>
        <label>
          <Input
            type="radio"
            name={`${id}-scope`}
            checked={row.scope === "workflow"}
            onChange={() => onScope(row.command, "workflow")}
          />{" "}
          Every handoff of this workflow, {workflowName}, in every workspace that runs it — stages added later
          included
        </label>
        <label>
          <Input
            type="radio"
            name={`${id}-scope`}
            checked={row.scope === "stages"}
            onChange={() => onScope(row.command, "stages")}
          />{" "}
          Only on leaving chosen stages of {workflowName}, in every workspace that runs it
        </label>
      </fieldset>
      <p className="gate-hint">
        {row.scope !== "stages"
          ? "Switching to chosen stages ticks every stage first; untick the ones it should skip."
          : stageNames.length
            ? `Now on: ${stageNames.join(", ")}. Tick or untick stages in the table.`
            : "On no stage yet — tick one in the table, or it is dropped on save."}
      </p>
      {workflowReadOnly ? (
        <p className="gate-hint">This workflow is built in, so its stages cannot change here.</p>
      ) : null}
      {workspace ? <p className="gate-hint">Test it, reorder it or set self-repair in {workspaceLink}.</p> : null}

      <div className="gate-row-editor-actions">
        <Button variant="secondary" className="gate-btn-danger" disabled={locked} onClick={() => onRemove(row.command)}>
          Remove gate
        </Button>
      </div>
    </section>
  );
}
