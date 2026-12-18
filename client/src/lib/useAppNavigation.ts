import { useLocation, useParams } from "react-router-dom";

import { useTicketRefStore } from "../state/ticketRefStore";
import { getRouterNavigate } from "./routerBridge";
import {
  artifactTabFromPath,
  canonicalArtifactTab,
  DEFAULT_ARTIFACT_TAB,
  INITIATIVE_SUGGESTIONS_PATH,
  initiativePath,
  isStudioSection,
  memoryPath,
  pageFromPath,
  pathForPage,
  reviewPathForApproval,
  studioPath,
  studioResourceFromPath,
  studioResourcePath,
  studioSectionFromPath,
  ticketIdFromPath,
  ticketPath,
  ticketUuidForRef,
  type AppPage,
  type ArtifactTab,
  type StudioSection,
} from "./appNavigation";
import { recordFocusIntent } from "./focusIntent";
import { chatSessionPath } from "./homeBaxter";

export type { AppPage, ArtifactTab, StudioSection } from "./appNavigation";
export {
  artifactTabFromPath,
  canonicalArtifactTab,
  DEFAULT_ARTIFACT_TAB,
  INITIATIVE_SUGGESTIONS_PATH,
  initiativeDrivePath,
  initiativeIdFromPath,
  initiativePath,
  isInitiativeDrivePath,
  isTicketChatPath,
  isArtifactTab,
  isStudioNewResource,
  isStudioSection,
  pageFromPath,
  pathForPage,
  reviewPathForApproval,
  studioAgentNewPath,
  studioAgentPath,
  studioPath,
  studioResourceFromPath,
  studioResourcePath,
  studioSectionFromPath,
  studioTicketSessionNewPath,
  studioTicketSessionPath,
  studioWorkflowNewPath,
  studioWorkflowPath,
  ticketIdFromPath,
  ticketPath,
  ticketUuidForRef,
} from "./appNavigation";

export function navigateToPage(page: AppPage, replace = false) {
  const navigate = getRouterNavigate();
  if (!navigate) return;
  navigate(pathForPage(page), { replace });
}

export function navigateToReferenceSource(sourceId: string, replace = false) {
  const navigate = getRouterNavigate();
  if (!navigate) return;
  // The one site with no event to read `currentTarget` from. Stamping
  // `document.activeElement` is sound here because its only caller is a chat
  // action button that stays mounted across the navigation; a `<Link>` would
  // not, which is why the other eight sites pass their own element. Stamped
  // after the guard above, so a navigation that never happened leaves no live
  // intent for whatever mounts next.
  recordFocusIntent(sourceId, document.activeElement as HTMLElement | null);
  navigate(memoryPath("library", sourceId), { replace });
}

/** One Baxter thread, in the archive of `scope` (a workspace slug or a global scope). */
export function navigateToChatSession(scope: string, sessionId: string, replace = false) {
  const navigate = getRouterNavigate();
  if (!navigate) return;
  navigate(chatSessionPath(scope, sessionId), { replace });
}

export function navigateToInitiative(initiativeId: string, replace = false) {
  const navigate = getRouterNavigate();
  if (!navigate) return;
  navigate(initiativePath(initiativeId), { replace });
}

export function navigateToInitiativeSuggestions() {
  const navigate = getRouterNavigate();
  if (!navigate) return;
  navigate(INITIATIVE_SUGGESTIONS_PATH);
}

export function navigateToStudio(section: StudioSection = "agents", replace = false) {
  const navigate = getRouterNavigate();
  if (!navigate) return;
  navigate(studioPath(section), { replace });
}

export function navigateToStudioResource(
  section: StudioSection,
  resourceId: string,
  replace = false,
) {
  const navigate = getRouterNavigate();
  if (!navigate) return;
  navigate(studioResourcePath(section, resourceId), { replace });
}

export function navigateToStudioAgent(slug: string, replace = false) {
  navigateToStudioResource("agents", slug, replace);
}

export function navigateToStudioAgentNew(replace = false) {
  navigateToStudioResource("agents", "new", replace);
}

export function navigateToStudioWorkflow(slug: string, replace = false) {
  navigateToStudioResource("workflows", slug, replace);
}

export function navigateToStudioWorkflowNew(replace = false) {
  navigateToStudioResource("workflows", "new", replace);
}

export function navigateToStudioTicketSession(sessionId: string, replace = false) {
  navigateToStudioResource("tickets", sessionId, replace);
}

export function navigateToStudioTicketSessionNew(replace = false) {
  navigateToStudioResource("tickets", "new", replace);
}

export function navigateToTicket(
  ticketId: string,
  options?: { tab?: ArtifactTab; replace?: boolean },
) {
  const navigate = getRouterNavigate();
  if (!navigate) return;
  navigate(ticketPath(ticketId, options?.tab ?? DEFAULT_ARTIFACT_TAB), { replace: options?.replace ?? false });
}

/** The review page opened on one gate (an inbox card's Playtest button). */
export function navigateToReview(approval: { id: string; workspace_slug: string }) {
  const navigate = getRouterNavigate();
  if (!navigate) return;
  navigate(reviewPathForApproval(approval));
}

export function navigateToTicketTab(ticketId: string, tab: ArtifactTab, replace = false) {
  navigateToTicket(ticketId, { tab, replace });
}

export function useAppPage(): AppPage {
  const { pathname } = useLocation();
  return pageFromPath(pathname);
}

/** The open ticket's UUID, from a `/tickets/:ticketId` route param.
 *
 * The param is usually the shareable id; see `ticketIdFromPath`.
 */
export function useTicketIdFromRoute(): string | null {
  const { ticketId } = useParams<{ ticketId?: string }>();
  const uuidByRef = useTicketRefStore((s) => s.uuidByRef);
  return ticketId ? ticketUuidForRef(ticketId, uuidByRef) : null;
}

/** The open ticket's UUID, for chrome that sits outside the ticket route. */
export function useTicketIdFromPath(): string | null {
  const { pathname } = useLocation();
  const uuidByRef = useTicketRefStore((s) => s.uuidByRef);
  return ticketIdFromPath(pathname, uuidByRef);
}

export function useArtifactTabFromRoute(defaultTab: ArtifactTab = DEFAULT_ARTIFACT_TAB): ArtifactTab {
  const { pathname } = useLocation();
  const { artifactTab } = useParams<{ artifactTab?: string }>();
  const fromParam = canonicalArtifactTab(artifactTab);
  if (fromParam) return fromParam;
  return artifactTabFromPath(pathname) ?? defaultTab;
}

export function useStudioSectionFromRoute(): StudioSection {
  const { pathname } = useLocation();
  const { studioSection } = useParams<{ studioSection?: string }>();
  if (studioSection && isStudioSection(studioSection)) return studioSection;
  return studioSectionFromPath(pathname);
}

export function useStudioResourceFromRoute(): string | null {
  const { pathname } = useLocation();
  const { resourceId } = useParams<{ resourceId?: string }>();
  return resourceId ?? studioResourceFromPath(pathname);
}

export function useAppNavigation() {
  const appPage = useAppPage();
  const ticketId = useTicketIdFromRoute();
  const artifactTab = useArtifactTabFromRoute();
  const studioSection = useStudioSectionFromRoute();
  const studioResourceId = useStudioResourceFromRoute();
  return {
    appPage,
    ticketId,
    artifactTab,
    studioSection,
    studioResourceId,
    navigateToPage,
    navigateToStudio,
    navigateToStudioAgent,
    navigateToStudioAgentNew,
    navigateToStudioWorkflow,
    navigateToStudioWorkflowNew,
    navigateToStudioTicketSession,
    navigateToStudioTicketSessionNew,
    navigateToTicket,
    navigateToTicketTab,
  };
}
