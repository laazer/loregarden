import { useTicketRefStore } from "../state/ticketRefStore";
import { looksLikeTicketUuid } from "./ticketIds";

export type AppPage =
  | "home"
  | "chat"
  | "dashboard"
  | "work-items"
  | "initiatives"
  | "studio"
  | "editor"
  /**
   * Machine's Lanes tab, kept as a page key so `navigate.page queue` (agents,
   * links, the server's UI-action catalog) still lands on the lanes. No path
   * resolves to it: `/machine/lanes` is the `machine` page, and the old
   * `/queue` redirects there.
   */
  | "queue"
  | "machine"
  | "branch-triage"
  | "review"
  /** What is scheduled and what is waiting, on what, and when to look again (lg-living-map-3462). */
  | "schedule"
  | "mcp"
  | "memory"
  | "workspaces";

export type ArtifactTab =
  /** What happened, stage by stage, and what needs a person. */
  | "timeline"
  /** What waits on the operator, what is open and what was decided: the living map. */
  | "map"
  | "diff"
  /** What the agents produced: every attachment, machinery hidden. */
  | "outputs"
  | "pr"
  | "approvals"
  /** This ticket's own tool-call ledger, as a station map. Not the Machine Floor. */
  | "agents"
  /** Baxter's thread on this ticket, beside its cards: where it is driven to done. */
  | "chat"
  /**
   * The only pane that is not about the selected ticket: every workflow-monitor
   * finding across every ticket. It lives here rather than in its own page
   * because it answers the question the artifact pane is already for — "what is
   * wrong with this pipeline" — and because a finding is *about* a ticket the
   * reader has no reason to have opened.
   */
  | "monitor";

/** Every routable ticket pane. */
export const ARTIFACT_TABS: ArtifactTab[] = ["timeline", "map", "diff", "outputs", "pr", "approvals", "agents", "chat", "monitor"];

/** The tab strip; the rest sit behind "More". */
export const PRIMARY_ARTIFACT_TABS: ArtifactTab[] = ["timeline", "map", "diff", "outputs", "pr", "approvals"];

/** The tab a ticket opens on when the link names none: where it is, and what needs a person. */
export const DEFAULT_ARTIFACT_TAB: ArtifactTab = "timeline";
export const MORE_ARTIFACT_TABS: ArtifactTab[] = ["agents", "monitor"];

/**
 * Tabs that were folded into Timeline and Outputs, by where they live now.
 * Kept so a link written before the merge — in a chat transcript, a ticket
 * comment, a bookmark — still opens the view that holds what it pointed at.
 */
const RETIRED_ARTIFACT_TABS: Record<string, ArtifactTab> = {
  logs: "timeline",
  errors: "timeline",
  context: "timeline",
  ledger: "timeline",
  artifacts: "outputs",
  tests: "outputs",
  /**
   * The per-ticket Hive tab hosted two unrelated things: the stage-fed office
   * floor, which `/machine/floor` replaces fed from live runs, and the ticket's
   * own tool-call map, which is what `agents` is. A bookmarked `?tab=hive`
   * opens the half that survived rather than 404ing.
   */
  hive: "agents",
};

export type StudioSection = "agents" | "workflows" | "gates" | "skills";

export const STUDIO_SECTIONS: StudioSection[] = ["agents", "workflows", "gates", "skills"];

export const STUDIO_NEW_RESOURCE = "new";

const PAGE_PATHS: Record<AppPage, string> = {
  home: "/",
  chat: "/chat",
  dashboard: "/console",
  "work-items": "/work-items",
  initiatives: "/initiatives",
  studio: "/studio/agents",
  editor: "/editor",
  queue: "/machine/lanes",
  machine: "/machine",
  "branch-triage": "/branch-triage",
  review: "/review",
  schedule: "/schedule",
  mcp: "/mcp",
  memory: "/memory",
  workspaces: "/workspaces",
};

/** Every page, for the checks that hold its route, reader and visual-QA entry in step. */
export const APP_PAGES = Object.keys(PAGE_PATHS) as AppPage[];

const TICKET_PATH_RE = /^\/tickets\/([^/]+)(?:\/([^/]+))?/;
const VIEW_PATH_RE = /^\/view\/([^/]+)/;
const STUDIO_RESOURCE_PATH_RE = /^\/studio\/(agents|workflows|gates|skills)(?:\/([^/]+))?/;

/**
 * A URL segment is whatever the address bar holds, and a bare `%` is not valid
 * percent-encoding: `decodeURIComponent` throws on it. These readers run during
 * render, so an unroutable id has to come back as a miss — `/view/%` blanking
 * the whole shell is not a 404.
 */
function decodeSegment(segment: string): string {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

// --- Gate Studio (lg-gate-studio-863) ---------------------------------------
// Three levels, all in the URL so a deep link renders what a click would:
// /studio/gates/:workspace (the index), /studio/gates/:workspace/:workflow, and
// /studio/gates/:workspace/:workflow/:controlId. The workflow segment `_` means
// "workspace-wide" — the transition commands no single workflow owns — and
// /studio/gates/:workspace/_ is their editor.
const GATE_STUDIO_PATH_RE = /^\/studio\/gates(?:\/([^/]+))?(?:\/([^/]+))?(?:\/([^/]+))?\/?$/;

export const GATE_STUDIO_WORKSPACE_SCOPE = "_";

export interface GateStudioTarget {
  workspaceSlug: string | null;
  workflowSlug: string | null;
  controlId: string | null;
  /** The workspace-wide editor rather than the index; meaningless with a workflow. */
  workspaceWide?: boolean;
}

export function gateStudioPath(target: GateStudioTarget): string {
  if (!target.workspaceSlug) return "/studio/gates";
  const workspace = encodeURIComponent(target.workspaceSlug);
  if (!target.workflowSlug && !target.controlId && !target.workspaceWide) return `/studio/gates/${workspace}`;
  const workflow = target.workflowSlug
    ? encodeURIComponent(target.workflowSlug)
    : GATE_STUDIO_WORKSPACE_SCOPE;
  if (!target.controlId) return `/studio/gates/${workspace}/${workflow}`;
  // ':' separates an id's parts and is legal in a path segment, so it stays
  // readable; each part was already encoded on its own (gateControlModel).
  const control = encodeURIComponent(target.controlId).replace(/%3A/gi, ":");
  return `/studio/gates/${workspace}/${workflow}/${control}`;
}

export function gateStudioTargetFromPath(pathname: string): GateStudioTarget {
  const match = pathname.match(GATE_STUDIO_PATH_RE);
  if (!match) return { workspaceSlug: null, workflowSlug: null, controlId: null };
  const workflowSegment = match[2] ? decodeSegment(match[2]) : null;
  return {
    workspaceSlug: match[1] ? decodeSegment(match[1]) : null,
    workflowSlug: workflowSegment === GATE_STUDIO_WORKSPACE_SCOPE ? null : workflowSegment,
    controlId: match[3] ? decodeSegment(match[3]) : null,
    // The editor is `_` alone; `_/<control>` is a control. Set only when true, so
    // a target without it round-trips through the URL unchanged.
    ...(workflowSegment === GATE_STUDIO_WORKSPACE_SCOPE && !match[3] ? { workspaceWide: true } : {}),
  };
}

export function isStudioNewResource(resourceId: string | null | undefined): boolean {
  return resourceId === STUDIO_NEW_RESOURCE;
}

export function studioResourcePath(section: StudioSection, resourceId: string): string {
  return `${studioPath(section)}/${encodeURIComponent(resourceId)}`;
}

export function studioAgentPath(slug: string, tab?: string): string {
  const path = studioResourcePath("agents", slug);
  return tab ? `${path}?tab=${encodeURIComponent(tab)}` : path;
}

/** An agent's Instructions, open on its prompt beside its file. */
export function studioAgentComparePath(slug: string): string {
  return `${studioAgentPath(slug, "instructions")}&view=compare`;
}

export function studioSkillPath(slug: string): string {
  return studioResourcePath("skills", slug);
}

/** A skill's Instructions, open on its text beside its file. */
export function studioSkillComparePath(slug: string): string {
  return `${studioSkillPath(slug)}?tab=instructions&view=compare`;
}

export function studioAgentNewPath(): string {
  return studioResourcePath("agents", STUDIO_NEW_RESOURCE);
}

export function studioWorkflowPath(slug: string): string {
  return studioResourcePath("workflows", slug);
}

export function studioWorkflowNewPath(): string {
  return studioResourcePath("workflows", STUDIO_NEW_RESOURCE);
}

export function studioResourceFromPath(pathname: string): string | null {
  const match = pathname.match(STUDIO_RESOURCE_PATH_RE);
  if (!match?.[2]) return null;
  return decodeSegment(match[2]);
}

export function isArtifactTab(value: string | undefined | null): value is ArtifactTab {
  return Boolean(value && ARTIFACT_TABS.includes(value as ArtifactTab));
}

/** The tab a URL segment opens: itself, the tab a retired one was folded into, or null. */
export function canonicalArtifactTab(value: string | undefined | null): ArtifactTab | null {
  if (!value) return null;
  if (isArtifactTab(value)) return value;
  return RETIRED_ARTIFACT_TABS[value] ?? null;
}


export function isStudioSection(value: string | undefined | null): value is StudioSection {
  return Boolean(value && STUDIO_SECTIONS.includes(value as StudioSection));
}

/** The link to a ticket tab, under the ticket's shareable id when it is known.
 *
 * Most callers hold only a UUID (a run row, a queue entry). If this tab has
 * already learned that ticket's shareable id the link uses it; otherwise the
 * UUID link opens the same page and `TicketRouteResolver` swaps the address for
 * the readable one once it has the ticket.
 */
export function ticketPath(ticketId: string, tab: ArtifactTab = DEFAULT_ARTIFACT_TAB): string {
  const ref = useTicketRefStore.getState().refByUuid[ticketId] ?? ticketId;
  return `/tickets/${encodeURIComponent(ref)}/${tab}`;
}

/** The ticket UUID a ticket path stands for, or null if it is not known yet.
 *
 * The address bar holds a ticket's shareable id (`/tickets/lor-mcp-gateway-142`)
 * or, for a moment after following a UUID link, the UUID itself. Every
 * ticket-scoped endpoint takes the UUID, so a shareable id is looked up in
 * `uuidByRef` — what `TicketRouteResolver` has learned. Before it has, null is
 * the honest answer: every caller already handles "no ticket here", and
 * answering with the ref would fetch 404s under an id no endpoint accepts.
 */
export function ticketIdFromPath(
  pathname: string,
  uuidByRef: Readonly<Record<string, string>>,
): string | null {
  const match = pathname.match(TICKET_PATH_RE);
  if (!match) return null;
  return ticketUuidForRef(decodeSegment(match[1]), uuidByRef);
}

/** A ticket route param as the UUID it names, or null if not yet known. */
export function ticketUuidForRef(
  ref: string,
  uuidByRef: Readonly<Record<string, string>>,
): string | null {
  if (looksLikeTicketUuid(ref)) return ref;
  return uuidByRef[ref] ?? null;
}

/** Whether `pathname` is a ticket's Chat view, which composes its own thread. */
export function isTicketChatPath(pathname: string): boolean {
  return artifactTabFromPath(pathname) === "chat";
}

export function artifactTabFromPath(pathname: string): ArtifactTab | null {
  const match = pathname.match(TICKET_PATH_RE);
  if (!match?.[2]) return null;
  return canonicalArtifactTab(decodeSegment(match[2]));
}

export function studioPath(section: StudioSection = "agents"): string {
  return `/studio/${section}`;
}

export function studioSectionFromPath(pathname: string): StudioSection {
  if (pathname === "/studio/workflows" || pathname.startsWith("/studio/workflows/")) {
    return "workflows";
  }
  if (pathname === "/studio/gates" || pathname.startsWith("/studio/gates/")) {
    return "gates";
  }
  if (pathname === "/studio/skills" || pathname.startsWith("/studio/skills/")) {
    return "skills";
  }
  return "agents";
}

const INITIATIVE_PATH_RE = /^\/initiatives\/([^/]+)/;

/** Suggested initiatives drawn from open work. A static segment, so it wins over `:initiativeId`. */
export const INITIATIVE_SUGGESTIONS_PATH = "/initiatives/suggest";

/** An initiative's planning page, under its shareable id when it is known (see `ticketPath`). */
export function initiativePath(initiativeId: string): string {
  const ref = useTicketRefStore.getState().refByUuid[initiativeId] ?? initiativeId;
  return `/initiatives/${encodeURIComponent(ref)}`;
}

/** An initiative's Drive view: Baxter finishing it, in the chat layout. */
export function initiativeDrivePath(initiativeId: string): string {
  return `${initiativePath(initiativeId)}/drive`;
}

/**
 * One thread in an initiative's Drive view, as a shareable URL. The initiative
 * is the thread's scope, so the path needs nothing else; an empty id is the
 * Drive view itself.
 */
export function initiativeDriveSessionPath(initiativeId: string, sessionId: string): string {
  const drive = initiativeDrivePath(initiativeId);
  return sessionId ? `${drive}/${encodeURIComponent(sessionId)}` : drive;
}

/** Whether a path is an initiative's Drive view, which composes for its own thread. */
export function isInitiativeDrivePath(pathname: string): boolean {
  return /^\/initiatives\/[^/]+\/drive(\/[^/]+)?\/?$/.test(pathname);
}

/** The id a `/initiatives/:id` URL names — usually the shareable id, not the UUID — or null on the list, the suggestions and elsewhere. */
export function initiativeIdFromPath(pathname: string): string | null {
  if (pathname === INITIATIVE_SUGGESTIONS_PATH) return null;
  const match = pathname.match(INITIATIVE_PATH_RE);
  return match ? decodeSegment(match[1]) : null;
}

export function viewPath(viewId: string): string {
  return `/view/${encodeURIComponent(viewId)}`;
}

/**
 * The view a route is showing, or null on every other route.
 *
 * `pageFromPath` answers `home` for anything it does not recognise, so a view
 * route would otherwise light up the Home tab. Callers highlighting a tab ask
 * this first.
 */
export function viewIdFromPath(pathname: string): string | null {
  const match = pathname.match(VIEW_PATH_RE);
  return match ? decodeSegment(match[1]) : null;
}

/** The Memory page's tabs, in the order they are drawn. The map is the default. */
export const MEMORY_TABS = ["map", "records", "library", "health"] as const;
export type MemoryTab = (typeof MEMORY_TABS)[number];

const MEMORY_TAB_PATH_RE = /^\/memory\/(records|library|health)(?:\/|$)/;
const MEMORY_NODE_PATH_RE = /^\/memory\/map\/([^/]+)/;
const MEMORY_LIBRARY_SOURCE_PATH_RE = /^\/memory\/library\/([^/]+)/;
/** The browser's old home, kept so links and bookmarks into it still land. */
const LEGACY_KNOWLEDGE_PATH_RE = /^\/knowledge(?:\/([^/]+))?\/?$/;

/**
 * A Memory tab's URL; on the map, optionally with one record selected, and in
 * the reference library, optionally with one source open.
 */
export function memoryPath(tab: MemoryTab, nodeId?: string): string {
  if (tab === "library" && nodeId) return `/memory/library/${encodeURIComponent(nodeId)}`;
  if (tab !== "map") return `/memory/${tab}`;
  return nodeId ? `/memory/map/${encodeURIComponent(nodeId)}` : "/memory";
}

export function memoryTabFromPath(pathname: string): MemoryTab {
  const match = pathname.match(MEMORY_TAB_PATH_RE);
  return match ? (match[1] as MemoryTab) : "map";
}

/**
 * The record a `/memory/map/:nodeId` URL names, or null. Decoded through
 * `decodeSegment`, so a stray `%` reads as itself rather than throwing during
 * render.
 */
export function memoryNodeIdFromPath(pathname: string): string | null {
  const match = pathname.match(MEMORY_NODE_PATH_RE);
  return match ? decodeSegment(match[1]) : null;
}

/** The reference source a `/memory/library/:sourceId` URL opens, or null. */
export function memoryLibrarySourceFromPath(pathname: string): string | null {
  const match = pathname.match(MEMORY_LIBRARY_SOURCE_PATH_RE);
  return match ? decodeSegment(match[1]) : null;
}

/**
 * The search parameter that opens the reference library's add form on arrival.
 * The library removes it once the form is open, so reloading or going back does
 * not reopen a form the operator already closed.
 */
export const MEMORY_LIBRARY_ADD_PARAM = "add";

/** The reference library with its "Add a reference" form open. */
export function memoryAddReferencePath(): string {
  return `${memoryPath("library")}?${MEMORY_LIBRARY_ADD_PARAM}=reference`;
}

/**
 * The search parameter that opens one of the reference library's settings
 * dialogs on arrival; removed once open, like `MEMORY_LIBRARY_ADD_PARAM`.
 */
export const MEMORY_LIBRARY_SETTINGS_PARAM = "settings";

/** The reference library with its auto re-review settings open. */
export function memoryAutoRereviewPath(): string {
  return `${memoryPath("library")}?${MEMORY_LIBRARY_SETTINGS_PARAM}=auto-rereview`;
}

/** Where an old `/knowledge[/:nodeId]` URL now lives. */
export function memoryPathForLegacyKnowledge(pathname: string): string {
  const match = pathname.match(LEGACY_KNOWLEDGE_PATH_RE);
  return memoryPath("map", match?.[1] ? decodeSegment(match[1]) : undefined);
}

/**
 * The Machine page's tabs: what the machine's CPU and memory are rationed to,
 * who is working on it right now, and what its disk holds. Capacity is the
 * page's own root.
 */
export const MACHINE_TABS = ["capacity", "lanes", "floor", "disk", "tokens"] as const;
export type MachineTab = (typeof MACHINE_TABS)[number];

const MACHINE_TAB_PATH_RE = /^\/machine\/(lanes|floor|disk|tokens)(?:\/|$)/;

export function machinePath(tab: MachineTab): string {
  return tab === "capacity" ? "/machine" : `/machine/${tab}`;
}

export function machineTabFromPath(pathname: string): MachineTab {
  const match = pathname.match(MACHINE_TAB_PATH_RE);
  return match ? (match[1] as MachineTab) : "capacity";
}

export const WORKSPACES_TABS = ["workspaces", "instances"] as const;
export type WorkspacesTab = (typeof WORKSPACES_TABS)[number];

const WORKSPACES_TAB_PATH_RE = /^\/workspaces\/instances(?:\/|$)/;

/** A Workspaces page tab's URL. The workspace list is the page's own root. */
export function workspacesPath(tab: WorkspacesTab): string {
  return tab === "instances" ? "/workspaces/instances" : "/workspaces";
}

export function workspacesTabFromPath(pathname: string): WorkspacesTab {
  return WORKSPACES_TAB_PATH_RE.test(pathname) ? "instances" : "workspaces";
}

const WORKSPACE_DASHBOARD_PATH_RE = /^\/workspaces\/([^/]+)\/?$/;

/** One workspace's dashboard: where it stands, and what needs a person. */
export function workspaceDashboardPath(slug: string): string {
  return `/workspaces/${encodeURIComponent(slug)}`;
}

/**
 * The workspace a dashboard path names, or null for any other Workspaces URL.
 * `/workspaces/instances` is the Instances tab, so a workspace slugged
 * "instances" has no dashboard URL; tabs win because they shipped first.
 */
export function workspaceSlugFromPath(pathname: string): string | null {
  const match = pathname.match(WORKSPACE_DASHBOARD_PATH_RE);
  if (!match || WORKSPACES_TABS.some((tab) => workspacesPath(tab) === `/workspaces/${match[1]}`)) {
    return null;
  }
  return decodeSegment(match[1]);
}

const WORKSPACE_METRICS_PATH_RE = /^\/workspaces\/([^/]+)\/metrics\/?$/;

/** One workspace's Metrics page: is its test suite getting slower, and where? */
export function workspaceMetricsPath(slug: string): string {
  return `${workspaceDashboardPath(slug)}/metrics`;
}

/** The workspace a Metrics path names, or null for any other Workspaces URL. */
export function workspaceMetricsSlugFromPath(pathname: string): string | null {
  const match = pathname.match(WORKSPACE_METRICS_PATH_RE);
  return match ? decodeSegment(match[1]) : null;
}

export function pageFromPath(pathname: string): AppPage {
  if (pathname === "/" || pathname === "") return "home";
  if (pathname === "/chat" || pathname.startsWith("/chat/")) return "chat";
  if (pathname === "/console" || pathname.startsWith("/console/")) return "dashboard";
  if (pathname === "/work-items" || pathname.startsWith("/work-items/")) return "work-items";
  if (pathname === "/initiatives" || pathname.startsWith("/initiatives/")) return "initiatives";
  if (pathname === "/studio" || pathname.startsWith("/studio/")) return "studio";
  if (pathname === "/editor" || pathname.startsWith("/editor/")) return "editor";
  // The Queue became Machine's Lanes tab; `/queue` redirects, and reads as
  // Machine for the moment before it does.
  if (pathname === "/queue" || pathname.startsWith("/queue/")) return "machine";
  if (pathname === "/machine" || pathname.startsWith("/machine/")) return "machine";
  if (pathname === "/branch-triage" || pathname.startsWith("/branch-triage/")) {
    return "branch-triage";
  }
  if (pathname === "/review" || pathname.startsWith("/review/")) return "review";
  if (pathname === "/schedule") return "schedule";
  if (pathname === "/mcp" || pathname.startsWith("/mcp/")) return "mcp";
  if (pathname === "/memory" || pathname.startsWith("/memory/")) return "memory";
  if (pathname === "/knowledge" || pathname.startsWith("/knowledge/")) return "memory";
  if (pathname === "/workspaces" || pathname.startsWith("/workspaces/")) return "workspaces";
  if (pathname === "/instances" || pathname.startsWith("/instances/")) return "workspaces";
  // Ticket deep-links still live in the Console shell.
  if (pathname.startsWith("/tickets/")) return "dashboard";
  return "home";
}

export function pathForPage(page: AppPage): string {
  return PAGE_PATHS[page];
}

/**
 * The review page opened on one gate. Keyed by the approval id, not a list
 * position: positions shift as other gates resolve, an id does not.
 */
export function reviewPathForApproval(approval: { id: string; workspace_slug: string }): string {
  const params = new URLSearchParams({ approval: approval.id });
  if (approval.workspace_slug) params.set("workspace", approval.workspace_slug);
  return `${PAGE_PATHS.review}?${params.toString()}`;
}
