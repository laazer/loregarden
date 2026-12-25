import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";

import type { BlockedOn, TicketState, WorkItemType } from "../api/client";
import type { HiveRunStatus } from "../lib/hive/runBodies";
import { DEFAULT_HIVE_SKIN, normalizeHiveSkinId, resolveHiveSkinId, type HiveSkinId } from "../lib/hive/skins";
import { navigateToPage } from "../lib/useAppNavigation";
import { skipUnchangedWrites } from "./skipUnchangedStorage";

/** The Console's panes. A ticket's workflow and outputs moved to its own page. */
export type PaneId = "workspaces" | "tickets";

export type PaneVisibility = Record<PaneId, boolean>;

export type UtilityDockEdge = "bottom" | "right";

/** A foldable part of the inbox drawer: a section, or one workspace's approvals. */
export type InboxSectionKey = "approvals" | "notifications" | `approvals/${string}`;

/**
 * The run a scoped inbox open is about, for the Machine Floor's blocked and
 * awaiting click-through.
 *
 * NOT persisted, and deliberately separate from `inboxCollapsed`: the scoping
 * is derived from this at render time, because `inboxCollapsed` IS persisted
 * and one scoped open must not rewrite the operator's saved folding for good.
 */
export interface InboxFocusRun {
  runId: string;
  /** The run's ticket, which the drawer offers when no approval is waiting. */
  ticketId: string;
  workspaceSlug: string | null;
  agentId: string | null;
  stageKey: string | null;
  ticketTitle: string | null;
  status: HiveRunStatus;
}

export const DEFAULT_COPILOT_HEIGHT = 340;
export const MIN_COPILOT_HEIGHT = 180;
export const MAX_COPILOT_HEIGHT = 720;

export const DEFAULT_COPILOT_WIDTH = 380;
export const MIN_COPILOT_WIDTH = 280;
export const MAX_COPILOT_WIDTH = 640;

/** How much of the window a bottom dock may cover.
 *
 * Mirrored as `max-height: 44vh` on `.copilot-dock--edge-bottom`, which is the
 * last line of defence for a value restored onto a window that has since been
 * made shorter. The drag applies it too, so the handle stops where the dock
 * actually stops rather than running on into a range that renders identically.
 * Change both or neither.
 */
export const MAX_COPILOT_HEIGHT_VIEWPORT_FRACTION = 0.44;

/** How many recently opened files the Editor remembers per workspace and worktree. */
export const EDITOR_RECENT_LIMIT = 10;

/** One list of recent files per workspace and worktree: a path means nothing in another. */
export function editorRecentKey(workspaceSlug: string, contextRoot: string): string {
  return `${workspaceSlug}::${contextRoot}`;
}

/** Keep a restored or dragged height usable, whatever is in storage. */
export function clampCopilotHeight(value: unknown): number {
  const height = typeof value === "number" && Number.isFinite(value) ? value : DEFAULT_COPILOT_HEIGHT;
  return Math.min(MAX_COPILOT_HEIGHT, Math.max(MIN_COPILOT_HEIGHT, height));
}

/** Keep a restored right-dock width usable, whatever is in storage. */
export function clampCopilotWidth(value: unknown): number {
  const width = typeof value === "number" && Number.isFinite(value) ? value : DEFAULT_COPILOT_WIDTH;
  return Math.min(MAX_COPILOT_WIDTH, Math.max(MIN_COPILOT_WIDTH, width));
}

export function normalizeUtilityDockEdge(value: unknown): UtilityDockEdge {
  return value === "right" ? "right" : "bottom";
}

/** How the Console's Work items pane draws a ticket: a one-line row or a card. */
export type TicketDensity = "compact" | "cards";

export function normalizeTicketDensity(value: unknown): TicketDensity {
  return value === "cards" ? "cards" : "compact";
}

/**
 * The Console's two panes from a persisted value that may still carry the
 * retired workflow and artifact panes. Someone who had hidden both of these to
 * read a ticket wide gets the tree back: it is what the Console is for now.
 */
export function consolePaneVisibility(value: unknown): PaneVisibility {
  const persisted = (value ?? {}) as Partial<Record<string, unknown>>;
  const workspaces = persisted.workspaces !== false;
  const tickets = persisted.tickets !== false;
  return { workspaces, tickets: tickets || !workspaces };
}

interface UiState {
  stateFilters: TicketState[];
  /** What a stuck ticket waits for: a person, other tickets, or an agent. */
  blockedOnFilters: BlockedOn[];
  typeFilters: WorkItemType[];
  search: string;
  /**
   * One line per ticket by default: with over a thousand work items, a
   * three-line card left room for about four tickets in the pane.
   */
  ticketDensity: TicketDensity;
  expandedTicketIds: string[];
  workspace: string;
  inboxOpen: boolean;
  paneVisibility: PaneVisibility;
  editorWorkspace: string;
  editorContextRoot: string;
  editorFilePath: string | null;
  /** Files opened in the Editor, newest first, keyed by `editorRecentKey`. */
  editorRecentFiles: Record<string, string[]>;
  branchTriageWorkspaceSlug: string;
  /**
   * Which archive Baxter chat is on: a workspace slug, or a global scope
   * (`lib/chatScope`), for working across workspaces on an initiative.
   *
   * Separate from `workspace` (the Console/Home filter, whose "all" only
   * filters) because a chat turn is answered by one agent, and the scope
   * decides what that agent's snapshot and ticket refs cover.
   */
  chatScope: string;
  /**
   * The workspaces a new global thread will be focused on, picked in the
   * composer (`lib/chatWorkspaces`); `[]` is every workspace. Meaningful only
   * while `chatScope` is the unfocused global scope, and cleared whenever the
   * scope moves. Not persisted: after a reload a new global chat starts on
   * every workspace, and the picker says so.
   */
  newChatWorkspaceSlugs: string[];
  hiveSkin: HiveSkinId;
  copilotOpen: boolean;
  copilotHeight: number;
  copilotWidth: number;
  /**
   * Where the status bar + Copilot unit sits relative to the screen.
   * Persisted so operators keep a preferred edge across reloads.
   */
  utilityDockEdge: UtilityDockEdge;
  /**
   * Whether the left rail stays open at its labelled width (the default) or
   * folds to icons that widen on hover and focus. Persisted: it is a standing
   * preference about the window, not about any one page.
   */
  railDocked: boolean;
  /**
   * The inbox sections the operator folded: the drawer's own two, and a
   * workspace's approvals as `approvals/<slug>`. Persisted, so the drawer opens
   * the way it was left; a workspace not seen before starts open.
   */
  inboxCollapsed: InboxSectionKey[];
  /**
   * The run a scoped inbox open is about, or null for a plain open. Not
   * persisted: it describes one click, not a standing preference.
   */
  inboxFocusRun: InboxFocusRun | null;
  /**
   * Whether the dock is also showing a shell.
   *
   * Off by default and remembered. Opening the first time spawns a real login
   * shell; closing only hides the panel — the process stays alive until the
   * screen names a different workspace (see CopilotDock).
   */
  terminalOpen: boolean;
  /**
   * Whether the dock is drawing a chat or shell panel right now. Not the same
   * as `copilotOpen || terminalOpen`: chat needs a bound session and the shell a
   * workspace, which only CopilotDock resolves, so it is the one writer. The
   * layout reads it to collapse a right-docked column down to the bar.
   * Not persisted: it is derived on every mount.
   */
  dockPanelsVisible: boolean;
  /**
   * An edge the screen on display prefers for the dock, over the operator's
   * `utilityDockEdge`, or null for none.
   *
   * The initiative plan page sets "right": its agents' conversation is the
   * page's side panel. Not persisted, and set by that screen alone, so leaving
   * it gives the operator's own edge back. Choosing an edge clears it, so the
   * dock-edge control is never overridden on the screen it was pressed on.
   */
  screenDockEdge: UtilityDockEdge | null;
  /**
   * Which branch the branch-triage screen is reviewing. Lifted out of that
   * page so the dock can bind to its conversation — the dock mounts above the
   * routes and cannot see a page's local state.
   */
  branchTriageBranch: string;
  /**
   * Bumped by the chat page's "New chat" control so BaxterChatPage can clear
   * its local thread without owning the chrome.
   */
  baxterChatResetNonce: number;
  /** Whether the Baxter chat history drawer is visible. */
  baxterHistoryOpen: boolean;
  /**
   * The chat workbench, as chosen this visit; `null` until someone toggles it.
   * Not persisted here: `useChatWorkbench` keeps the wide-window preference in
   * its own key, and a narrow window always starts closed.
   */
  baxterWorkbenchOpen: boolean | null;
  /**
   * Whether the dock's rail is showing the chat archive instead of the openers.
   *
   * Separate from `baxterHistoryOpen`, which drives the chat page's drawer: the
   * two surfaces are never on screen together, and sharing the flag would open
   * a drawer on the page the dock was closed over.
   *
   * Not persisted. It is a momentary detour to pick a thread, and restoring it
   * would reopen the dock onto a list rather than the conversation.
   */
  copilotHistoryOpen: boolean;
  /**
   * The Home Baxter conversation currently on screen, or "" for a fresh one.
   *
   * Persisted: the thread itself lives on the server, and returning to Home
   * with no memory of which one was open would show an empty composer above a
   * conversation the operator was in the middle of.
   */
  baxterChatSessionId: string;
  /**
   * Per-run auto-follow-to-bottom choice for LogsPanel's running-lane views.
   *
   * Not persisted: run ids are meaningless across sessions/reloads of a
   * finished run, so persisting this map would leak stale, unbounded entries
   * (same rationale as branchTriageBranch above).
   */
  autoFollowByRunId: Record<string, boolean>;
  setAutoFollow: (runId: string, value: boolean) => void;
  toggleStateFilter: (state: TicketState) => void;
  clearStateFilters: () => void;
  toggleBlockedOnFilter: (answer: BlockedOn) => void;
  clearBlockedOnFilters: () => void;
  toggleTypeFilter: (type: WorkItemType) => void;
  clearTypeFilters: () => void;
  setSearch: (s: string) => void;
  setTicketDensity: (density: TicketDensity) => void;
  toggleExpanded: (id: string) => void;
  expandAll: (ids: string[]) => void;
  collapseAll: () => void;
  expandPath: (ids: string[]) => void;
  setWorkspace: (slug: string) => void;
  setInboxOpen: (open: boolean) => void;
  setPaneVisible: (pane: PaneId, visible: boolean) => void;
  togglePane: (pane: PaneId) => void;
  setEditorWorkspace: (slug: string) => void;
  setEditorContextRoot: (root: string) => void;
  setEditorFilePath: (path: string | null) => void;
  rememberEditorFile: (key: string, path: string) => void;
  setChatScope: (scope: string) => void;
  /** Point new chats at `scope`, focused on `globalSlugs` when it is the global scope. */
  setNewChatWorkspaces: (scope: string, globalSlugs: string[]) => void;
  setBranchTriageWorkspaceSlug: (slug: string) => void;
  setBranchTriageBranch: (branch: string) => void;
  requestBaxterChatReset: () => void;
  setBaxterChatSessionId: (id: string) => void;
  setBaxterHistoryOpen: (open: boolean) => void;
  toggleBaxterHistory: () => void;
  setBaxterWorkbenchOpen: (open: boolean) => void;
  setCopilotHistoryOpen: (open: boolean) => void;
  toggleCopilotHistory: () => void;
  setCopilotOpen: (open: boolean) => void;
  setTerminalOpen: (open: boolean) => void;
  setDockPanelsVisible: (visible: boolean) => void;
  setScreenDockEdge: (edge: UtilityDockEdge | null) => void;
  toggleCopilot: () => void;
  setCopilotHeight: (height: number) => void;
  setCopilotWidth: (width: number) => void;
  setUtilityDockEdge: (edge: UtilityDockEdge) => void;
  setRailDocked: (docked: boolean) => void;
  toggleInboxSection: (key: InboxSectionKey) => void;
  setHiveSkin: (skin: HiveSkinId | string) => void;
  setInboxFocusRun: (run: InboxFocusRun | null) => void;
  openEditorFile: (workspaceSlug: string, filePath: string, contextRoot?: string) => void;
}

type PersistedUiState = Pick<
  UiState,
  | "expandedTicketIds"
  | "ticketDensity"
  | "workspace"
  | "typeFilters"
  | "stateFilters"
  | "blockedOnFilters"
  | "paneVisibility"
  | "editorWorkspace"
  | "editorContextRoot"
  | "editorRecentFiles"
  | "branchTriageWorkspaceSlug"
  | "chatScope"
  | "hiveSkin"
  | "copilotOpen"
  | "copilotHeight"
  | "copilotWidth"
  | "utilityDockEdge"
  | "railDocked"
  | "inboxCollapsed"
  | "terminalOpen"
>;

export const useUiStore = create<UiState>()(
  persist(
    (set, get) => ({
      stateFilters: [],
      blockedOnFilters: [],
      typeFilters: [],
      search: "",
      ticketDensity: "compact",
      expandedTicketIds: [],
      workspace: "all",
      inboxOpen: false,
      paneVisibility: {
        workspaces: true,
        tickets: true,
      },
      editorWorkspace: "",
      editorContextRoot: ".",
      editorFilePath: null,
      editorRecentFiles: {},
      branchTriageWorkspaceSlug: "",
      chatScope: "",
      newChatWorkspaceSlugs: [],
      hiveSkin: DEFAULT_HIVE_SKIN,
      copilotOpen: false,
      copilotHeight: DEFAULT_COPILOT_HEIGHT,
      copilotWidth: DEFAULT_COPILOT_WIDTH,
      utilityDockEdge: "bottom",
      railDocked: true,
      inboxCollapsed: [],
      inboxFocusRun: null,
      terminalOpen: false,
      dockPanelsVisible: false,
      screenDockEdge: null,
      // Not persisted: which branch is under review is a property of this
      // visit, and restoring a stale one would bind the dock to a
      // conversation the screen is not showing.
      branchTriageBranch: "",
      baxterChatResetNonce: 0,
      baxterHistoryOpen: false,
      baxterWorkbenchOpen: null,
      copilotHistoryOpen: false,
      baxterChatSessionId: "",
      autoFollowByRunId: {},
      setAutoFollow: (runId, value) =>
        set((state) => ({ autoFollowByRunId: { ...state.autoFollowByRunId, [runId]: value } })),
      toggleStateFilter: (state) => {
        const current = get().stateFilters;
        set({
          stateFilters: current.includes(state)
            ? current.filter((value) => value !== state)
            : [...current, state],
        });
      },
      clearStateFilters: () => set({ stateFilters: [] }),
      toggleBlockedOnFilter: (answer) => {
        const current = get().blockedOnFilters;
        set({
          blockedOnFilters: current.includes(answer)
            ? current.filter((value) => value !== answer)
            : [...current, answer],
        });
      },
      clearBlockedOnFilters: () => set({ blockedOnFilters: [] }),
      toggleTypeFilter: (type) => {
        const current = get().typeFilters;
        set({
          typeFilters: current.includes(type)
            ? current.filter((value) => value !== type)
            : [...current, type],
        });
      },
      clearTypeFilters: () => set({ typeFilters: [] }),
      setSearch: (search) => set({ search }),
      setTicketDensity: (ticketDensity) => set({ ticketDensity }),
      toggleExpanded: (id) => {
        const cur = new Set(get().expandedTicketIds);
        if (cur.has(id)) cur.delete(id);
        else cur.add(id);
        set({ expandedTicketIds: [...cur] });
      },
      expandAll: (ids) => set({ expandedTicketIds: ids }),
      collapseAll: () => set({ expandedTicketIds: [] }),
      expandPath: (ids) => {
        const cur = new Set(get().expandedTicketIds);
        for (const id of ids) cur.add(id);
        set({ expandedTicketIds: [...cur] });
      },
      setWorkspace: (workspace) => set({ workspace }),
      // Closing clears the scoping, so the next plain open is unscoped and the
      // operator's own folding is what shows.
      setInboxOpen: (inboxOpen) =>
        set(inboxOpen ? { inboxOpen } : { inboxOpen, inboxFocusRun: null }),
      setInboxFocusRun: (inboxFocusRun) => set({ inboxFocusRun }),
      setPaneVisible: (pane, visible) =>
        set((state) => {
          if (!visible) {
            const visibleCount = Object.values(state.paneVisibility).filter(Boolean).length;
            if (visibleCount <= 1 && state.paneVisibility[pane]) {
              return state;
            }
          }
          return {
            paneVisibility: { ...state.paneVisibility, [pane]: visible },
          };
        }),
      togglePane: (pane) => {
        const { paneVisibility, setPaneVisible } = get();
        setPaneVisible(pane, !paneVisibility[pane]);
      },
      setEditorWorkspace: (editorWorkspace) => set({ editorWorkspace }),
      setEditorContextRoot: (editorContextRoot) => set({ editorContextRoot }),
      setEditorFilePath: (editorFilePath) => set({ editorFilePath }),
      rememberEditorFile: (key, path) =>
        set((state) => {
          const was = state.editorRecentFiles[key] ?? [];
          const next = [path, ...was.filter((item) => item !== path)].slice(0, EDITOR_RECENT_LIMIT);
          return { editorRecentFiles: { ...state.editorRecentFiles, [key]: next } };
        }),
      // Each scope is its own archive, and a global thread reads by id under any
      // focus, so a thread left open across a switch would show under the wrong
      // name. Leave it open only when the scope is first pinned.
      setChatScope: (chatScope) =>
        set((state) =>
          !state.chatScope || state.chatScope === chatScope
            ? { chatScope }
            : { chatScope, baxterChatSessionId: "", newChatWorkspaceSlugs: [] },
        ),
      setNewChatWorkspaces: (chatScope, newChatWorkspaceSlugs) => {
        get().setChatScope(chatScope);
        set({ newChatWorkspaceSlugs });
      },
      setBranchTriageWorkspaceSlug: (branchTriageWorkspaceSlug) =>
        set({ branchTriageWorkspaceSlug }),
      setBranchTriageBranch: (branchTriageBranch) => set({ branchTriageBranch }),
      requestBaxterChatReset: () =>
        set((state) => ({
          baxterChatResetNonce: state.baxterChatResetNonce + 1,
          baxterHistoryOpen: false,
          // A new chat is an unsaved one: the row appears in the archive when
          // the first message gives it a name, not before.
          baxterChatSessionId: "",
        })),
      setBaxterChatSessionId: (baxterChatSessionId) => set({ baxterChatSessionId }),
      setBaxterHistoryOpen: (baxterHistoryOpen) => set({ baxterHistoryOpen }),
      toggleBaxterHistory: () =>
        set((state) => ({ baxterHistoryOpen: !state.baxterHistoryOpen })),
      setBaxterWorkbenchOpen: (baxterWorkbenchOpen) => set({ baxterWorkbenchOpen }),
      setCopilotHistoryOpen: (copilotHistoryOpen) => set({ copilotHistoryOpen }),
      toggleCopilotHistory: () =>
        set((state) => ({ copilotHistoryOpen: !state.copilotHistoryOpen })),
      setCopilotOpen: (copilotOpen) => set({ copilotOpen }),
      toggleCopilot: () => set({ copilotOpen: !get().copilotOpen }),
      setTerminalOpen: (terminalOpen) => set({ terminalOpen }),
      setDockPanelsVisible: (dockPanelsVisible) => set({ dockPanelsVisible }),
      setScreenDockEdge: (screenDockEdge) => set({ screenDockEdge }),
      setCopilotHeight: (height) =>
        set({ copilotHeight: clampCopilotHeight(height) }),
      setCopilotWidth: (width) => set({ copilotWidth: clampCopilotWidth(width) }),
      setRailDocked: (railDocked) => set({ railDocked }),
      toggleInboxSection: (key) =>
        set(({ inboxCollapsed }) => ({
          inboxCollapsed: inboxCollapsed.includes(key)
            ? inboxCollapsed.filter((collapsed) => collapsed !== key)
            : [...inboxCollapsed, key],
        })),
      setUtilityDockEdge: (utilityDockEdge) =>
        set({ utilityDockEdge: normalizeUtilityDockEdge(utilityDockEdge), screenDockEdge: null }),
      setHiveSkin: (hiveSkin) => set({ hiveSkin: resolveHiveSkinId(hiveSkin) }),
      openEditorFile: (workspaceSlug, filePath, contextRoot = ".") => {
        set({
          editorWorkspace: workspaceSlug,
          editorContextRoot: contextRoot,
          editorFilePath: filePath,
        });
        navigateToPage("editor");
      },
    }),
    {
      name: "loregarden-ui",
      storage: createJSONStorage(() => skipUnchangedWrites(localStorage)),
      version: 15,
      migrate: (persistedState, version) => {
        const state = { ...(persistedState as Record<string, unknown>) };
        if (version < 15) {
          state.paneVisibility = consolePaneVisibility(state.paneVisibility);
        }
        if (version < 14) {
          state.ticketDensity = normalizeTicketDensity(state.ticketDensity);
        }
        if (version < 13) {
          // A workspace's chat scope key is its slug, so the value carries over.
          state.chatScope = typeof state.chatWorkspaceSlug === "string" ? state.chatWorkspaceSlug : "";
          delete state.chatWorkspaceSlug;
        }
        if (version < 12 && typeof state.baxterChatSessionId !== "string") {
          state.baxterChatSessionId = "";
        }
        // Version 11 added `chatWorkspaceSlug`; the version 13 step above reads
        // it whether or not it was ever written, so nothing is left to do here.
        if (version < 10) {
          state.utilityDockEdge = normalizeUtilityDockEdge(state.utilityDockEdge);
          state.copilotWidth = clampCopilotWidth(state.copilotWidth);
        }
        if (version < 9 && typeof state.terminalOpen !== "boolean") {
          state.terminalOpen = false;
        }
        if (version < 8) {
          if (typeof state.copilotOpen !== "boolean") state.copilotOpen = false;
          state.copilotHeight = clampCopilotHeight(state.copilotHeight);
        }
        if (version < 7 && typeof state.branchTriageWorkspaceSlug !== "string") {
          state.branchTriageWorkspaceSlug = "";
        }
        if (version < 1) {
          const legacyTypeFilter = state.typeFilter;
          if (typeof legacyTypeFilter === "string" && legacyTypeFilter !== "all") {
            state.typeFilters = [legacyTypeFilter];
          } else if (!Array.isArray(state.typeFilters)) {
            state.typeFilters = [];
          }
          delete state.typeFilter;

          const legacyFilter = state.filter;
          if (typeof legacyFilter === "string" && legacyFilter !== "all") {
            state.stateFilters = [legacyFilter];
          } else if (!Array.isArray(state.stateFilters)) {
            state.stateFilters = [];
          }
          delete state.filter;
        }
        if (version < 6) {
          const skin = state.hiveSkin;
          state.hiveSkin =
            typeof skin === "string" ? resolveHiveSkinId(skin) : DEFAULT_HIVE_SKIN;
        }
        if (version < 5) {
          const skin = state.hiveSkin;
          state.hiveSkin =
            typeof skin === "string" ? (normalizeHiveSkinId(skin) ?? DEFAULT_HIVE_SKIN) : DEFAULT_HIVE_SKIN;
        }
        if (version < 4) {
          const skin = state.hiveSkin;
          state.hiveSkin =
            typeof skin === "string" ? (normalizeHiveSkinId(skin) ?? DEFAULT_HIVE_SKIN) : DEFAULT_HIVE_SKIN;
        }
        // Version 3 reset the Hive panel's speed step. The panel and that
        // field are gone (`lg-hive-workplace-900`), and `merge` below drops
        // the key from an old blob rather than a step having to name it.
        return state as PersistedUiState;
      },
      /**
       * Drop any persisted key the store no longer has.
       *
       * The default merge is a shallow spread, so a blob written by an older
       * build sets fields this type does not declare — they survive as
       * untyped state nobody maintains. Filtering by what the store actually
       * has means removing a field needs no migration step naming it.
       */
      merge: (persisted, current) => {
        const incoming = (persisted ?? {}) as Record<string, unknown>;
        const kept: Record<string, unknown> = {};
        for (const key of Object.keys(incoming)) {
          if (key in current) kept[key] = incoming[key];
        }
        return { ...current, ...kept } as UiState;
      },
      onRehydrateStorage: () => (state) => {
        if (!state) return;
        state.hiveSkin = resolveHiveSkinId(state.hiveSkin);
      },
      partialize: (s) => ({
        expandedTicketIds: s.expandedTicketIds,
        ticketDensity: s.ticketDensity,
        workspace: s.workspace,
        typeFilters: s.typeFilters,
        stateFilters: s.stateFilters,
        blockedOnFilters: s.blockedOnFilters,
        paneVisibility: s.paneVisibility,
        editorWorkspace: s.editorWorkspace,
        editorContextRoot: s.editorContextRoot,
        editorRecentFiles: s.editorRecentFiles,
        branchTriageWorkspaceSlug: s.branchTriageWorkspaceSlug,
        chatScope: s.chatScope,
        baxterChatSessionId: s.baxterChatSessionId,
        copilotOpen: s.copilotOpen,
        copilotHeight: s.copilotHeight,
        copilotWidth: s.copilotWidth,
        utilityDockEdge: s.utilityDockEdge,
        railDocked: s.railDocked,
        inboxCollapsed: s.inboxCollapsed,
        terminalOpen: s.terminalOpen,
        hiveSkin: s.hiveSkin,
      }),
    },
  ),
);

/**
 * The edge the dock is laid out against, as opposed to the one preferred.
 *
 * Docked right with nothing open, the column would be a full-height strip of
 * empty panel with the bar at its foot, and closing the omnibar would appear
 * to do nothing. So a collapsed dock is the bar along the bottom at either
 * edge, and the preference takes effect when a panel opens.
 */
export function useLayoutDockEdge(): UtilityDockEdge {
  return useUiStore((s) =>
    preferredDockEdge(s) === "right" && s.dockPanelsVisible ? "right" : "bottom",
  );
}

/** The edge the dock goes to when a panel opens: the screen's, else the operator's. */
export function useUtilityDockEdge(): UtilityDockEdge {
  return useUiStore(preferredDockEdge);
}

function preferredDockEdge(s: Pick<UiState, "screenDockEdge" | "utilityDockEdge">): UtilityDockEdge {
  return s.screenDockEdge ?? s.utilityDockEdge;
}
