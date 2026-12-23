import type { ReactNode } from "react";

import {
  DEFAULT_ARTIFACT_TAB,
  navigateToPage,
  navigateToReferenceSource,
  navigateToReview,
  navigateToStudio,
  navigateToStudioAgent,
  navigateToStudioWorkflow,
  navigateToTicket,
  type ArtifactTab,
} from "../../../lib/useAppNavigation";
import { useUiStore } from "../../../state/uiStore";
import { peekTicket } from "../../../state/ticketPeekStore";
import { Button } from "../../ui/Button";
import { useResourceNavigation } from "./resourceNavigation";

function ArrowIcon() {
  return (
    <svg
      width="12"
      height="12"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      aria-hidden
    >
      <path d="M7 17 17 7M8 7h9v9" />
    </svg>
  );
}

function ResourceActionButton({
  label,
  onClick,
  compact = false,
  children,
}: {
  label: string;
  onClick: () => void;
  compact?: boolean;
  children?: ReactNode;
}) {
  // Every button built here leaves the current screen. On a surface with
  // nowhere to go — a Flex View pane, whose route is the composed view itself —
  // that is a control that would tear down every other pane to show one ticket.
  // Gated here rather than in each of the seven exports below, so none of them
  // can forget it and a new one inherits the behaviour. See `resourceNavigation`.
  const canNavigate = useResourceNavigation();
  if (!canNavigate) return null;

  return (
    <button
      type="button"
      className={[
        "lg-primitive-resource-btn",
        compact ? "lg-primitive-resource-btn--compact" : null,
      ]
        .filter(Boolean)
        .join(" ")}
      aria-label={label}
      title={label}
      onClick={(event) => {
        event.stopPropagation();
        onClick();
      }}
    >
      <span className="lg-primitive-resource-btn-label">{children ?? label}</span>
      <ArrowIcon />
    </button>
  );
}

/** The review page on one stage gate, with the build to run beside its criteria. */
export function OpenReviewButton({
  approval,
}: {
  approval: { id: string; workspace_slug: string; stage_key: string };
}) {
  return (
    <ResourceActionButton
      label={approval.stage_key === "playtest" ? "Playtest" : "Open in Review"}
      onClick={() => navigateToReview(approval)}
      compact
    />
  );
}

export function OpenTicketButton({
  ticketId,
  label = "Open ticket",
  compact,
  tab = DEFAULT_ARTIFACT_TAB,
}: {
  ticketId: string;
  label?: string;
  compact?: boolean;
  tab?: ArtifactTab;
}) {
  return (
    <ResourceActionButton
      label={label}
      compact={compact}
      onClick={() => navigateToTicket(ticketId, { tab })}
    />
  );
}

/**
 * A ticket's name that opens it: the inline twin of `OpenTicketButton`, for a
 * line that names several tickets ("Waiting on lg-x-1, lg-x-2"). Disarmed the
 * same way: on a surface with nowhere to go it is the name, as text.
 */
export function TicketNameLink({
  ticketId,
  className,
  title,
  children,
}: {
  ticketId: string;
  className?: string;
  title?: string;
  children: ReactNode;
}) {
  const canNavigate = useResourceNavigation();
  if (!canNavigate) {
    return (
      <span className={className} title={title}>
        {children}
      </span>
    );
  }
  return (
    <Button
      variant="plain"
      className={className}
      title={title}
      onClick={(event) => {
        event.stopPropagation();
        peekTicket(ticketId);
      }}
    >
      {children}
    </Button>
  );
}

export function OpenReferenceSourceButton({ sourceId, name }: { sourceId: string; name: string }) {
  return (
    <ResourceActionButton
      label={`Open ${name || "the source"} in the reference library`}
      onClick={() => navigateToReferenceSource(sourceId)}
    >
      Open source
    </ResourceActionButton>
  );
}

export function OpenAgentStudioButton({ slug }: { slug: string }) {
  return (
    <ResourceActionButton
      label="Open in Agent Studio"
      onClick={() => navigateToStudioAgent(slug)}
    />
  );
}

export function OpenWorkflowStudioButton({ slug }: { slug: string }) {
  return (
    <ResourceActionButton
      label="Open in Workflow Studio"
      onClick={() => navigateToStudioWorkflow(slug)}
    />
  );
}

export function OpenGateStudioButton() {
  return (
    <ResourceActionButton
      label="Open Gate Studio"
      onClick={() => navigateToStudio("gates")}
    />
  );
}

export function OpenIdeButton({ workspaceSlug }: { workspaceSlug?: string } = {}) {
  const setEditorWorkspace = useUiStore((state) => state.setEditorWorkspace);
  return (
    <ResourceActionButton
      label="Open IDE"
      onClick={() => {
        if (workspaceSlug) setEditorWorkspace(workspaceSlug);
        navigateToPage("editor");
      }}
    />
  );
}

/** Jump straight to a workspace file in the Editor page. */
export function OpenEditorFileButton({
  path,
  workspaceSlug,
  label,
  compact,
}: {
  path: string;
  workspaceSlug?: string;
  label?: string;
  compact?: boolean;
}) {
  const openEditorFile = useUiStore((state) => state.openEditorFile);
  const editorWorkspace = useUiStore((state) => state.editorWorkspace);
  const workspace = useUiStore((state) => state.workspace);
  const resolvedWorkspace =
    workspaceSlug ||
    editorWorkspace ||
    (workspace && workspace !== "all" ? workspace : "");
  const actionLabel = label ?? `Open ${path} in editor`;

  return (
    <ResourceActionButton
      label={actionLabel}
      compact={compact}
      onClick={() => {
        if (!resolvedWorkspace) {
          navigateToPage("editor");
          return;
        }
        openEditorFile(resolvedWorkspace, path);
      }}
    >
      Open in editor
    </ResourceActionButton>
  );
}

export function OpenBranchTriageButton({
  workspaceSlug,
  branch,
}: {
  workspaceSlug: string;
  branch: string;
}) {
  const setWorkspace = useUiStore((state) => state.setBranchTriageWorkspaceSlug);
  const setBranch = useUiStore((state) => state.setBranchTriageBranch);
  return (
    <ResourceActionButton
      label="Open branch triage"
      onClick={() => {
        setWorkspace(workspaceSlug);
        setBranch(branch);
        navigateToPage("branch-triage");
      }}
    />
  );
}
