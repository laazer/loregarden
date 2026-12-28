import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";

import { api } from "../../../api/client";
import type { OrchestrationProfileView } from "../../../api/gateTypes";
import type {
  StudioAgent,
  StudioGateCheck,
  StudioHandoffCheck,
  StudioWorkflow,
  StudioWorkflowStage,
  WorkspaceSummary,
} from "../../../api/types";
import { describeError, errorStatus } from "../../../state/toastStore";
import {
  agentWorkflowCounts,
  gateRows,
  removeStageGate,
  renameStageGate,
  setStageGate,
  stageSummaries,
  type GateRowScope,
} from "./gateAssignment";
import { GateMatrix, WORKFLOW_TARGET, WORKSPACE_TARGET } from "./GateMatrix";
import { GatePipeline } from "./GatePipeline";
import { GateRowEditor } from "./GateRowEditor";
import { GateSaveBar, type GateSaveSummary } from "./GateSaveBar";
import { saveGateChanges, type GateSavePlan } from "./gateSave";
import { StageGateEditor } from "./StageGateEditor";
import { runsHere } from "./gateControlModel";

type AgentChecks = Pick<StudioAgent, "gate_checks" | "handoff_checks">;
export type GateView = "matrix" | "pipeline";

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/**
 * A workflow's gates in one place: the matrix ("what runs where") and the
 * pipeline ("what stands between each stage and the next"), over one draft,
 * saved and published together. Keyed on the workflow by its caller, so a
 * switch of workflow starts a fresh draft.
 */
export function WorkflowGatesView({
  workspace,
  profile,
  workflow,
  workflows,
  agents,
  agentsLoading,
  workspaceLink,
  onDirtyChange,
}: {
  workspace: WorkspaceSummary;
  profile: OrchestrationProfileView;
  workflow: StudioWorkflow;
  workflows: StudioWorkflow[];
  agents: StudioAgent[] | undefined;
  agentsLoading: boolean;
  workspaceLink: (label: string) => ReactNode;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const view: GateView = params.get("view") === "pipeline" ? "pipeline" : "matrix";
  const selectedStage = params.get("stage");
  const [selectedGate, setSelectedGate] = useState<string | null>(null);

  const [stages, setStages] = useState<StudioWorkflowStage[]>(workflow.stages);
  const [workspaceCommands, setWorkspaceCommands] = useState<string[]>(profile.gates_commands);
  const [workflowCommands, setWorkflowCommands] = useState<string[]>(workflow.gate_commands);
  const [agentEdits, setAgentEdits] = useState<Record<string, AgentChecks>>({});
  /** Stage commands unticked from every stage this draft: shown until saved. */
  const [unassigned, setUnassigned] = useState<string[]>([]);

  const stagesDirty = !same(stages, workflow.stages);
  const workspaceDirty = !same(workspaceCommands, profile.gates_commands);
  const workflowGatesDirty = !same(workflowCommands, workflow.gate_commands);
  const workflowDirty = stagesDirty || workflowGatesDirty;
  const agentsBySlug = useMemo(() => new Map((agents ?? []).map((agent) => [agent.slug, agent])), [agents]);
  const changedAgents = Object.entries(agentEdits).filter(([slug, edit]) => {
    const saved = agentsBySlug.get(slug);
    return saved && !same(edit, { gate_checks: saved.gate_checks, handoff_checks: saved.handoff_checks });
  });
  const dirty = workflowDirty || workspaceDirty || changedAgents.length > 0;
  useEffect(() => onDirtyChange(dirty), [dirty, onDirtyChange]);

  // A save, or another tab, refreshes what is saved; a clean draft follows it.
  useEffect(() => {
    if (!stagesDirty) setStages(workflow.stages);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- follow the saved copy only while clean
  }, [workflow.stages]);
  useEffect(() => {
    if (!workflowGatesDirty) setWorkflowCommands(workflow.gate_commands);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- follow the saved copy only while clean
  }, [workflow.gate_commands]);
  useEffect(() => {
    if (!workspaceDirty) setWorkspaceCommands(profile.gates_commands);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- follow the saved copy only while clean
  }, [profile.gates_commands]);

  const readOnly = Boolean(workflow.read_only || workflow.built_in);
  const drift = useQuery({
    queryKey: ["studio-workflow-drift", workflow.slug],
    queryFn: () => api.studioWorkflowDrift(workflow.slug),
    enabled: !readOnly,
  });
  const catalog = useQuery({
    queryKey: ["studio-exit-action-requirements"],
    queryFn: api.studioExitActionRequirements,
  });

  const rows = useMemo(
    () => gateRows(workspaceCommands, workflowCommands, stages, unassigned),
    [workspaceCommands, workflowCommands, stages, unassigned],
  );
  const usage = useMemo(() => agentWorkflowCounts(workflows), [workflows]);
  const effectiveAgents = useMemo(
    () => (agents ?? []).map((agent) => ({ ...agent, ...agentEdits[agent.slug] })),
    [agents, agentEdits],
  );
  const summaries = useMemo(
    () => stageSummaries(stages, workspaceCommands, workflowCommands, effectiveAgents),
    [stages, workspaceCommands, workflowCommands, effectiveAgents],
  );

  const plan = (confirmStageRemoval: boolean): GateSavePlan => ({
    workspaceSlug: workspace.slug,
    profile: workspaceDirty ? { base: profile, commands: workspaceCommands } : null,
    workflow: workflowDirty
      ? {
          slug: workflow.slug,
          // A command left on no stage has nowhere to run: it is dropped, as the editor said.
          stages: stages.map((stage, index) => ({ ...stage, order: index + 1 })),
          gateCommands: workflowCommands,
          confirmStageRemoval,
        }
      : null,
    agents: changedAgents.map(([slug, edit]) => ({ slug, ...edit })),
  });

  const save = useMutation({
    meta: { errorTitle: "Save gates" },
    mutationFn: (confirmStageRemoval: boolean) => saveGateChanges(plan(confirmStageRemoval), api),
    onSuccess: () => {
      setAgentEdits({});
      setUnassigned([]);
    },
    onSettled: () => {
      // Partial saves land too: refresh every owner either way.
      void qc.invalidateQueries({ queryKey: ["orchestration-profile", workspace.slug] });
      void qc.invalidateQueries({ queryKey: ["studio-workflows"] });
      void qc.invalidateQueries({ queryKey: ["studio-agents"] });
      void qc.invalidateQueries({ queryKey: ["workflow-templates"] });
      void qc.invalidateQueries({ queryKey: ["studio-workflow-drift", workflow.slug] });
    },
  });
  const publishCause = save.error && "cause" in save.error ? (save.error as { cause: unknown }).cause : null;
  const needsRemovalConfirm = errorStatus(publishCause) === 409;

  const discard = () => {
    setStages(workflow.stages);
    setWorkspaceCommands(profile.gates_commands);
    setWorkflowCommands(workflow.gate_commands);
    setAgentEdits({});
    setUnassigned([]);
    setSelectedGate(null);
    save.reset();
  };

  const select = (next: { stage?: string | null }) => {
    const updated = new URLSearchParams(params);
    if (next.stage !== undefined) {
      if (next.stage) updated.set("stage", next.stage);
      else updated.delete("stage");
    }
    setParams(updated, { replace: true });
  };

  // ---- edits ----
  const toggle = (command: string, stageKey: string, on: boolean) => {
    if (!on) setUnassigned((current) => (current.includes(command) ? current : [...current, command]));
    setStages((current) => setStageGate(current, command, stageKey, on));
  };
  const add = (command: string, target: string) => {
    if (target === WORKSPACE_TARGET) setWorkspaceCommands((current) => [...current, command]);
    else if (target === WORKFLOW_TARGET) setWorkflowCommands((current) => [...current, command]);
    else setStages((current) => setStageGate(current, command, target, true));
    setSelectedGate(command);
  };
  const renameIn = (from: string, to: string) => (current: string[]) =>
    current.map((command) => (command === from ? to : command));
  const rename = (from: string, to: string) => {
    if (workspaceCommands.includes(from)) {
      setWorkspaceCommands(renameIn(from, to));
    } else if (workflowCommands.includes(from)) {
      setWorkflowCommands(renameIn(from, to));
    } else {
      setStages((current) => renameStageGate(current, from, to));
      setUnassigned((current) => current.map((command) => (command === from ? to : command)));
    }
    setSelectedGate(to);
  };
  /** Move a command to one level, taking it off the others, so it is listed once. */
  const rescope = (command: string, scope: GateRowScope) => {
    const current = rows.find((row) => row.command === command)?.scope;
    if (!current || current === scope) return;
    const without = (list: string[]) => list.filter((existing) => existing !== command);
    setWorkspaceCommands((list) => (scope === "workspace" ? [...without(list), command] : without(list)));
    setWorkflowCommands((list) => (scope === "workflow" ? [...without(list), command] : without(list)));
    setStages((list) => {
      const cleared = removeStageGate(list, command);
      // Chosen stages starts from every stage; the editor says to untick the ones it should skip.
      return scope === "stages" ? cleared.reduce((acc, stage) => setStageGate(acc, command, stage.key, true), cleared) : cleared;
    });
  };
  const remove = (command: string) => {
    setWorkspaceCommands((current) => current.filter((existing) => existing !== command));
    setWorkflowCommands((current) => current.filter((existing) => existing !== command));
    setStages((current) => removeStageGate(current, command));
    setUnassigned((current) => current.filter((existing) => existing !== command));
    setSelectedGate(null);
  };
  const patchStage = (key: string, patch: Partial<StudioWorkflowStage>) =>
    setStages((current) => current.map((stage) => (stage.key === key ? { ...stage, ...patch } : stage)));
  const editAgent = (slug: string, gate_checks: StudioGateCheck[], handoff_checks: StudioHandoffCheck[]) =>
    setAgentEdits((current) => ({ ...current, [slug]: { gate_checks, handoff_checks } }));

  const selectedRow = rows.find((row) => row.command === selectedGate) ?? null;
  const selectedSummary = summaries.find((summary) => summary.stage.key === selectedStage) ?? null;

  const summary: GateSaveSummary = {
    workspaceSlug: workspace.slug,
    workspaceChanged: workspaceDirty,
    workflowName: workflow.name || workflow.slug,
    workflowGatesChanged: workflowGatesDirty,
    changedStages: stages
      .filter((stage) => !same(stage, workflow.stages.find((saved) => saved.key === stage.key)))
      .map((stage) => stage.name || stage.key),
    agents: changedAgents.map(([slug]) => ({
      name: agentsBySlug.get(slug)?.name || slug,
      workflows: usage.get(slug) ?? 0,
    })),
    drift: workflowDirty ? drift.data ?? null : null,
    driftError: workflowDirty && drift.isError ? describeError(drift.error, "the request failed") : null,
    droppedCommands: rows.filter((row) => row.scope === "stages" && row.stageKeys.length === 0).map((r) => r.command),
  };

  return (
    <div className="gate-studio-sections">
      <p className="gate-hint">
        {runsHere(workflow, workspace)
          ? `${workspace.slug} runs this workflow.`
          : `${workspace.slug} runs another workflow by default; these stage gates apply to tickets on ${workflow.name || workflow.slug}.`}{" "}
        Workspace-wide commands come from {workspaceLink(`${workspace.slug}'s workspace-wide commands`)}.
      </p>

      {!profile.gates_enabled ? (
        <p className="gate-banner" role="status">
          Gates are off for {workspace.slug}, so nothing here runs there until they are switched on in{" "}
          {workspaceLink("the workspace-wide view")}.
        </p>
      ) : null}
      {readOnly ? (
        <p className="gate-hint">
          {workflow.name || workflow.slug} is built in: its stages are read-only here. Workspace-wide commands and agent
          checks can still change.
        </p>
      ) : null}

      {view === "matrix" ? (
        <div className="gate-split">
          <GateMatrix
            rows={rows}
            stages={stages}
            workflowName={workflow.name || workflow.slug}
            readOnly={readOnly}
            selected={selectedGate}
            onSelect={setSelectedGate}
            onToggle={toggle}
            onAdd={add}
          />
          {selectedRow ? (
            <GateRowEditor
              row={selectedRow}
              stages={stages}
              workflowName={workflow.name || workflow.slug}
              workflowReadOnly={readOnly}
              workspaceSlug={workspace.slug}
              workspaceLink={workspaceLink("the workspace-wide editor")}
              onRename={rename}
              onScope={rescope}
              onRemove={remove}
              onClose={() => setSelectedGate(null)}
            />
          ) : null}
        </div>
      ) : (
        <div className="gate-split">
          {agentsLoading ? <p className="studio-preview-hint">Loading the agents {workflow.slug} runs…</p> : null}
          <GatePipeline summaries={summaries} selected={selectedStage} onSelect={(stage) => select({ stage })} />
          {selectedSummary ? (
            <StageGateEditor
              stage={selectedSummary.stage}
              workspaceCommands={workspaceCommands}
              workflowCommands={workflowCommands}
              workflowName={workflow.name || workflow.slug}
              agents={selectedSummary.agents}
              missingAgents={agentsLoading ? [] : selectedSummary.missingAgents}
              agentWorkflowCount={(slug) => usage.get(slug) ?? 0}
              catalog={catalog.data}
              readOnly={readOnly}
              workspaceLink={workspaceLink("workspace-wide")}
              onStageChange={(patch) => patchStage(selectedSummary.stage.key, patch)}
              onAgentChange={editAgent}
              onClose={() => select({ stage: null })}
            />
          ) : null}
        </div>
      )}

      <GateSaveBar
        dirty={dirty}
        summary={summary}
        saving={save.isPending}
        error={save.error ? describeError(save.error, "the save failed") : null}
        needsRemovalConfirm={needsRemovalConfirm}
        onConfirmRemoval={() => save.mutate(true)}
        onSave={() => save.mutate(false)}
        onDiscard={discard}
      />
    </div>
  );
}
