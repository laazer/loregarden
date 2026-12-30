import { useQuery } from "@tanstack/react-query";
import { NavLink } from "react-router-dom";
import { useEffect, useState } from "react";

import { api } from "../api/client";
import { AgentEditor } from "../components/studio/AgentEditor";
import { AgentIndex } from "../components/studio/AgentIndex";
import { NewAgentDialog } from "../components/studio/NewAgentDialog";
import { NewWorkflowDialog } from "../components/studio/NewWorkflowDialog";
import { SkillEditor } from "../components/studio/SkillEditor";
import { SkillIndex } from "../components/studio/SkillIndex";
import { WorkflowEditor } from "../components/studio/WorkflowEditor";
import { WorkflowIndex } from "../components/studio/WorkflowIndex";
import { PageTopbar } from "../components/TopbarPageSlot";
import { GateStudioPanel } from "../components/studio/gates/GateStudioPanel";
import { PaneSkeleton } from "../components/ui/PaneSkeleton";
import { IndexLoadError } from "../components/studio/StudioIndex";
import {
  navigateToStudio,
  navigateToStudioAgent,
  navigateToStudioWorkflow,
  useStudioResourceFromRoute,
  useStudioSectionFromRoute,
} from "../lib/useAppNavigation";
import { isStudioNewResource, studioPath } from "../lib/appNavigation";
import { useUiStore } from "../state/uiStore";
import { usePolledReadFailure } from "../hooks/usePolledReadFailure";

const SECTIONS = [
  ["agents", "Agents", "Agent Studio"],
  ["workflows", "Workflows", "Workflow Studio"],
  ["gates", "Gates", "Gate Studio"],
  ["skills", "Skills", "Skill Studio"],
] as const;

export function StudioPage() {
  const tab = useStudioSectionFromRoute();
  const studioResourceId = useStudioResourceFromRoute();
  const isNew = isStudioNewResource(studioResourceId);
  const resourceSlug = studioResourceId && !isNew ? studioResourceId : null;

  const agents = useQuery({ queryKey: ["studio-agents"], queryFn: api.studioAgents, meta: { suppressErrorToast: true } });
  const showAgentIndex = tab === "agents" && studioResourceId === null;
  const agentRunStats = useQuery({
    queryKey: ["studio-agent-run-stats"],
    queryFn: api.studioAgentRunStats,
    enabled: showAgentIndex,
  });
  const agentRuleBreaks = useQuery({
    queryKey: ["studio-agent-rule-breaks"],
    queryFn: api.studioAgentRuleBreakIndex,
    enabled: showAgentIndex,
  });
  const [newAgentOpen, setNewAgentOpen] = useState(false);
  const workflows = useQuery({ queryKey: ["studio-workflows"], queryFn: api.studioWorkflows, meta: { suppressErrorToast: true } });
  const agentsFailure = usePolledReadFailure(agents, "agents", Boolean(agents.data)).blocking;
  const workflowsFailure = usePolledReadFailure(workflows, "workflows", Boolean(workflows.data)).blocking;
  const showWorkflowIndex = tab === "workflows" && studioResourceId === null;
  const workflowUsage = useQuery({
    queryKey: ["studio-workflow-usage"],
    queryFn: api.studioWorkflowUsage,
    enabled: showWorkflowIndex,
  });
  const [newWorkflowOpen, setNewWorkflowOpen] = useState(false);
  const workspaces = useQuery({ queryKey: ["workspaces"], queryFn: api.workspaces });

  const onSkills = tab === "skills";
  const skills = useQuery({
    queryKey: ["studio-skills"],
    queryFn: api.studioSkills,
    enabled: onSkills,
    meta: { suppressErrorToast: true },
  });
  const skillUsage = useQuery({
    queryKey: ["studio-skill-usage"],
    queryFn: api.studioSkillUsage,
    enabled: onSkills,
    meta: { suppressErrorToast: true },
  });
  const skill = onSkills && resourceSlug ? skills.data?.find((item) => item.slug === resourceSlug) : undefined;

  // Inherit the app-wide active workspace so Gate Studio opens on the workspace
  // the user is already working in, not the first in the list.
  // "all" has no single active workspace, so fall back to the first one.
  const activeWorkspace = useUiStore((s) => s.workspace);
  const activeWorkspaceSlug =
    activeWorkspace && activeWorkspace !== "all" ? activeWorkspace : workspaces.data?.[0]?.slug;

  // A slug that names nothing (deleted, mistyped) returns to the index.
  useEffect(() => {
    if (tab === "agents" && resourceSlug && agents.data && !agents.data.some((a) => a.slug === resourceSlug)) {
      navigateToStudio("agents", true);
    }
  }, [tab, resourceSlug, agents.data]);
  useEffect(() => {
    if (
      tab === "workflows" &&
      resourceSlug &&
      workflows.data &&
      !workflows.data.some((w) => w.slug === resourceSlug)
    ) {
      navigateToStudio("workflows", true);
    }
  }, [tab, resourceSlug, workflows.data]);
  useEffect(() => {
    if (onSkills && studioResourceId && skills.data && !skill) navigateToStudio("skills", true);
  }, [onSkills, studioResourceId, skills.data, skill]);

  const body = () => {
    if (tab === "gates") {
      return (
        <GateStudioPanel
          workspaces={workspaces.data ?? []}
          workspacesLoading={workspaces.isLoading}
          workspacesError={workspaces.isError ? workspaces.error : null}
          onRetryWorkspaces={() => workspaces.refetch()}
          activeWorkspaceSlug={activeWorkspaceSlug}
        />
      );
    }
    if (onSkills) {
      // The index also draws an editor's loading and failure: both are the list's.
      return skill ? (
        <SkillEditor key={skill.slug} skill={skill} usage={skillUsage} />
      ) : (
        <SkillIndex skills={skills} usage={skillUsage} />
      );
    }
    if (showAgentIndex) {
      return (
        <AgentIndex
          agents={agents}
          stats={agentRunStats}
          ruleBreaks={agentRuleBreaks}
          onNewAgent={() => setNewAgentOpen(true)}
          newAgentOpen={newAgentOpen}
        />
      );
    }
    if (showWorkflowIndex) {
      return (
        <WorkflowIndex
          workflows={workflows}
          usage={workflowUsage}
          onNewWorkflow={() => setNewWorkflowOpen(true)}
          newWorkflowOpen={newWorkflowOpen}
        />
      );
    }
    // An editor needs both lists: an agent's delete refusal names workflows,
    // and a workflow's stages name agents.
    if (agentsFailure) return <IndexLoadError what="Agents" error={agentsFailure.error} query={agents} />;
    if (workflowsFailure) return <IndexLoadError what="Workflows" error={workflowsFailure.error} query={workflows} />;
    if (!agents.data || !workflows.data) return <PaneSkeleton variant="block" label="Loading…" />;
    return tab === "agents" ? (
      <AgentEditor slug={resourceSlug} agents={agents.data} workflows={workflows.data} />
    ) : (
      <WorkflowEditor slug={resourceSlug} workflows={workflows.data} agents={agents.data} />
    );
  };

  return (
    <div className="screen-view">
      <PageTopbar title={SECTIONS.find(([section]) => section === tab)?.[2] ?? "Studio"} />

      <div className="studio-subtabs" role="tablist" aria-label="Studio sections">
        {SECTIONS.map(([section, label]) => (
          <NavLink
            key={section}
            to={studioPath(section)}
            role="tab"
            aria-selected={tab === section}
            className={`studio-subtab${tab === section ? " active" : ""}`}
          >
            {label}
          </NavLink>
        ))}
      </div>

      <div className="studio-body">{body()}</div>
      <NewAgentDialog
        open={newAgentOpen}
        onClose={() => setNewAgentOpen(false)}
        onCreated={(slug) => {
          setNewAgentOpen(false);
          navigateToStudioAgent(slug);
        }}
      />
      <NewWorkflowDialog
        open={newWorkflowOpen}
        onClose={() => setNewWorkflowOpen(false)}
        onCreated={(slug) => {
          setNewWorkflowOpen(false);
          navigateToStudioWorkflow(slug);
        }}
        workflows={workflows.data ?? []}
      />
    </div>
  );
}
