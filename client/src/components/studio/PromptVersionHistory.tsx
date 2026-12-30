/**
 * How an agent's prompt or a skill came to say what it says. Its versions are a vine, oldest first:
 * a leaf where the prompt changed, a bud where only settings did. Pick one to read why it
 * was saved and what it changed, or to put it back.
 *
 * Startup saves a version each time it offers new MCP tools, four in every five versions
 * on the live install, so those fold under one line.
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import type { PromptVersion } from "../../api/types";
import { useHeldFailure } from "../../hooks/useHeldFailure";
import { addedTools, changedSettings, versionDay, versionReason } from "../../lib/promptVersions";
import { LoadFailed, NothingYet } from "../garden/GardenState";
import { Button } from "../ui/Button";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { VineRowNode } from "../vine/VineRow";
import { PromptDiffView } from "./PromptDiffView";
import { PROMPT_SOURCES, promptKeys, refreshPrompt, updatesEffect, type PromptRecord } from "./promptRecord";
import { PromptReplaceDialog } from "./PromptReplaceDialog";
import "./PromptVersionHistory.css";

function useVersion(record: PromptRecord, version: number | null) {
  return useQuery({
    // The failure is drawn where the text would be.
    meta: { suppressErrorToast: true },
    queryKey: promptKeys.version(record, version),
    queryFn: () => PROMPT_SOURCES[record.kind].version(record.slug, version!),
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
  versions: PromptVersion[];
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

function PickedText({ record, version, full }: { record: PromptRecord; version: PromptVersion; full: boolean }) {
  const detail = useVersion(record, version.version);
  const failure = useHeldFailure(detail, `${record.slug}/${version.version}`);
  const name = `v${version.version}`;
  const { textName } = PROMPT_SOURCES[record.kind];
  if (!detail.data) {
    return failure ? (
      <LoadFailed line what={`${textName} for ${name}`} error={failure.error} onRetry={detail.refetch} />
    ) : (
      <p className="studio-version-note">Loading the {textName.toLowerCase()}…</p>
    );
  }
  const { prompt, prompt_before: before } = detail.data;
  if (prompt == null) return <p className="studio-version-note">{name} was saved without its {textName.toLowerCase()}.</p>;
  if (full || version.change === "first") {
    return (
      <pre
        className="studio-version-body scroll-focus-ring"
        role="group"
        aria-label={`${textName} for ${name}`}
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
  record: PromptRecord;
  /** The editor holds edits a restore would drop. */
  dirty: boolean;
}

function RestoreDialog({
  record,
  dirty,
  version,
  open,
  onClose,
}: Props & { version: number | null; open: boolean; onClose: () => void }) {
  const client = useQueryClient();
  const source = PROMPT_SOURCES[record.kind];
  const detail = useVersion(record, open ? version : null);
  const file = useQuery({
    meta: { suppressErrorToast: true },
    queryKey: promptKeys.file(record),
    queryFn: () => source.compare(record.slug),
    enabled: open && record.built_in,
  });
  const prompt = detail.data?.prompt;
  const known = prompt != null && !file.isPending;
  return (
    <PromptReplaceDialog
      open={open}
      record={record}
      title={`Restore v${version}?`}
      confirmLabel={`Restore v${version}`}
      dirty={dirty}
      consequences={[
        `Its ${source.restores} go back to v${version}, saved as a new version.`,
        known ? updatesEffect(record, prompt, file.data?.file_text) : null,
      ]}
      replace={() => source.restore(record.slug, version!)}
      onDone={() => {
        onClose();
        void refreshPrompt(client, record);
      }}
      onClose={onClose}
    />
  );
}

function Versions({ record, dirty, versions }: Props & { versions: PromptVersion[] }) {
  const [chosen, setChosen] = useState<number | null>(null);
  const [full, setFull] = useState(false);
  // The version stays named while the dialog plays its close.
  const [restoring, setRestoring] = useState<{ version: number | null; open: boolean }>({ version: null, open: false });

  const head = record.version ?? versions[0].version;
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
            <PickedText record={record} version={picked} full={full} />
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
        record={record}
        dirty={dirty}
        version={restoring.version}
        open={restoring.open}
        onClose={() => setRestoring((value) => ({ ...value, open: false }))}
      />
    </>
  );
}

export function PromptVersionHistory({ record, dirty }: Props) {
  const versions = useQuery({
    // The failure is drawn where the rows would be, so a toast would say it twice.
    meta: { suppressErrorToast: true },
    queryKey: promptKeys.versions(record),
    queryFn: () => PROMPT_SOURCES[record.kind].versions(record.slug),
  });
  const failure = useHeldFailure(versions, record.slug);
  return (
    <section className="studio-record-section" aria-labelledby="version-history">
      <h3 id="version-history" className="studio-record-section-title">
        Version history
      </h3>
      {versions.data ? (
        versions.data.length ? (
          <Versions key={record.slug} record={record} dirty={dirty} versions={versions.data} />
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
