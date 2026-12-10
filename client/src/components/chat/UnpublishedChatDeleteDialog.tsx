/**
 * The question a chat delete stops to ask when the thread's branch holds
 * commits that neither the base nor any remote has.
 *
 * Deleting the thread removes its checkout and its row. The branch survives in
 * the repository, but nothing in loregarden names it afterwards, so the work
 * is easy to lose track of. The operator decides: keep the chat (and push or
 * land the branch), or delete it knowing where the commits are.
 */

import { useState, type ReactNode } from "react";

import type { ChatDeleteOutcome, UnpublishedChatCommits } from "../../lib/chatDeleteRefusal";
import { ConfirmDialog } from "../ui/ConfirmDialog";

type DeleteSession = (id: string, options?: { confirmUnpublished?: boolean }) => Promise<ChatDeleteOutcome>;

interface Pending extends UnpublishedChatCommits {
  id: string;
}

/**
 * `requestDelete` runs a delete, and opens the dialog if the server holds it.
 * Errors other than that hold reach the delete mutation's own error toast.
 */
export function useUnpublishedChatDelete(deleteSession: DeleteSession): {
  requestDelete: (id: string) => void;
  dialog: ReactNode;
} {
  const [pending, setPending] = useState<Pending | null>(null);
  const [isDeleting, setIsDeleting] = useState(false);

  const requestDelete = (id: string) => {
    deleteSession(id).then(
      (outcome) => {
        if (!outcome.deleted) setPending({ id, ...outcome.unpublished });
      },
      // silent-ok: deleteSession is a mutation with meta.errorTitle, so the
      // global mutation handler has already toasted this failure.
      () => undefined,
    );
  };

  const confirm = () => {
    if (!pending) return;
    setIsDeleting(true);
    deleteSession(pending.id, { confirmUnpublished: true })
      .then(
        () => setPending(null),
        // silent-ok: the mutation's global handler toasts the failure (an
        // uncommitted checkout, a removal that failed); the dialog closes so
        // the toast's reason is what the operator reads next.
        () => setPending(null),
      )
      .finally(() => setIsDeleting(false));
  };

  return {
    requestDelete,
    dialog: (
      <UnpublishedChatDeleteDialog
        pending={pending}
        isDeleting={isDeleting}
        onKeep={() => setPending(null)}
        onConfirm={confirm}
      />
    ),
  };
}

export function UnpublishedChatDeleteDialog({
  pending,
  isDeleting,
  onKeep,
  onConfirm,
}: {
  pending: UnpublishedChatCommits | null;
  isDeleting: boolean;
  onKeep: () => void;
  onConfirm: () => void;
}) {
  const commits = pending ? `${pending.commits} commit${pending.commits === 1 ? "" : "s"}` : "";
  return (
    <ConfirmDialog
      open={pending !== null}
      eyebrow="Chat"
      title="This chat has commits nowhere else"
      description={
        pending ? (
          <>
            <p>
              <code>{pending.branch}</code> has {commits} that the base branch and no remote hold.
            </p>
            <p>
              Deleting the chat removes its checkout. The branch stays in the repository, but nothing
              here will point at it again. To keep the work findable, keep the chat and push or land
              the branch first.
            </p>
          </>
        ) : null
      }
      confirmLabel="Delete chat anyway"
      pendingLabel="Deleting…"
      danger
      isSaving={isDeleting}
      onClose={onKeep}
      onConfirm={onConfirm}
    />
  );
}
