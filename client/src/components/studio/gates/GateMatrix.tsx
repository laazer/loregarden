import { useId, useState, type FormEvent } from "react";

import type { StudioWorkflowStage } from "../../../api/types";
import { Button } from "../../ui/Button";
import { Input } from "../../ui/Input";
import { Select } from "../../ui/Select";
import { gateCommandLabel } from "../gateCommand";
import type { GateRow } from "./gateAssignment";

/** The add form's target: the workspace, the workflow, or one stage's key. */
export const WORKSPACE_TARGET = "__workspace__";
export const WORKFLOW_TARGET = "__workflow__";

/**
 * "What runs when a ticket leaves each stage?" as a table: a row per command,
 * a column per stage. A workspace- or workflow-wide command fills its row; a
 * stage command has a checkbox per stage, so assigning it somewhere else is one
 * click.
 * Selecting a row's command opens its editor (rename, scope, remove).
 */
export function GateMatrix({
  rows,
  stages,
  workflowName,
  readOnly,
  selected,
  onSelect,
  onToggle,
  onAdd,
}: {
  rows: GateRow[];
  stages: StudioWorkflowStage[];
  workflowName: string;
  /** Stage cells and the add form are disabled; workspace rows stay selectable. */
  readOnly: boolean;
  selected: string | null;
  onSelect: (command: string) => void;
  onToggle: (command: string, stageKey: string, on: boolean) => void;
  onAdd: (command: string, target: string) => void;
}) {
  const formId = useId();
  const [command, setCommand] = useState("");
  const [target, setTarget] = useState(WORKSPACE_TARGET);
  const trimmed = command.trim();
  const exists = rows.some((row) => row.command === trimmed);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!trimmed || exists) return;
    onAdd(trimmed, target);
    setCommand("");
  };

  return (
    <div className="gate-matrix-wrap">
      <div className="gate-matrix-scroll">
        <table className="gate-matrix">
          <caption className="gate-sr-only">
            Gate commands, and the stages each one runs on leaving
          </caption>
          <thead>
            <tr>
              <th scope="col" className="gate-matrix-command-head">
                Gate command
              </th>
              <th scope="col">Runs</th>
              {stages.map((stage) => (
                <th key={stage.key} scope="col" className="gate-matrix-stage-head" title={stage.key}>
                  {stage.name || stage.key}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={stages.length + 2} className="gate-matrix-empty">
                  No gate commands yet — every handoff passes straight through. Add one below.
                </td>
              </tr>
            ) : (
              rows.map((row) => (
                <MatrixRow
                  key={row.command}
                  row={row}
                  stages={stages}
                  workflowName={workflowName}
                  readOnly={readOnly}
                  selected={row.command === selected}
                  onSelect={onSelect}
                  onToggle={onToggle}
                />
              ))
            )}
          </tbody>
        </table>
      </div>
      {/* ux-ok: a one-line quick add under the table it adds a row to, like a spreadsheet's new row; the select is only where the row starts, and the row opens in the side editor at once. A modal would hide the table the choice is made against. */}
      <form className="gate-matrix-add" onSubmit={submit} aria-label="Add a gate command">
        <label htmlFor={`${formId}-command`} className="gate-sr-only">
          New gate command
        </label>
        <Input
          id={`${formId}-command`}
          className="gate-mono gate-matrix-add-input"
          placeholder="New gate command, e.g. uv run pytest -x"
          value={command}
          onChange={(event) => setCommand(event.target.value)}
        />
        <label htmlFor={`${formId}-target`} className="gate-sr-only">
          Where it runs
        </label>
        <Select id={`${formId}-target`} value={target} onChange={(event) => setTarget(event.target.value)}>
          <option value={WORKSPACE_TARGET}>On every handoff (workspace-wide)</option>
          <option value={WORKFLOW_TARGET} disabled={readOnly}>
            On every handoff of this workflow
          </option>
          {stages.map((stage) => (
            <option key={stage.key} value={stage.key} disabled={readOnly}>
              On leaving {stage.name || stage.key}
            </option>
          ))}
        </Select>
        <Button type="submit" variant="secondary" disabled={!trimmed || exists}>
          Add gate
        </Button>
        {exists ? (
          <span className="gate-hint" role="status">
            Already a gate here — select its row to change where it runs.
          </span>
        ) : null}
      </form>
    </div>
  );
}

function MatrixRow({
  row,
  stages,
  workflowName,
  readOnly,
  selected,
  onSelect,
  onToggle,
}: {
  row: GateRow;
  stages: StudioWorkflowStage[];
  workflowName: string;
  readOnly: boolean;
  selected: boolean;
  onSelect: (command: string) => void;
  onToggle: (command: string, stageKey: string, on: boolean) => void;
}) {
  const workspace = row.scope === "workspace";
  const spans = row.scope !== "stages";
  const stageName = (key: string) => stages.find((stage) => stage.key === key)?.name || key;
  const redundant = [
    row.duplicatedOn.length ? `Also listed on ${row.duplicatedOn.map(stageName).join(", ")}` : "",
    row.alsoInWorkflow ? `also listed for ${workflowName}` : "",
  ].filter(Boolean);
  return (
    <tr className={selected ? "gate-matrix-row--selected" : undefined}>
      <th scope="row" className="gate-matrix-command">
        <Button
          variant="plain"
          type="button"
          className="gate-matrix-command-btn"
          aria-pressed={selected}
          aria-label={`Edit ${row.command}`}
          title={row.command}
          onClick={() => onSelect(row.command)}
        >
          <span className="gate-matrix-command-name">{gateCommandLabel(row.command)}</span>
          <span className="gate-matrix-command-full gate-mono">{row.command}</span>
        </Button>
      </th>
      <td>
        <span className={`gate-studio-tone gate-studio-tone--${spans ? "blocking" : "parking"}`}>
          {workspace
            ? "Every handoff"
            : spans
              ? `Every handoff in ${workflowName}`
              : `${row.stageKeys.length} of ${stages.length} stages`}
        </span>
      </td>
      {spans ? (
        <td colSpan={stages.length} className="gate-matrix-cell--all">
          <span
            className={`gate-matrix-span${workspace ? "" : " gate-matrix-span--workflow"}`}
            role="img"
            aria-label={
              workspace
                ? `Runs on leaving every stage: ${row.command}`
                : `Runs on leaving every stage of ${workflowName}: ${row.command}`
            }
          >
            <span className="gate-matrix-span-line" aria-hidden="true" />
          </span>
          {redundant.length ? (
            <span className="gate-hint"> {redundant.join("; ")}; it still runs once.</span>
          ) : null}
        </td>
      ) : null}
      {spans ? null : stages.map((stage) => {
        const label = `${row.command} when leaving ${stage.name || stage.key}`;
        const on = row.stageKeys.includes(stage.key);
        return (
          <td key={stage.key} className="gate-matrix-cell">
            <Input
              type="checkbox"
              checked={on}
              disabled={readOnly}
              aria-label={`Run ${label}`}
              onChange={(event) => onToggle(row.command, stage.key, event.target.checked)}
            />
          </td>
        );
      })}
    </tr>
  );
}
