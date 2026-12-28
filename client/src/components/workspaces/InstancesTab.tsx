import { useQuery } from "@tanstack/react-query";
import { useId, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { localInstancesApi } from "../../api/localInstancesApi";
import type { LocalInstance, LocalInstanceState } from "../../api/localInstancesTypes";
import { useLocalInstances, WORKSPACE_TEMPLATES_KEY } from "../../hooks/useLocalInstances";
import { workspacesPath } from "../../lib/appNavigation";
import { LocalInstanceLaunchForm } from "../LocalInstanceLaunchForm";
import { LocalInstanceRow } from "../LocalInstanceRow";
import { Button } from "../ui/Button";
import { Select } from "../ui/Select";

const ALL = "";
const STATES: LocalInstanceState[] = ["starting", "ready", "stalled", "exited"];

function groupByProject(rows: LocalInstance[]): [string, LocalInstance[]][] {
  const byProject = new Map<string, LocalInstance[]>();
  for (const instance of rows) byProject.set(instance.project, [...(byProject.get(instance.project) ?? []), instance]);
  return [...byProject.entries()].sort(([a], [b]) => a.localeCompare(b));
}

/**
 * What is running, across every workspace, and launching more.
 *
 * Answers "what is up on this machine, and is it healthy?" — each row links to
 * the instance and stops it; the launch form starts another from a workspace's
 * templates, which are defined on the Workspaces tab. Exited ones fold away:
 * they are records with a log, and outnumbered what was running 16 to 2.
 */
export function InstancesTab() {
  const workspaceFilterId = useId();
  const stateFilterId = useId();
  const [workspace, setWorkspace] = useState(ALL);
  const [state, setState] = useState<LocalInstanceState | typeof ALL>(ALL);
  const { instances, templates, launch, stop, stopping, targetName } = useLocalInstances(true);
  const workspaces = useQuery({
    queryKey: WORKSPACE_TEMPLATES_KEY,
    queryFn: localInstancesApi.workspaceTemplates,
  });

  const shown = useMemo(
    () =>
      (instances.data?.instances ?? []).filter(
        (i) => (workspace === ALL || i.project === workspace) && (state === ALL || i.state === state),
      ),
    [instances.data, workspace, state],
  );
  const live = useMemo(() => shown.filter((i) => i.state !== "exited"), [shown]);
  const exited = useMemo(() => shown.filter((i) => i.state === "exited"), [shown]);
  const [exitedOpen, setExitedOpen] = useState(false);
  const dismissable = exited.filter((i) => i.managed);
  const dismissing = dismissable.some((i) => stopping.has(i.id));
  const dismissAll = () => {
    const question =
      `Dismiss ${dismissable.length} exited instances? This deletes their logs and their own copies of the ` +
      "database, and cannot be undone. Nothing running is touched.";
    if (!window.confirm(question)) return;
    dismissable.forEach(stop);
  };

  const selected = workspaces.data?.find((w) => w.slug === workspace);
  const launchable = (templates.data ?? []).filter((t) => workspace === ALL || t.name.startsWith(`${workspace}/`));
  const total = instances.data?.instances.length ?? 0;
  const running = (instances.data?.instances ?? []).filter((i) => i.state !== "exited").length;
  const list = (rows: LocalInstance[]) =>
    groupByProject(rows).map(([project, members]) => (
      <div key={project} className="instances-group">
        <h3>{project}</h3>
        <ul className="local-instances-list">
          {members.map((instance) => (
            <LocalInstanceRow
              key={instance.id}
              instance={instance}
              targetName={targetName(instance)}
              stopping={stopping.has(instance.id)}
              onStop={stop}
            />
          ))}
        </ul>
      </div>
    ));

  return (
    <div className="instances-top">
      <section className="instances-running" aria-labelledby="instances-running-title" aria-busy={instances.isPending}>
        <header className="instances-running-head">
          <h2 id="instances-running-title">
            Running <span className="instances-count">{running}</span>
          </h2>
          <div className="instances-filters">
            <label className="visually-hidden" htmlFor={workspaceFilterId}>
              Workspace
            </label>
            <Select id={workspaceFilterId} className="input" value={workspace} onChange={(e) => setWorkspace(e.target.value)}>
              <option value={ALL}>All workspaces</option>
              {(workspaces.data ?? []).map((w) => (
                <option key={w.slug} value={w.slug}>
                  {w.name}
                </option>
              ))}
            </Select>
            <label className="visually-hidden" htmlFor={stateFilterId}>
              State
            </label>
            <Select
              id={stateFilterId}
              className="input"
              value={state}
              onChange={(e) => setState(e.target.value as LocalInstanceState | typeof ALL)}
            >
              <option value={ALL}>Any state</option>
              {STATES.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </Select>
          </div>
        </header>
        {instances.error && (
          <p className="instances-error" role="alert">
            Could not load instances: {instances.error.message}
            {instances.data ? " — showing the last list that loaded." : ""}
          </p>
        )}
        {instances.data?.unreadable.map((bad) => (
          <p key={bad.path} className="instances-error">
            Unreadable registry record {bad.path}: {bad.error}
          </p>
        ))}
        {instances.isPending && !instances.error ? (
          <div className="local-instances-list" aria-label="Loading instances">
            <div className="local-instances-skeleton" />
            <div className="local-instances-skeleton" />
          </div>
        ) : live.length === 0 && instances.data ? (
          <p className="modal-hint">
            {total === 0 || (exited.length > 0 && state === ALL)
              ? "Nothing is running. Main servers appear once started with `task server`; launch anything else with “Launch an instance”."
              : exited.length > 0
                ? "Only exited instances match, below."
                : "No instance matches these filters."}
          </p>
        ) : (
          list(live)
        )}
        {exited.length > 0 && (
          <details
            className="workspaces-archived"
            open={exitedOpen || state === "exited"}
            onToggle={(event) => setExitedOpen(event.currentTarget.open)}
          >
            <summary>
              Exited <span className="instances-count">{exited.length}</span>
            </summary>
            {dismissable.length > 1 && (
              <Button variant="secondary" compact disabled={dismissing} aria-busy={dismissing} onClick={dismissAll}>
                {dismissing ? "Dismissing…" : `Dismiss all ${dismissable.length}`}
              </Button>
            )}
            {list(exited)}
          </details>
        )}
      </section>

      <section className="instances-launch" aria-labelledby="instances-launch-title">
        <h2 id="instances-launch-title">Launch an instance</h2>
        {templates.error ? (
          <p className="instances-error" role="alert">
            Could not load templates: {templates.error.message}
          </p>
        ) : !templates.data ? (
          <div className="local-instances-skeleton" aria-label="Loading templates" />
        ) : launchable.length === 0 ? (
          <p className="modal-hint">
            {workspace === ALL ? "No workspace has" : `${selected?.name ?? workspace} has`} a launchable template yet.{" "}
            <Link to={workspacesPath("workspaces")}>Add one on the Workspaces tab.</Link>
          </p>
        ) : (
          <LocalInstanceLaunchForm
            key={workspace}
            templates={launchable}
            launching={launch.isPending}
            onLaunch={(body) => launch.mutate(body)}
          />
        )}
      </section>
    </div>
  );
}
