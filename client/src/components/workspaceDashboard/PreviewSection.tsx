import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import {
  workspaceDashboardApi,
  workspaceDashboardKeys,
  type WorkspacePreviewState,
  type WorkspacePreviewStatus,
} from "../../api/workspaceDashboardApi";
import { usePolledReadFailure } from "../../hooks/usePolledReadFailure";
import { Button } from "../ui/Button";
import { StaleReadNotice } from "../ui/StaleReadNotice";
import { isAppItself, safeEmbedUrl } from "../views/primitives/embedUrl";
import { WebEmbedFrame } from "../views/primitives/WebEmbedFrame";
import { DashboardSection } from "./DashboardSection";
import { AppItselfNotice, CheckAgainButton, ConfigError, NotRunning, NotSetUp } from "./PreviewStates";
import { useCheckAgain, type CheckAgain } from "./useCheckAgain";

/** Not running is the normal case; this is how soon a started dev server shows up. */
const IDLE_POLL_MS = 5_000;
/** While running, a dead server shows in the frame at once; the label can lag. */
const REACHABLE_POLL_MS = 30_000;

/**
 * The workspace's own dev server, on another loopback port. It needs its own
 * origin to load its modules (Vite refuses `Origin: null`); `isAppItself`
 * keeps that origin from ever being the app's.
 */
const PREVIEW_SANDBOX = "allow-scripts allow-same-origin allow-forms";

const REFUSED_URL = "This URL cannot be embedded — https is allowed from any host, http only from localhost.";

const STATE_LABELS: Record<WorkspacePreviewState, string> = {
  reachable: "Running",
  unreachable: "Not running",
  unconfigured: "Not set up",
  invalid: "Config error",
};

const SECTION_ID = "wsd-preview";
const HEADING_ID = `${SECTION_ID}-heading`;

export interface PreviewSectionProps {
  workspaceSlug: string;
}

/**
 * The frame to show for `status`, given the one already showing.
 *
 * A frame survives a drop to unreachable at the same URL: a dev-server restart
 * drops the port for a second or two, and unmounting would throw away the
 * operator's state inside the app. Anything else that is not an embeddable
 * reachable URL takes the frame away.
 */
function frameFor(status: WorkspacePreviewStatus | undefined, current: string | null): string | null {
  if (status === undefined) return current;
  if (status.state === "reachable") {
    const src = safeEmbedUrl(status.url);
    return src !== null && !isAppItself(src) ? src : null;
  }
  if (status.state === "unreachable" && current !== null && safeEmbedUrl(status.url) === current) return current;
  return null;
}

/**
 * "What does the app this workspace's agents are editing look like right now,
 * and is its dev server even up?" (design e07357d5, D1–D15).
 *
 * The URL is the repository's `.loregarden/preview.yaml`; the server probes it.
 * Not set up and Not running are the common answers, so they read as next
 * steps, not errors; only a file that cannot be used is one.
 */
export function PreviewSection({ workspaceSlug }: PreviewSectionProps) {
  const query = useQuery({
    queryKey: workspaceDashboardKeys.preview(workspaceSlug),
    queryFn: () => workspaceDashboardApi.preview(workspaceSlug),
    refetchInterval: (current) =>
      current.state.data?.state === "reachable" ? REACHABLE_POLL_MS : IDLE_POLL_MS,
  });
  const status = query.data;

  const [frameUrl, setFrameUrl] = useState<string | null>(null);
  const nextFrame = frameFor(status, frameUrl);
  if (nextFrame !== frameUrl) setFrameUrl(nextFrame);

  const [reloads, setReloads] = useState(0);
  const failure = usePolledReadFailure(query, workspaceSlug, nextFrame !== null);
  const check = useCheckAgain(query.refetch, HEADING_ID);

  const refused = status?.state === "reachable" && safeEmbedUrl(status.url) === null;
  const label = status ? STATE_LABELS[refused ? "invalid" : status.state] : undefined;

  return (
    <DashboardSection
      id={SECTION_ID}
      title="Preview"
      count={label === undefined ? undefined : <span role="status">{label}</span>}
      actions={
        nextFrame !== null ? (
          <Button variant="secondary" compact onClick={() => setReloads((count) => count + 1)}>
            Reload preview
          </Button>
        ) : null
      }
      queries={[
        {
          isPending: query.isPending,
          isError: failure.blocking !== null,
          error: failure.blocking?.error,
          isFetching: query.isFetching,
          refetch: query.refetch,
        },
      ]}
      errorTitle="Could not read the preview status"
      empty={false}
      emptyMessage={null}
      skeletonRows={1}
    >
      {nextFrame !== null ? (
        <>
          {failure.stale ? (
            <StaleReadNotice
              lead="The preview status may be out of date — the last re-read failed."
              error={failure.stale.error}
              fallback="The server did not answer."
            />
          ) : null}
          {status?.state === "unreachable" ? (
            <p className="wsd-note">
              Nothing is answering at {status.url} right now. The frame keeps the last page it loaded.{" "}
              <CheckAgainButton check={check} />
            </p>
          ) : null}
          <div className="wsd-preview-frame">
            <WebEmbedFrame key={`${nextFrame}:${reloads}`} src={nextFrame} sandbox={PREVIEW_SANDBOX} />
          </div>
        </>
      ) : (
        <PreviewState status={status} workspaceSlug={workspaceSlug} check={check} />
      )}
    </DashboardSection>
  );
}

/** Every state that shows no frame. */
function PreviewState({
  status,
  workspaceSlug,
  check,
}: {
  status: WorkspacePreviewStatus | undefined;
  workspaceSlug: string;
  check: CheckAgain;
}) {
  if (status === undefined) return null;
  switch (status.state) {
    case "unconfigured":
      return <NotSetUp workspaceSlug={workspaceSlug} />;
    case "unreachable":
      return <NotRunning url={status.url} check={check} />;
    case "invalid":
      return <ConfigError configPath={status.config_path} error={status.error} check={check} />;
    case "reachable": {
      const src = safeEmbedUrl(status.url);
      if (src === null) return <ConfigError configPath={status.config_path} error={REFUSED_URL} check={check} />;
      return <AppItselfNotice src={src} />;
    }
  }
}
