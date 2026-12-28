import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "../../api/client";
import { useAnchoredPanelPosition } from "../../hooks/useAnchoredPanelPosition";
import { useDismissOnOutside } from "../../hooks/useDismissOnOutside";
import { selectionLabel, type ChatWorkspaceSelection } from "../../lib/chatWorkspaces";
import { describeError } from "../../state/toastStore";
import { Button } from "../ui/Button";
import { Input } from "../ui/Input";
import { AddWorkspaceFlow } from "../workspaces/AddWorkspaceFlow";
import "./ChatWorkspacePicker.css";

/**
 * The composer's "which workspaces does this new chat cover?" control.
 *
 * Shown only before a thread exists: once it does, its Scope card edits the
 * focus. Ticking one workspace makes a chat confined to it, several a global
 * chat focused on them, and "All workspaces" the unfocused global chat.
 * "New project…" adds a workspace and ticks it.
 */
export function ChatWorkspacePicker({
  value,
  fallbackLabel,
  onChange,
  disabled = false,
}: {
  value: ChatWorkspaceSelection;
  /**
   * The trigger's label while `value` is null: an initiative's name. Empty while
   * no scope has resolved yet, when the picker names what it is waiting on.
   */
  fallbackLabel: string;
  /** `[]` is every workspace. */
  onChange: (slugs: string[]) => void;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [adding, setAdding] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const panelStyle = useAnchoredPanelPosition(open, triggerRef, panelRef, { align: "left" });
  const workspacesQ = useQuery({ queryKey: ["workspaces"], queryFn: api.workspaces });

  const close = useCallback(() => setOpen(false), []);
  useDismissOnOutside(open, rootRef, close);

  // Into the panel on open; back to the trigger on close, so Escape leaves a
  // keyboard operator where they started rather than on <body>.
  const hasOpened = useRef(false);
  useEffect(() => {
    if (open) {
      hasOpened.current = true;
      panelRef.current?.querySelector<HTMLElement>("input, button")?.focus();
    } else if (hasOpened.current && !adding) {
      triggerRef.current?.focus();
    }
  }, [open, adding]);

  const all = workspacesQ.data ?? [];
  const active = all.filter((w) => !w.archived_at);
  const picked = value ?? [];
  const label = selectionLabel(value, fallbackLabel || unresolvedLabel(workspacesQ, active.length));

  const toggle = (slug: string, on: boolean) => {
    onChange(on ? [...picked.filter((s) => s !== slug), slug] : picked.filter((s) => s !== slug));
  };

  let options;
  if (workspacesQ.isPending) {
    options = <p className="chat-ws-picker-note">Loading workspaces…</p>;
  } else if (workspacesQ.isError) {
    options = (
      <p className="chat-ws-picker-note chat-ws-picker-note--error" role="alert">
        {describeError(workspacesQ.error, "Could not list workspaces")}. Close and reopen to retry.
      </p>
    );
  } else if (active.length === 0) {
    options = (
      <p className="chat-ws-picker-note">No workspaces yet. Add a project for Baxter to work in.</p>
    );
  } else {
    options = (
      <>
        <label className="chat-ws-picker-option">
          <Input
            type="checkbox"
            checked={value !== null && value.length === 0}
            onChange={() => onChange([])}
          />
          <span>All workspaces</span>
        </label>
        {active.map((workspace) => (
          <label key={workspace.slug} className="chat-ws-picker-option">
            <Input
              type="checkbox"
              checked={picked.includes(workspace.slug)}
              onChange={(event) => toggle(workspace.slug, event.target.checked)}
            />
            <span>{workspace.slug}</span>
          </label>
        ))}
      </>
    );
  }

  return (
    <div className="chat-ws-picker" ref={rootRef}>
      <Button
        ref={triggerRef}
        variant="secondary"
        compact
        className="chat-ws-picker-trigger"
        aria-label={`Workspaces this chat covers: ${label}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => setOpen((was) => !was)}
      >
        <span className="chat-ws-picker-label">{label}</span>
        <span className="chat-ws-picker-chevron" aria-hidden="true">
          ▾
        </span>
      </Button>
      {open ? (
        <div
          ref={panelRef}
          className="chat-ws-picker-panel"
          style={panelStyle ?? { position: "fixed", visibility: "hidden" }}
          role="dialog"
          aria-label="Workspaces this chat covers"
        >
          <fieldset className="chat-ws-picker-group">
            <legend className="chat-ws-picker-legend">This chat covers</legend>
            {options}
          </fieldset>
          <Button
            variant="plain"
            className="chat-ws-picker-new"
            onClick={() => {
              setAdding(true);
              setOpen(false);
            }}
          >
            New project…
          </Button>
        </div>
      ) : null}
      {adding ? (
        <AddWorkspaceFlow
          existingSlugs={all.map((w) => w.slug)}
          onClose={() => {
            setAdding(false);
            triggerRef.current?.focus();
          }}
          onCreated={(created) => {
            setAdding(false);
            onChange([...picked.filter((s) => s !== created.slug), created.slug]);
            triggerRef.current?.focus();
          }}
        />
      ) : null}
    </div>
  );
}

/**
 * What the trigger says before the chat scope resolves. The scope resolves from
 * the workspace list, so until that list arrives the honest answer is that it
 * is loading, not "No workspace"; it says so only when the list came back empty.
 */
function unresolvedLabel(
  workspacesQ: { isPending: boolean; isError: boolean },
  activeCount: number,
): string {
  if (workspacesQ.isError) return "Workspaces unavailable";
  if (workspacesQ.isPending || activeCount > 0) return "Loading workspaces…";
  return "No workspace";
}
