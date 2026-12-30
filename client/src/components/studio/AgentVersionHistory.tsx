/**
 * How an agent's prompt came to say what it says. Its versions are a vine, oldest first:
 * a leaf where the prompt changed, a bud where only settings did. Pick one to read why it
 * was saved and what it changed, or to put it back.
 *
 * Startup saves a version each time it offers new MCP tools, four in every five versions
 * on the live install, so those fold under one line.
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { api, type StudioAgent, type StudioAgentVersion } from "../../api/client";
import { useHeldFailure } from "../../hooks/useHeldFailure";
import { addedTools, changedSettings, versionDay, versionReason } from "../../lib/agentVersions";
import { LoadFailed, NothingYet } from "../garden/GardenState";
import { Button } from "../ui/Button";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { VineRowNode } from "../vine/VineRow";
import { AgentPromptReplaceDialog } from "./AgentPromptReplaceDialog";
import { PromptDiffView } from "./PromptDiffView";
import { refreshAgent, updatesEffect } from "./roleFile";
import "./AgentVersionHistory.css";

function useVersion(slug: string, version: number | null) {
  return useQuery({
    // The failure is drawn where the text would be.
    meta: { suppressErrorToast: true },
    queryKey: ["studio-agent-version", slug, version],
    queryFn: () => api.studioAgentVersion(slug, version!),
    enabled: version !== null,
    // A saved version never changes.
    staleTime: Infinity,
  });
}

function Vine({
  versions,
  picked,
  onPick,
}: {
  /** Oldest first. */
  versions: StudioAgentVersion[];
  picked: number;
  onPick: (version: number) => void;
}) {
  const row = useRef<HTMLDivElement>(null);
  // The newest end is the one a reader wants, and a long vine opens at its oldest.
  useEffect(() => {
    if (row.current) row.current.scrollLeft = row.current.scrollWidth;
  }, [versions.length]);
  return (
    <div ref={row} className="version-vine" role="group" aria-label="Versions, oldest first">
      {versions.map((version, index) => (
        <Button
          variant="plain"
          key={version.version}
          className="version-vine-item"
          aria-pressed={version.version === picked}
          onClick={() => onPick(version.version)}
        >
          <span className="version-vine-art" aria-hidden>
            <VineRowNode index={index} mark={version.change === "settings" ? "bud-closed" : "leaf"} first={index === 0} />
          </span>
          <span className="version-vine-number">v{version.version}</span>
          <span className="version-vine-day">{versionDay(version)}</span>
          {version.change === "settings" ? (
            <span className="version-vine-day">settings</span>
          ) : version.by_person ? (
            <span className="version-vine-hand">by hand</span>
          ) : null}
        </Button>
      ))}
    </div>
  );
}

function PickedText({ slug, version, full }: { slug: string; version: StudioAgentVersion; full: boolean }) {
  const detail = useVersion(slug, version.version);
  const failure = useHeldFailure(detail, `${slug}/${version.version}`);
  const name = `v${version.version}`;
  if (!detail.data) {
    return failure ? (
      <LoadFailed line what={`Role text for ${name}`} error={failure.error} onRetry={detail.refetch} />
    ) : (
      <p className="studio-version-note">Loading the role text…</p>
    );
  }
  const { prompt, prompt_before: before } = detail.data;
  if (prompt == null) return <p className="studio-version-note">{name} was saved without its role text.</p>;
  if (full || version.change === "first") {
    return (
      <pre
        className="studio-version-body scroll-focus-ring"
        role="group"
        aria-label={`Role text for ${name}`}
        tabIndex={0}
      >
        {prompt}
      </pre>
    );
  }
  if (version.change !== "prompt" || before == null) return null;
  return (
    <PromptDiffView
      label={`What ${name} changed`}
      before={before}
      after={prompt}
      beforeLabel="Before"
      afterLabel={name}
    />
  );
}

interface Props {
  agent: StudioAgent;
  /** The editor holds edits a restore would drop. */
  dirty: boolean;
}

function RestoreDialog({
  agent,
  dirty,
  version,
  open,
  onClose,
}: Props & { version: number | null; open: boolean; onClose: () => void }) {
  const client = useQueryClient();
  const detail = useVersion(agent.slug, open ? version : null);
  const file = useQuery({
    meta: { suppressErrorToast: true },
    queryKey: ["studio-agent-role-file", agent.slug],
    queryFn: () => api.studioAgentRoleFile(agent.slug),
    enabled: open && agent.built_in,
  });
  const prompt = detail.data?.prompt;
  const known = prompt != null && !file.isPending;
  return (
    <AgentPromptReplaceDialog
      open={open}
      agent={agent}
      title={`Restore v${version}?`}
      confirmLabel={`Restore v${version}`}
      dirty={dirty}
      consequences={[
        `Its prompt, settings and tools go back to v${version}, saved as a new version.`,
        known ? updatesEffect(agent, prompt, file.data?.file_text) : null,
      ]}
      replace={() => api.restoreStudioAgentVersion(agent.slug, version!)}
      onDone={() => {
        onClose();
        void refreshAgent(client, agent.slug);
      }}
      onClose={onClose}
    />
  );
}

function Versions({ agent, dirty, versions }: Props & { versions: StudioAgentVersion[] }) {
  const [chosen, setChosen] = useState<number | null>(null);
  const [full, setFull] = useState(false);
  // The version stays named while the dialog plays its close.
  const [restoring, setRestoring] = useState<{ version: number | null; open: boolean }>({ version: null, open: false });

  const head = agent.version ?? versions[0].version;
  const automatic = versions.filter((version) => version.change === "tools");
  const grown = versions.filter((version) => version.change !== "tools").reverse();
  const picked =
    grown.find((version) => version.version === chosen) ??
    grown.findLast((version) => version.change === "prompt") ??
    grown.at(-1);
  const restore = (version: number) =>
    version === head ? (
      <span className="studio-record-tag">current</span>
    ) : (
      <Button
        variant="secondary"
        compact
        aria-haspopup="dialog"
        aria-expanded={restoring.open && restoring.version === version}
        aria-label={`Restore v${version}`}
        onClick={() => setRestoring({ version, open: true })}
      >
        Restore
      </Button>
    );

  return (
    <>
      {picked ? (
        <>
          <Vine
            versions={grown}
            picked={picked.version}
            onPick={(version) => {
              setChosen(version);
              setFull(false);
            }}
          />
          <div className="version-picked">
            <div className="version-picked-head">
              <strong>v{picked.version}</strong>
              <span className="version-picked-reason">
                {versionReason(picked)}
                {picked.change === "prompt" && picked.changed_settings.length ? (
                  <span className="studio-record-muted"> {changedSettings(picked)}</span>
                ) : null}
              </span>
              <span className="version-picked-actions">
                {picked.change === "first" ? null : (
                  <Button variant="secondary" compact aria-pressed={full} onClick={() => setFull((value) => !value)}>
                    Full text
                  </Button>
                )}
                {restore(picked.version)}
              </span>
            </div>
            <PickedText slug={agent.slug} version={picked} full={full} />
          </div>
        </>
      ) : null}
      {automatic.length ? (
        <details className="version-automatic">
          <summary>
            {automatic.length} automatic tool update{automatic.length === 1 ? "" : "s"}
            {automatic[0].version === head ? `, up to v${head}, the current version` : ""}
          </summary>
          <ul className="version-automatic-list">
            {automatic.map((version) => (
              <li key={version.version}>
                <strong>v{version.version}</strong>
                <span className="version-picked-reason">{addedTools(version)}</span>
                {restore(version.version)}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      <RestoreDialog
        agent={agent}
        dirty={dirty}
        version={restoring.version}
        open={restoring.open}
        onClose={() => setRestoring((value) => ({ ...value, open: false }))}
      />
    </>
  );
}

export function AgentVersionHistory({ agent, dirty }: Props) {
  const versions = useQuery({
    // The failure is drawn where the rows would be, so a toast would say it twice.
    meta: { suppressErrorToast: true },
    queryKey: ["studio-agent-versions", agent.slug],
    queryFn: () => api.studioAgentVersions(agent.slug),
  });
  const failure = useHeldFailure(versions, agent.slug);
  return (
    <section className="studio-record-section" aria-labelledby="agent-version-history">
      <h3 id="agent-version-history" className="studio-record-section-title">
        Version history
      </h3>
      {versions.data ? (
        versions.data.length ? (
          <Versions key={agent.slug} agent={agent} dirty={dirty} versions={versions.data} />
        ) : (
          <NothingYet line title="No versions yet. Saving an edit makes the first." action={null} />
        )
      ) : failure ? (
        <LoadFailed line what="Versions" error={failure.error} onRetry={versions.refetch} />
      ) : (
        <PaneSkeleton variant="list" rows={3} label="Loading versions…" />
      )}
    </section>
  );
}
