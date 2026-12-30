/**
 * The confirm before one saved text replaces the live prompt: its file's, or an older
 * version's. It says only what will be different afterwards.
 */

import { useMutation } from "@tanstack/react-query";

import type { StudioAgent } from "../../api/types";
import { describeError, errorStatus } from "../../state/toastStore";
import { useDismissedInFlightFailure } from "../../hooks/useDismissedInFlightFailure";
import { failureReason } from "../../lib/failureReason";
import { ConfirmDialog } from "../ui/ConfirmDialog";

/** A refusal is the server explaining itself; anything else is a failure to say plainly. */
function whyNot(error: unknown): string {
  return errorStatus(error) === 409 ? describeError(error) : `Nothing changed. ${failureReason(error)}`;
}

interface Props {
  open: boolean;
  agent: StudioAgent;
  title: string;
  confirmLabel: string;
  consequences: (string | null)[];
  /** The editor holds edits this would drop. */
  dirty: boolean;
  replace: () => Promise<unknown>;
  onDone: () => void;
  onClose: () => void;
}

export function AgentPromptReplaceDialog({
  open,
  agent,
  title,
  confirmLabel,
  consequences,
  dirty,
  replace,
  onDone,
  onClose,
}: Props) {
  // The dialog can be closed while the request is in flight; its failure is then a toast.
  const dismissed = useDismissedInFlightFailure(confirmLabel);
  const run = useMutation({
    meta: { suppressErrorToast: true },
    mutationFn: replace,
    onSuccess: () => {
      dismissed.forgetDismissal();
      onDone();
    },
    onError: (error) => {
      // Said already, so the next open starts clean.
      if (dismissed.reportIfDismissed(error)) run.reset();
    },
  });
  const refused = run.isError && errorStatus(run.error) === 409;
  const lines = [...consequences, dirty ? "Your unsaved changes are discarded." : null].filter(Boolean);
  return (
    <ConfirmDialog
      open={open}
      eyebrow={agent.name}
      title={title}
      description={
        <ul className="agent-replace-lines">
          {lines.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      }
      confirmLabel={run.isError && !refused ? "Try again" : confirmLabel}
      // The same request would be refused again.
      confirmBlocked={refused}
      isSaving={run.isPending}
      pendingLabel="Replacing…"
      errorText={run.isError ? whyNot(run.error) : null}
      onConfirm={() => run.mutate()}
      onClose={() => {
        // A reset would detach the request, and its failure would reach nobody.
        if (run.isPending) dismissed.noteDismissal();
        else run.reset();
        onClose();
      }}
    />
  );
}
