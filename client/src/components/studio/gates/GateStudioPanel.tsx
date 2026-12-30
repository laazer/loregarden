import { useQuery } from "@tanstack/react-query";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent,
  type ReactElement,
  type ReactNode,
} from "react";
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from "react-router-dom";

import { api } from "../../../api/client";
import type { OrchestrationProfileView } from "../../../api/gateTypes";
import type { StudioAgent, StudioWorkflow, WorkflowUsageStats, WorkspaceSummary } from "../../../api/types";
import {
  gateStudioPath,
  gateStudioTargetFromPath,
  type GateStudioTarget,
} from "../../../lib/appNavigation";
import { useHeldFailure } from "../../../hooks/useHeldFailure";
import { scrollIntoScroller } from "../../../lib/scrollWithin";
import { describeError, endSentence, errorStatus } from "../../../state/toastStore";
import { Button } from "../../ui/Button";
import { PaneSkeleton } from "../../ui/PaneSkeleton";
import { RecordTag, StudioEditorShell, type EditorTab } from "../StudioEditorShell";
import type { IndexQuery } from "../StudioIndex";
import { StudioWorkspacePicker } from "../StudioWorkspacePicker";
import { WorkspaceGatesPanel } from "../WorkspaceGatesPanel";
import "../WorkspaceGatesPanel.css";
import "./GateStudio.css";
import { GateControlDetail } from "./GateControlDetail";
import { GateStudioIndex } from "./GateStudioIndex";
import { WorkflowGatesView } from "./WorkflowGatesView";
import { GATE_CONTROL_COPY } from "./gateControlKinds";
import {
  collectWorkflowControls,
  collectWorkspaceControls,
  findGateControl,
  runsHere,
  type GateControl,
} from "./gateControlModel";
import { Gone, LoadFailed, NothingYet } from "../../garden/GardenState";

type LinkFn = (next: GateStudioTarget, label: string, extra?: { inline?: boolean }) => ReactElement;

interface ProfileState {
  data: OrchestrationProfileView | undefined;
  isLoading: boolean;
  isError: boolean;
  error: unknown;
  /** The alert's own control: re-read the profile without reloading the browser. */
  refetch: () => Promise<unknown>;
  isFetching: boolean;
}

/**
 * Gate Studio: what can stop or redirect a handoff in a workspace and its
 * workflows, where each is configured, and what it does (lg-gate-studio-863).
 *
 * Selection lives in the URL, so a deep link renders what a click would. The
 * transition-command editor (#426) is the workspace-wide view and the detail of
 * every transition-command control. While it holds unsaved edits, following a
 * link here asks first, and leaving the page raises the browser's own prompt.
 * Back/forward cannot be intercepted: the app uses BrowserRouter, which has no
 * navigation blocker.
 */
export function GateStudioPanel({
  workspaces,
  workspacesLoading,
  workspacesError,
  onRetryWorkspaces,
  activeWorkspaceSlug,
}: {
  workspaces: WorkspaceSummary[];
  workspacesLoading: boolean;
  /** A failed workspace list is not an empty one: said, with a retry. */
  workspacesError: unknown;
  onRetryWorkspaces: () => Promise<unknown>;
  /** The app-wide workspace, where a bare /studio/gates opens. */
  activeWorkspaceSlug?: string;
}) {
  const location = useLocation();
  const navigate = useNavigate();
  const target = gateStudioTargetFromPath(location.pathname);
  const [dirty, setDirty] = useState(false);
  const [pending, setPending] = useState<GateStudioTarget | null>(null);
  const banner = useRef<HTMLDivElement>(null);
  const keepEditing = useRef<HTMLButtonElement>(null);

  // The banner renders above the editor, which is usually scrolled past by the
  // time an edit is made; bring it into view and onto the keyboard, or the
  // blocked click looks like a link that does nothing.
  useEffect(() => {
    if (!pending) return;
    // Within the panel only — see `scrollWithin` for what `scrollIntoView` did to the app frame.
    if (banner.current) scrollIntoScroller(banner.current, "start");
    keepEditing.current?.focus({ preventScroll: true });
  }, [pending]);

  const workspace = workspaces.find((ws) => ws.slug === target.workspaceSlug) ?? null;
  const profile = useQuery({
    queryKey: ["orchestration-profile", target.workspaceSlug],
    queryFn: () => api.orchestrationProfile(target.workspaceSlug ?? ""),
    enabled: Boolean(workspace),
  });
  const workflows = useQuery({ queryKey: ["studio-workflows"], queryFn: api.studioWorkflows });
  const agents = useQuery({ queryKey: ["studio-agents"], queryFn: api.studioAgents });
  const agentsFailure = useHeldFailure(agents, "studio-agents");
  const usage = useQuery({ queryKey: ["studio-workflow-usage"], queryFn: api.studioWorkflowUsage });

  useEffect(() => {
    if (!dirty) return undefined;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const guard = useCallback(
    (next: GateStudioTarget, event: MouseEvent) => {
      if (!dirty) return;
      event.preventDefault();
      setPending(next);
    },
    [dirty],
  );

  const pickWorkspace = (workspaceSlug: string) => {
    const next: GateStudioTarget = { workspaceSlug, workflowSlug: null, controlId: null };
    // The same ask-first as a link: unsaved edits belong to the workspace being left.
    if (dirty) setPending(next);
    else navigate(gateStudioPath(next));
  };

  const sortedWorkflows = useMemo(() => {
    const list = workflows.data ?? [];
    if (!workspace) return list;
    return [...list].sort((a, b) => Number(runsHere(b, workspace)) - Number(runsHere(a, workspace)));
  }, [workflows.data, workspace]);
  const workflow = sortedWorkflows.find((wf) => wf.slug === target.workflowSlug) ?? null;

  const workspaceControls = useMemo(
    () => collectWorkspaceControls(workspace, profile.data ?? null),
    [workspace, profile.data],
  );
  const workflowControls = useMemo(
    () =>
      collectWorkflowControls({
        workspace,
        profile: profile.data ?? null,
        workflow,
        agents: agents.data ?? null,
      }),
    [workspace, profile.data, workflow, agents.data],
  );

  if (!target.workspaceSlug && workspaces.length > 0) {
    const opening = workspaces.find((ws) => ws.slug === activeWorkspaceSlug) ?? workspaces[0];
    return <Navigate replace to={gateStudioPath({ ...target, workspaceSlug: opening.slug })} />;
  }

  const link: LinkFn = (next, label, extra) => (
    <Link
      to={gateStudioPath(next)}
      className={`gate-studio-link${extra?.inline ? " gate-studio-link--inline" : ""}`}
      onClick={(event) => guard(next, event)}
    >
      {label}
    </Link>
  );

  return (
    <div className="gate-studio-page">
      {pending && (
        <div ref={banner} className="gate-banner" role="alert">
          <span>You have unsaved gate changes for {target.workspaceSlug}. Leave and discard them?</span>
          <div className="gate-banner-actions">
            <Button ref={keepEditing} variant="secondary" onClick={() => setPending(null)}>
              Keep editing
            </Button>
            <Button
              variant="secondary"
              className="gate-btn-danger"
              onClick={() => {
                setDirty(false);
                setPending(null);
                navigate(gateStudioPath(pending));
              }}
            >
              Discard and leave
            </Button>
          </div>
        </div>
      )}
      <GateStudioMain
        target={target}
        workspace={workspace}
        workspaces={workspaces}
        workspacesLoading={workspacesLoading}
        workspacesError={workspacesError}
        onRetryWorkspaces={onRetryWorkspaces}
        onPickWorkspace={pickWorkspace}
        profile={profile}
        workflow={workflow}
        workflowsQuery={workflows}
        usage={usage}
        workspaceControls={workspaceControls}
        workflowControls={workflowControls}
        workflows={sortedWorkflows}
        agents={agents.data}
        agentsLoading={agents.isLoading}
        agentsError={agentsFailure?.error ?? null}
        onRetryAgents={agents.refetch}
        dirty={dirty}
        onDirtyChange={setDirty}
        guard={guard}
        link={link}
      />
    </div>
  );
}

function GateStudioMain({
  target,
  workspace,
  workspaces,
  workspacesLoading,
  workspacesError,
  onRetryWorkspaces,
  onPickWorkspace,
  profile,
  workflow,
  workflowsQuery,
  usage,
  workspaceControls,
  workflowControls,
  workflows,
  agents,
  agentsLoading,
  agentsError,
  onRetryAgents,
  dirty,
  onDirtyChange,
  guard,
  link,
}: {
  target: GateStudioTarget;
  workspace: WorkspaceSummary | null;
  workspaces: WorkspaceSummary[];
  workspacesLoading: boolean;
  workspacesError: unknown;
  onRetryWorkspaces: () => Promise<unknown>;
  onPickWorkspace: (slug: string) => void;
  profile: ProfileState;
  workflow: StudioWorkflow | null;
  workflowsQuery: IndexQuery<StudioWorkflow[]>;
  usage: IndexQuery<WorkflowUsageStats[]>;
  workspaceControls: GateControl[];
  workflowControls: GateControl[];
  workflows: StudioWorkflow[];
  agents: StudioAgent[] | undefined;
  agentsLoading: boolean;
  agentsError: unknown;
  onRetryAgents: () => Promise<unknown>;
  dirty: boolean;
  onDirtyChange: (dirty: boolean) => void;
  guard: (next: GateStudioTarget, event: MouseEvent) => void;
  link: LinkFn;
}) {
  const [params, setParams] = useSearchParams();
  const workflowsLoading = workflowsQuery.isPending;
  // react-query resets a query that failed with no data to pending/fetching on
  // `refetch()` and clears `error`, so a branch guarded on `profile.isError`
  // alone unmounts the moment the operator presses the alert's own retry — and
  // this panel has no loading branch, so they would be dropped back onto
  // `collectWorkspaceControls(workspace, undefined)`: the plausible,
  // complete-looking empty gate list lg-milestone-that-1215 removed.
  // `useHeldFailure` is that hold, keyed to the subject this query's key varies
  // on — the profile key is ["orchestration-profile", slug], so the subject is
  // the workspace slug, and an unkeyed hold would render the previous
  // workspace's file, and its permission claim, under the new workspace's name.
  const failure = useHeldFailure(profile, target.workspaceSlug);
  const indexTarget: GateStudioTarget = { workspaceSlug: target.workspaceSlug, workflowSlug: null, controlId: null };
  const shell = (props: {
    back: GateStudioTarget;
    backLabel: string;
    title: string;
    slug?: string;
    tags?: ReactNode;
    summary?: ReactNode;
    tabs: EditorTab<string>[];
    activeTab: string;
    onTab?: (tab: string) => void;
    children: ReactNode;
  }) => (
    <StudioEditorShell
      backTo={gateStudioPath(props.back)}
      backLabel={props.backLabel}
      onBack={(event) => guard(props.back, event)}
      title={props.title}
      slug={props.slug}
      tags={
        <>
          {props.tags}
          {dirty ? <RecordTag tone="warn">unsaved changes</RecordTag> : null}
        </>
      }
      summary={props.summary}
      tabs={props.tabs}
      activeTab={props.activeTab}
      onTab={props.onTab ?? (() => {})}
    >
      {props.children}
    </StudioEditorShell>
  );

  if (workspacesLoading) return <p className="studio-preview-hint">Loading workspaces…</p>;
  if (workspacesError) {
    return (
      <LoadFailed what="Workspaces" error={workspacesError} onRetry={onRetryWorkspaces} />
    );
  }
  if (!target.workspaceSlug) {
    return <NothingYet title="No workspaces yet" action={null} />;
  }
  if (!workspace) {
    return (
      <Gone
        title={`No workspace is named ${target.workspaceSlug}`}
        wayBack={link({ workspaceSlug: workspaces[0]?.slug ?? null, workflowSlug: null, controlId: null }, "Open Gates")}
      />
    );
  }
  const onIndex = !target.workflowSlug && !target.workspaceWide && !target.controlId;
  const withPicker = (node: ReactNode) =>
    onIndex ? (
      <>
        <div className="gate-index-picker">
          <StudioWorkspacePicker workspaces={workspaces} value={workspace.slug} onChange={onPickWorkspace} />
        </div>
        {node}
      </>
    ) : (
      node
    );
  if (failure && errorStatus(failure.error) === 403) {
    return withPicker(
      <div className="gate-load-error" role="alert">
        <p>You don't have permission to read the gate settings for {workspace.slug}.</p>
      </div>,
    );
  }
  // Every other way the profile read can fail, and the one this panel causes
  // itself: it is the surface that writes these files, so a half-written or
  // hand-edited one comes back here as a 400 naming the file (
  // lg-milestone-that-1215 AC13). Until now only the 403 was handled and
  // everything else fell through to `collectWorkspaceControls(workspace, null)`,
  // which renders a plausible, complete-looking gate list for settings nobody
  // could read — so the operator arriving with "why are my gates not what I
  // set?" was shown an empty list, the one answer that stops them finding out.
  // After the 403 branch, not before it: a general branch in front would tell
  // them to go and fix a file they are not allowed to read.
  // Only a 400 names a file for the operator to fix, so only it prints the
  // server's own words; any other failure is the shared one, with those words
  // behind a button. The status decides, never the message text: on this route
  // a 400 is the only failure that resolved a path (`ProfileUnreadableError`),
  // and a transport failure is not an ApiError at all.
  if (failure && errorStatus(failure.error) !== 400) {
    return withPicker(
      <LoadFailed what={`Gate settings for ${workspace.slug}`} error={failure.error} onRetry={profile.refetch} />,
    );
  }
  if (failure) {
    // Three blocks, not one spliced line: the detail is the server's own text,
    // 4-7 lines of it for a pydantic ValidationError, and it carries no
    // terminator of its own (the server builds one line by design) — hence
    // `endSentence`. "loaded", not "read", because the 400 detail owns the
    // words "could not be read as an orchestration profile" and the lead must
    // not say them again two words ahead of it.
    const detail = endSentence(describeError(failure.error, "the request failed"));
    return withPicker(
      <div className="gate-load-error gate-load-error-stacked" role="alert">
        <p>Gate settings for {workspace.slug} could not be loaded.</p>
        {detail ? <p className="gate-load-error-detail">{detail}</p> : null}
        <p>Fix that file, then try again.</p>
        <Button variant="secondary" onClick={() => profile.refetch()} disabled={profile.isFetching}>
          {profile.isFetching ? "Trying again…" : "Try again"}
        </Button>
      </div>,
    );
  }
  if (target.workflowSlug && !workflow) {
    return workflowsLoading ? (
      <p className="studio-preview-hint">Loading workflow {target.workflowSlug}…</p>
    ) : (
      <Gone title={`${workspace.slug} has no workflow named ${target.workflowSlug}`} wayBack={link(indexTarget, "Back to Gates")} />
    );
  }

  if (target.controlId) {
    const scope: GateStudioTarget = target.workflowSlug
      ? { ...indexTarget, workflowSlug: target.workflowSlug }
      : { ...indexTarget, workspaceWide: true };
    const controls = target.workflowSlug ? workflowControls : workspaceControls;
    // An old deep link to one control: the detail card already titles itself,
    // so it gets a back link rather than a second record header.
    return (
      // The index's frame: it pads and scrolls, so the detail does not need a scroller of its own.
      <div className="studio-index">
        {link(scope, `← ${target.workflowSlug ? workflow?.name || target.workflowSlug : "Workspace-wide commands"}`)}
        <ControlView
          target={target}
          workspace={workspace}
          profile={profile}
          controls={controls}
          onDirtyChange={onDirtyChange}
          link={link}
        />
      </div>
    );
  }

  if (!target.workflowSlug && !target.workspaceWide) {
    if (!profile.data) return <PaneSkeleton variant="list" label={`Loading gate settings for ${workspace.slug}…`} />;
    return (
      <GateStudioIndex
        workspace={workspace}
        workspaces={workspaces}
        onWorkspace={onPickWorkspace}
        profile={profile.data}
        workflows={workflowsQuery}
        usage={usage}
      />
    );
  }

  if (!target.workflowSlug) {
    return shell({
      back: indexTarget,
      backLabel: "Gates",
      title: "Workspace-wide commands",
      slug: workspace.slug,
      summary: GATE_CONTROL_COPY.workspace_transition_command.explanation,
      tabs: [{ id: "commands", label: "Commands" }],
      activeTab: "commands",
      children: <WorkspaceGatesPanel workspaceSlug={workspace.slug} onDirtyChange={onDirtyChange} />,
    });
  }

  if (!workflow) return null;
  if (!profile.data) {
    return <p className="studio-preview-hint">Loading gate settings for {workspace.slug}…</p>;
  }
  const view = params.get("view") === "pipeline" ? "pipeline" : "matrix";
  return shell({
    back: indexTarget,
    backLabel: "Gates",
    title: workflow.name || workflow.slug,
    slug: workflow.published_template_slug || workflow.slug,
    tags: (
      <>
        {runsHere(workflow, workspace) ? <RecordTag>runs in {workspace.slug}</RecordTag> : null}
        {workflow.built_in || workflow.read_only ? <RecordTag>built-in</RecordTag> : null}
      </>
    ),
    summary: `${workflow.stages.length} stages`,
    tabs: [
      { id: "matrix", label: "Matrix" },
      { id: "pipeline", label: "Pipeline" },
    ],
    activeTab: view,
    onTab: (tab) => {
      const next = new URLSearchParams(params);
      next.set("view", tab);
      next.delete("stage");
      setParams(next, { replace: true });
    },
    children: (
    <>
      {agentsError ? (
        <LoadFailed line what="The agents’ own checks" error={agentsError} onRetry={onRetryAgents} />
      ) : null}
      <WorkflowGatesView
        key={`${workspace.slug}/${workflow.slug}`}
        workspace={workspace}
        profile={profile.data}
        workflow={workflow}
        workflows={workflows}
        agents={agents}
        agentsLoading={agentsLoading}
        workspaceLink={(label) => link({ ...indexTarget, workspaceWide: true }, label, { inline: true })}
        onDirtyChange={onDirtyChange}
      />
    </>
    ),
  });
}

function ControlView({
  target,
  workspace,
  profile,
  controls,
  onDirtyChange,
  link,
}: {
  target: GateStudioTarget;
  workspace: WorkspaceSummary;
  profile: ProfileState;
  controls: GateControl[];
  onDirtyChange: (dirty: boolean) => void;
  link: LinkFn;
}) {
  if (!target.workflowSlug && profile.isLoading) {
    return <p className="studio-preview-hint">Loading gate settings for {workspace.slug}…</p>;
  }
  const control = target.controlId ? findGateControl(controls, target.controlId) : null;
  if (!control) {
    return (
      <div className="gate-load-error" role="alert">
        <p>
          Nothing named {target.controlId} in{" "}
          {target.workflowSlug ?? `the workspace-wide controls of ${workspace.slug}`} — it may have
          been removed.
        </p>
        {link(
          { workspaceSlug: workspace.slug, workflowSlug: target.workflowSlug, controlId: null, workspaceWide: !target.workflowSlug },
          "Back to the list",
        )}
      </div>
    );
  }
  if (control.kind === "workspace_transition_command") {
    return (
      <>
        <GateControlDetail control={control} workflowSlug={null} />
        <WorkspaceGatesPanel workspaceSlug={workspace.slug} onDirtyChange={onDirtyChange} />
      </>
    );
  }
  return <GateControlDetail control={control} workflowSlug={target.workflowSlug} />;
}
