import { useCallback, useMemo } from "react";

import {
  createSlugsFor,
  globalSlugsForSelection,
  scopeForSelection,
  selectionForScope,
  type ChatWorkspaceSelection,
} from "../lib/chatWorkspaces";
import { useUiStore } from "../state/uiStore";
import { useChatScopeKey } from "./useChatScope";

export interface NewChatWorkspaces {
  /** What the composer's picker shows: the chat scope, read as workspaces. */
  value: ChatWorkspaceSelection;
  /** Point new chats at `slugs` (`[]` is every workspace); moves the chat scope to match. */
  apply: (slugs: readonly string[]) => void;
  /** The `workspace_slugs` the next create sends. */
  createSlugs: readonly string[];
}

/**
 * The workspaces a new Baxter chat covers, held where the chat scope is so the
 * chat page and Home read the same answer: by default, whatever `useChatScope`
 * resolves (the pinned scope, else the Console's workspace, else the first).
 */
export function useNewChatWorkspaces(): NewChatWorkspaces {
  const scope = useChatScopeKey();
  const globalSlugs = useUiStore((s) => s.newChatWorkspaceSlugs);
  const setNewChatWorkspaces = useUiStore((s) => s.setNewChatWorkspaces);

  const value = useMemo(() => selectionForScope(scope, globalSlugs), [scope, globalSlugs]);
  const createSlugs = useMemo(() => createSlugsFor(scope, globalSlugs), [scope, globalSlugs]);
  const apply = useCallback(
    (slugs: readonly string[]) =>
      setNewChatWorkspaces(scopeForSelection(slugs), globalSlugsForSelection(slugs)),
    [setNewChatWorkspaces],
  );
  return { value, apply, createSlugs };
}
