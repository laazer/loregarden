import type { StudioWorkflowDrift } from "../../../api/types";
import { Button } from "../../ui/Button";

export interface GateSaveSummary {
  workspaceSlug: string;
  workspaceChanged: boolean;
  workflowName: string;
  changedStages: string[];
  /** The commands run on every handoff of this workflow changed. */
  workflowGatesChanged: boolean;
  agents: Array<{ name: string; workflows: number }>;
  /** The draft's unpublished Workflow Studio edits, read before this save. */
  drift: StudioWorkflowDrift | null;
  driftError: string | null;
  /** Stage commands on no stage: saving drops them. */
  droppedCommands: string[];
}

/** Workflow Studio edits the publish would also make live, beyond the stages changed here. */
function otherDraftEdits(summary: GateSaveSummary): string | null {
  const drift = summary.drift;
  if (!drift) return null;
  if (!drift.published) return `${summary.workflowName} has never been published; this publishes it for the first time.`;
  if (!drift.drifted) return null;
  const parts = [
    drift.stages_added.length ? `adds ${drift.stages_added.join(", ")}` : "",
    drift.stages_removed.length ? `removes ${drift.stages_removed.join(", ")}` : "",
    Object.keys(drift.stages_changed).length ? `changes ${Object.keys(drift.stages_changed).join(", ")}` : "",
    JSON.stringify(drift.draft_gate_commands) !== JSON.stringify(drift.template_gate_commands)
      ? "changes the gates on every handoff"
      : "",
  ].filter(Boolean);
  return `The draft already holds unpublished Workflow Studio edits (${parts.join("; ") || "transitions"}); publishing makes those live too.`;
}

/** What changes in the workflow itself, which Save writes to its draft and publishes. */
function workflowChanges(summary: GateSaveSummary): string {
  const parts = [
    summary.workflowGatesChanged ? "the gates on every handoff" : "",
    summary.changedStages.length ? summary.changedStages.join(", ") : "",
  ].filter(Boolean);
  return parts.length ? `${parts.join(" and ")} in ${summary.workflowName} (saved and published)` : "";
}

/**
 * Says, before anything is written, exactly what Save will change and where,
 * and after a failure, what already landed. Sticky at the foot of the view.
 */
export function GateSaveBar({
  dirty,
  summary,
  saving,
  error,
  needsRemovalConfirm,
  onConfirmRemoval,
  onSave,
  onDiscard,
}: {
  dirty: boolean;
  summary: GateSaveSummary;
  saving: boolean;
  error: string | null;
  needsRemovalConfirm: boolean;
  onConfirmRemoval: () => void;
  onSave: () => void;
  onDiscard: () => void;
}) {
  const changes = [
    summary.workspaceChanged ? `the workspace-wide commands of ${summary.workspaceSlug}` : "",
    workflowChanges(summary),
    ...summary.agents.map((agent) =>
      agent.workflows > 1 ? `agent ${agent.name} (used by ${agent.workflows} workflows)` : `agent ${agent.name}`,
    ),
  ].filter(Boolean);
  const draftNote = otherDraftEdits(summary);

  return (
    <div className="gate-save-bar" aria-live="polite">
      <div className="gate-save-bar-text">
        {error ? (
          <p className="gate-load-error" role="alert">
            {error}
          </p>
        ) : null}
        {needsRemovalConfirm ? (
          <p className="gate-load-error" role="alert">
            Publishing would remove a stage that live tickets are sitting on.
          </p>
        ) : null}
        {!dirty ? (
          <p className="gate-hint">All changes saved.</p>
        ) : (
          <>
            <p className="gate-hint">Save changes {changes.join("; ")}.</p>
            {summary.droppedCommands.length ? (
              <p className="gate-hint">
                On no stage, so dropped on save: <code className="gate-mono">{summary.droppedCommands.join(", ")}</code>
              </p>
            ) : null}
            {draftNote ? <p className="gate-hint">{draftNote}</p> : null}
            {summary.driftError ? (
              <p className="gate-load-error" role="alert">
                Couldn't check {summary.workflowName} for other unpublished edits: {summary.driftError}. Publishing
                makes the whole draft live.
              </p>
            ) : null}
          </>
        )}
      </div>
      <div className="gate-banner-actions">
        <Button variant="secondary" disabled={!dirty || saving} onClick={onDiscard}>
          Discard
        </Button>
        {needsRemovalConfirm ? (
          <Button variant="secondary" className="gate-btn-danger" disabled={saving} onClick={onConfirmRemoval}>
            Publish anyway
          </Button>
        ) : (
          <Button variant="primary" disabled={!dirty || saving} onClick={onSave}>
            {saving
              ? "Saving…"
              : !summary.changedStages.length && !summary.workflowGatesChanged
                ? "Save"
                : draftNote
                  ? "Save and publish all"
                  : "Save and publish"}
          </Button>
        )}
      </div>
    </div>
  );
}
