import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useId, useState } from "react";

import { IconCloseButton } from "./IconCloseButton";

import { api } from "../api/client";
import type {
  MemoryConfigSettings,
  RuntimeOptions,
  WorkspaceRuntimeSettings,
  WorkspaceSummary,
} from "../api/client";
import {
  MemorySettingsFields,
  emptyMemoryConfig,
  memoryConfigEqual,
} from "./MemorySettingsFields";
import {
  WorkspaceRuntimeFields,
  runtimeFromWorkspace,
  runtimeSettingsEqual,
} from "./WorkspaceRuntimeFields";
import { describeError } from "../state/toastStore";
import { CanarySettingsPanel } from "./CanarySettingsPanel";
import { ClaudeLoginPanel } from "./ClaudeLoginPanel";
import { FallbackChainFields } from "./FallbackChainFields";
import { GithubSyncPanel } from "./GithubSyncPanel";
import { Button } from "./ui/Button";
import { ModalShell } from "./ui/ModalShell";
import { Select } from "./ui/Select";
import { LoadFailed } from "./garden/GardenState";

type SettingsTab = "runtime" | "claude" | "memory" | "github" | "canaries";

const TABS: { key: SettingsTab; label: string }[] = [
  { key: "runtime", label: "Agent runtime" },
  { key: "claude", label: "Claude login" },
  { key: "memory", label: "Memory" },
  { key: "github", label: "GitHub" },
  { key: "canaries", label: "Canaries" },
];

const TAB_HEADINGS: Record<SettingsTab, { eyebrow: string; title: string; subtitle: string }> = {
  runtime: {
    eyebrow: "Workspace",
    title: "Agent runtime",
    subtitle: "Default provider and model for stage agent runs, and what they fall back to.",
  },
  claude: {
    eyebrow: "Claude",
    title: "Claude Code login",
    subtitle:
      "Sign in to Claude Code while the server runs, not only when task dev starts. The usage meters read this login.",
  },
  memory: {
    eyebrow: "Agent memory",
    title: "iCloud & Obsidian setup",
    subtitle:
      "Synced markdown notes and optional SQLite graph storage, organized per workspace under your vault.",
  },
  github: {
    eyebrow: "GitHub",
    title: "Sync GitHub issues",
    subtitle:
      "Brings every linked ticket and its issue up to date: title, description and open/closed state move in whichever direction changed. One ticket syncs from its own header.",
  },
  canaries: {
    eyebrow: "Server",
    title: "Nightly canaries",
    subtitle:
      "Each night a throwaway ticket runs every workspace's whole workflow, to catch what broke before real work hits it. It spends a night's capacity per workspace.",
  },
};

interface SettingsModalProps {
  open: boolean;
  workspaceSlug: string;
  workspaces: WorkspaceSummary[];
  runtimeOptions: RuntimeOptions | undefined;
  isSaving: boolean;
  onClose: () => void;
  onWorkspaceChange: (slug: string) => void;
  onSave: (slug: string, runtime: WorkspaceRuntimeSettings) => Promise<void>;
}

export function SettingsModal({
  open,
  workspaceSlug,
  workspaces,
  runtimeOptions,
  isSaving,
  onClose,
  onWorkspaceChange,
  onSave,
}: SettingsModalProps) {
  const qc = useQueryClient();
  const workspaceFieldId = useId();
  const [tab, setTab] = useState<SettingsTab>("runtime");
  const workspace = workspaces.find((w) => w.slug === workspaceSlug);
  const [draft, setDraft] = useState<WorkspaceRuntimeSettings>(() => runtimeFromWorkspace(workspace));

  // Memory is a machine-wide setup rather than a per-workspace one, so it is
  // read only once its tab is opened — the dialog's common case is the runtime
  // fields, and the config read walks iCloud paths.
  const memoryConfig = useQuery({
    queryKey: ["memory-config"],
    queryFn: api.memoryConfig,
    enabled: open && tab === "memory",
    // The panel draws its own failure, with a retry.
    meta: { suppressErrorToast: true },
  });
  const [memoryDraft, setMemoryDraft] = useState<MemoryConfigSettings>(emptyMemoryConfig);

  const setMemoryConfig = useMutation({
    meta: { errorTitle: "Save memory settings" },
    mutationFn: api.setMemoryConfig,
    onSuccess: (data) => {
      qc.setQueryData(["memory-config"], data);
    },
  });

  // Either tab's in-flight save holds the dialog open: dismissing mid-write
  // would leave the user with no idea whether it landed.
  const [chainSaving, setChainSaving] = useState(false);
  const onChainSaving = useCallback((saving: boolean) => setChainSaving(saving), []);
  const busy = isSaving || setMemoryConfig.isPending || chainSaving;

  useEffect(() => {
    if (!open) return;
    setDraft(runtimeFromWorkspace(workspace));
  }, [open, workspace?.cli_adapter, workspace?.claude_model, workspace?.cursor_model, workspace?.codex_model, workspace?.lmstudio_base_url, workspace?.lmstudio_model, workspace?.opencode_model, workspace?.claude_effort, workspace?.cursor_effort, workspace?.lmstudio_effort, workspace?.opencode_effort, workspaceSlug]);

  const memorySaved = memoryConfig.data?.config;
  useEffect(() => {
    if (!open || !memorySaved) return;
    setMemoryDraft(memorySaved);
  }, [open, memorySaved]);

  if (!open) {
    // Closed but mounted: the shell plays its exit with the last content it drew.
    return (
      <ModalShell open={false} onDismiss={undefined} labelledBy="settings-modal-title">
        {null}
      </ModalShell>
    );
  }

  const saved = runtimeFromWorkspace(workspace);
  const dirty = !runtimeSettingsEqual(draft, saved);
  const memoryDirty = !memoryConfigEqual(memoryDraft, memorySaved ?? emptyMemoryConfig());
  const memorySaveError = setMemoryConfig.error
    ? describeError(setMemoryConfig.error, "Could not save memory settings")
    : null;
  const heading = TAB_HEADINGS[tab];

  const close = () => {
    if (busy) return;
    setMemoryConfig.reset();
    onClose();
  };

  const handleSave = async () => {
    if (!workspaceSlug || !runtimeOptions) return;
    await onSave(workspaceSlug, draft);
    onClose();
  };

  return (
    // Escape and the backdrop agree on purpose: the shell routes both to onDismiss.
    <ModalShell
      open
      onDismiss={busy ? undefined : close}
      labelledBy="settings-modal-title"
      panelClassName="modal-panel-wide"
    >
      <div className="modal-header">
        <div>
          <div className="state-label">{heading.eyebrow}</div>
          <h2 id="settings-modal-title" className="modal-title">
            {heading.title}
          </h2>
          <p className="modal-subtitle">{heading.subtitle}</p>
        </div>
        <IconCloseButton disabled={busy} onClick={close} />
      </div>

      <div className="tab-bar">
        <div className="tab-bar-scroll" role="tablist" aria-label="Settings sections">
          {TABS.map((entry) => (
            <Button
              key={entry.key}
              variant="plain"
              role="tab"
              aria-selected={tab === entry.key}
              className={`tab-btn${tab === entry.key ? " active" : ""}`}
              disabled={busy}
              onClick={() => setTab(entry.key)}
            >
              {entry.label}
            </Button>
          ))}
        </div>
      </div>

      {tab === "runtime" ? (
        <>
          <div className="modal-body">
            {workspaces.length > 1 && (
              <div className="modal-field">
                <label htmlFor={workspaceFieldId} className="modal-field-label">Workspace</label>
                <Select
                  id={workspaceFieldId}
                  className="btn-secondary filter-select"
                  style={{ width: "100%", fontSize: "var(--fs-small)" }}
                  value={workspaceSlug}
                  disabled={busy}
                  onChange={(e) => onWorkspaceChange(e.target.value)}
                >
                  {workspaces.map((w) => (
                    <option key={w.id} value={w.slug}>
                      {w.name}
                    </option>
                  ))}
                </Select>
              </div>
            )}

            {runtimeOptions ? (
              <WorkspaceRuntimeFields
                runtime={draft}
                options={runtimeOptions}
                disabled={busy}
                onChange={setDraft}
              />
            ) : (
              <p className="modal-hint">Loading runtime options…</p>
            )}

            <p className="modal-hint" style={{ marginTop: 4 }}>
              Workspace default uses each agent&apos;s registry CLI. Choose Claude, Cursor, or LM
              Studio to override for all stage runs in this workspace.
            </p>

            {runtimeOptions && workspaceSlug ? (
              <FallbackChainFields
                workspaceSlug={workspaceSlug}
                options={runtimeOptions}
                disabled={isSaving}
                onSavingChange={onChainSaving}
              />
            ) : null}
          </div>

          <div className="modal-footer">
            <Button variant="secondary" disabled={busy} onClick={close}>
              Cancel
            </Button>
            <Button
              variant="primary"
              disabled={busy || !runtimeOptions || !dirty}
              onClick={() => void handleSave()}
            >
              {isSaving ? "Saving…" : "Save settings"}
            </Button>
          </div>
        </>
      ) : tab === "github" ? (
        <GithubSyncPanel onClose={close} />
      ) : tab === "canaries" ? (
        <CanarySettingsPanel onClose={close} />
      ) : tab === "claude" ? (
        <ClaudeLoginPanel onClose={close} />
      ) : (
        <>
          <div className="modal-body">
            {memorySaveError ? (
              <p className="modal-hint" style={{ color: "var(--rdl)" }}>
                {memorySaveError}
              </p>
            ) : null}

            {memoryConfig.isLoading && !memoryConfig.data ? (
              <p className="modal-hint">Loading memory configuration…</p>
            ) : !memoryConfig.data ? (
              <LoadFailed line what="Memory settings" error={memoryConfig.error} onRetry={memoryConfig.refetch} />
            ) : (
              <MemorySettingsFields
                draft={memoryDraft}
                data={memoryConfig.data}
                disabled={busy}
                onChange={setMemoryDraft}
              />
            )}
          </div>

          <div className="modal-footer">
            <Button
              variant="secondary"
              disabled={busy}
              onClick={() => void memoryConfig.refetch()}
            >
              Refresh
            </Button>
            <div style={{ flex: 1 }} />
            <Button variant="secondary" disabled={busy} onClick={close}>
              Cancel
            </Button>
            <Button
              variant="primary"
              disabled={busy || !memoryConfig.data || !memoryDirty}
              onClick={() => void setMemoryConfig.mutateAsync(memoryDraft)}
            >
              {setMemoryConfig.isPending ? "Saving…" : "Save setup"}
            </Button>
          </div>
        </>
      )}
    </ModalShell>
  );
}
