/**
 * Which workspaces a *new* Baxter chat covers, as the composer's picker sees it.
 *
 * The picker speaks in workspaces; the server keeps archives (`lib/chatScope`).
 * One workspace is that workspace's own archive. Several are a global thread
 * focused on them, created with `workspace_slugs` so the focus is set in the
 * same request. None ticked is the unfocused global thread: every workspace.
 *
 * A selection is a list of slugs, `[]` meaning every workspace, or `null` when
 * the scope is an initiative's (or none has resolved yet), which no list of
 * workspaces describes.
 */
import { chatScopeInitiativeId, GLOBAL_CHAT_SCOPE, parseChatScope } from "./chatScope";

export type ChatWorkspaceSelection = readonly string[] | null;

/** What the picker shows for `scope`, given the slugs a global thread will be focused on. */
export function selectionForScope(scope: string, globalSlugs: readonly string[]): ChatWorkspaceSelection {
  const parsed = parseChatScope(scope);
  if (!parsed) return null;
  if (parsed.kind === "workspace") return [parsed.slug];
  return chatScopeInitiativeId(scope) ? null : globalSlugs;
}

/** The archive a new chat over `slugs` lives in. */
export function scopeForSelection(slugs: readonly string[]): string {
  return slugs.length === 1 ? slugs[0] : GLOBAL_CHAT_SCOPE;
}

/** The `workspace_slugs` a create in `scope` sends: only a focused global thread has any. */
export function createSlugsFor(scope: string, globalSlugs: readonly string[]): string[] {
  return scope === GLOBAL_CHAT_SCOPE ? [...globalSlugs] : [];
}

/** The slugs a global thread keeps once `slugs` is picked; one slug is a workspace thread instead. */
export function globalSlugsForSelection(slugs: readonly string[]): string[] {
  return slugs.length > 1 ? [...slugs] : [];
}

/** The trigger's short label: "loregarden", "loregarden + 2", "All workspaces". */
export function selectionLabel(selection: ChatWorkspaceSelection, fallback: string): string {
  if (selection === null) return fallback;
  if (selection.length === 0) return "All workspaces";
  if (selection.length === 1) return selection[0];
  return `${selection[0]} + ${selection.length - 1}`;
}

export function sameSelection(a: ChatWorkspaceSelection, b: ChatWorkspaceSelection): boolean {
  if (a === null || b === null) return a === b;
  return a.length === b.length && a.every((slug, i) => slug === b[i]);
}
