import { useQuery } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState } from "react";

import { usePolledReadFailure } from "../../hooks/usePolledReadFailure";
import { chatWaitApi, chatWaitKeys, type ChatWaitLog } from "../../api/chatWaitApi";
import type { ChatWait } from "../../lib/chatWait";
import { waitCommandOneLine } from "../../lib/chatWait";
import { formatBytes } from "../../lib/ticketOutputs";
import { IconCloseButton } from "../IconCloseButton";
import { Button } from "../ui/Button";
import { ModalShell } from "../ui/ModalShell";
import { StaleReadNotice } from "../ui/StaleReadNotice";
import { LoadFailed, NothingYet } from "../garden/GardenState";
import "./ChatWaitLogDialog.css";

/** The command is still writing, so the modal re-reads while it is open. */
const LOG_REFETCH_MS = 3_000;
/** Within this of the bottom counts as "following the end". */
const FOLLOW_SLACK_PX = 24;

function LogBody({ log }: { log: ChatWaitLog }) {
  if (!log.exists) {
    return (
      <NothingYet line title="Nothing written yet" action={null} />
    );
  }
  if (!log.text.trim()) {
    return <p className="lg-chat-wait-log-empty">The log is empty so far.</p>;
  }
  return (
    <pre className="lg-chat-wait-log" aria-label="Log output">
      {log.text}
    </pre>
  );
}

function LogStatus({ log, refreshing }: { log: ChatWaitLog; refreshing: boolean }) {
  const size = formatBytes(log.size_bytes);
  const extent = log.truncated ? `Showing the end of ${size}` : log.exists ? size : "No file yet";
  const live = log.status === "outstanding" ? `updates every ${LOG_REFETCH_MS / 1000}s` : `wait ${log.status.replace("_", " ")}`;
  return (
    <span className="lg-chat-wait-log-status" title={`${extent} · ${live}`}>
      {extent} · {live}
      {refreshing ? " · reading…" : ""}
    </span>
  );
}

/**
 * The waited command's log, read from its end and re-read while open: what a
 * push or a landing is doing now, without leaving the chat for a terminal.
 */
export function ChatWaitLogDialog({
  wait,
  open,
  onClose,
}: {
  wait: ChatWait;
  open: boolean;
  onClose: () => void;
}) {
  const query = useQuery({
    queryKey: chatWaitKeys.log(wait.id),
    queryFn: () => chatWaitApi.log(wait.id),
    enabled: open,
    // A settled wait's log stops growing; one read is the whole story.
    refetchInterval: (q) => (q.state.data && q.state.data.status !== "outstanding" ? false : LOG_REFETCH_MS),
    // The panel draws its own failure, with a retry.
    meta: { suppressErrorToast: true },
  });
  const log = query.data;
  const failure = usePolledReadFailure(query, wait.id, Boolean(log));
  // The body scrolls. Follow the end as the log grows, unless the reader
  // scrolled up to read.
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const followRef = useRef(true);
  useLayoutEffect(() => {
    const body = bodyRef.current;
    if (body && followRef.current) body.scrollTop = body.scrollHeight;
  }, [log?.text]);

  return (
    <ModalShell
      open={open}
      onDismiss={onClose}
      labelledBy="chat-wait-log-title"
      panelClassName="modal-panel-wide lg-chat-wait-log-panel"
    >
      <div className="modal-header">
        <div>
          <div className="state-label">Waiting on background work</div>
          <h2 id="chat-wait-log-title" className="modal-title">
            Log
          </h2>
          <p className="modal-subtitle lg-chat-wait-log-command" title={wait.command}>
            {waitCommandOneLine(wait.command)}
          </p>
        </div>
        <IconCloseButton onClick={onClose} />
      </div>
      {failure.blocking ? (
        // Outside the scroll region: its own buttons are the tab stops.
        <div className="modal-body">
          <LoadFailed line what="The log" error={failure.blocking.error} onRetry={query.refetch} />
        </div>
      ) : (
        <div
          ref={bodyRef}
          className="modal-body lg-chat-wait-log-body scroll-focus-ring"
          role="group"
          aria-label="The waited command's log"
          tabIndex={0}
          onScroll={(event) => {
            const el = event.currentTarget;
            followRef.current = el.scrollHeight - el.scrollTop - el.clientHeight <= FOLLOW_SLACK_PX;
          }}
        >
          {!log ? (
            <p className="lg-chat-wait-log-empty" role="status">
              Reading the log…
            </p>
          ) : (
            <>
              {failure.stale ? (
                <StaleReadNotice
                  lead="This log may be out of date — the last re-read failed."
                  error={failure.stale.error}
                  fallback="The log could not be re-read."
                />
              ) : null}
              <LogBody log={log} />
            </>
          )}
        </div>
      )}
      <div className="modal-footer lg-chat-wait-log-footer">
        <span className="lg-chat-wait-log-path" title={wait.log_path}>
          {wait.log_path}
        </span>
        {log ? <LogStatus log={log} refreshing={query.isFetching} /> : null}
      </div>
    </ModalShell>
  );
}

/** "Open log" for a wait card, with the dialog it opens. */
export function ChatWaitLogButton({ wait }: { wait: ChatWait }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant="secondary" compact onClick={() => setOpen(true)}>
        Open log
      </Button>
      <ChatWaitLogDialog wait={wait} open={open} onClose={() => setOpen(false)} />
    </>
  );
}
