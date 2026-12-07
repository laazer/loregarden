import { useQuery } from "@tanstack/react-query";

import type { CommitRef } from "../../api/versionApi";
import { versionApi } from "../../api/versionApi";
import { usePolledReadFailure } from "../../hooks/usePolledReadFailure";
import { clientStatus, pageCommit, serverStatus, type PartStatus } from "../../lib/runningVersion";
import { formatRelativeAge } from "../../lib/timestamps";
import { describeError } from "../../state/toastStore";
import { IconCloseButton } from "../IconCloseButton";
import { Button } from "../ui/Button";
import { ModalShell } from "../ui/ModalShell";
import { StaleReadNotice } from "../ui/StaleReadNotice";
import "./VersionsModal.css";

/** While open, a reload in progress is worth watching; closed, nothing polls. */
const REFRESH_MS = 10_000;

function Commit({ commit }: { commit: CommitRef | null }) {
  if (!commit) return <>unknown</>;
  return (
    <>
      <code className="versions-sha">{commit.short}</code> {commit.subject}
    </>
  );
}

function Status({ status }: { status: PartStatus }) {
  return <span className={`versions-status versions-status--${status.tone}`}>{status.text}</span>;
}

/**
 * Machine → Versions…: "has the server, and this page, picked up what landed?"
 *
 * The server half is the commit the process booted on, which is not the
 * checkout's head: follow-main moves the checkout on every tick but reloads
 * only for `server/` changes, once runs are idle. The page half is the commit
 * this tab was served at; an open tab keeps old modules until it is reloaded.
 */
export function VersionsModal({ onClose }: { onClose: () => void }) {
  const commit = pageCommit();
  const loadedAt = new Date(performance.timeOrigin).toISOString();
  const version = useQuery({
    queryKey: ["running-version", commit],
    queryFn: () => versionApi.running(commit),
    refetchInterval: REFRESH_MS,
  });
  const data = version.data;
  const failure = usePolledReadFailure(version, commit, data !== undefined);

  return (
    <ModalShell open onDismiss={onClose} labelledBy="versions-modal-title" panelClassName="versions-modal-panel">
      <div className="modal-header">
        <div>
          <div className="state-label">Machine</div>
          <h2 id="versions-modal-title" className="modal-title">
            Versions
          </h2>
          <p className="modal-subtitle">Whether the server and this page are running what main has.</p>
        </div>
        <IconCloseButton onClick={onClose} />
      </div>
      <div className="modal-body versions-modal-body" aria-busy={version.isFetching}>
        {failure.blocking ? (
          <div className="versions-error" role="alert">
            <span>{describeError(failure.blocking.error, "The versions did not load.")}</span>
            <Button variant="secondary" compact onClick={() => void version.refetch()} disabled={version.isFetching}>
              Try again
            </Button>
          </div>
        ) : null}
        {failure.stale ? (
          <StaleReadNotice
            lead="These versions may be out of date —"
            error={failure.stale.error}
            fallback="The server did not answer."
          />
        ) : null}
        {!data && version.isPending ? (
          <p className="modal-hint" role="status">
            Checking…
          </p>
        ) : null}
        {data ? (
          <>
            <section className="versions-part" aria-labelledby="versions-server">
              <h3 id="versions-server" className="versions-part-title">
                Server
              </h3>
              <dl className="versions-dl">
                <dt>Status</dt>
                <dd>
                  <Status status={serverStatus(data)} />
                </dd>
                <dt>Running</dt>
                <dd>
                  <Commit commit={data.server.running} />
                  {data.booted_at ? (
                    <span className="versions-when"> · booted {formatRelativeAge(data.booted_at)}</span>
                  ) : null}
                </dd>
                <dt>Main</dt>
                <dd>{data.main ? <Commit commit={data.main} /> : `unknown: ${data.main_error}`}</dd>
              </dl>
            </section>
            <section className="versions-part" aria-labelledby="versions-client">
              <h3 id="versions-client" className="versions-part-title">
                This page
              </h3>
              <dl className="versions-dl">
                <dt>Status</dt>
                <dd>
                  <Status status={clientStatus(commit, data.client)} />
                </dd>
                <dt>Loaded</dt>
                <dd>
                  <Commit commit={data.client?.running ?? null} />
                  <span className="versions-when"> · {formatRelativeAge(loadedAt)}</span>
                </dd>
              </dl>
              {(data.client?.behind ?? 0) > 0 || !commit ? (
                <Button variant="primary" compact onClick={() => window.location.reload()}>
                  Reload this page
                </Button>
              ) : null}
            </section>
          </>
        ) : null}
      </div>
    </ModalShell>
  );
}
