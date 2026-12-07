/**
 * Removing a repo from a workspace's reference catalog.
 *
 * The catalog is the list the repo *exists* in, so it is where one is
 * destroyed. `ReferenceReposSection`'s per-session `Detach <slug>` is a
 * different action on a different list and is unchanged — which is why this
 * control's accessible name carries "from the catalog": an operator reading the
 * accessibility tree would otherwise confuse the two.
 *
 * Its own file because `ReferenceRepos.tsx` is already long, and because the
 * clone choice is state the picker has no other reason to hold.
 */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "../../api/client";
import type { ReferenceRepo } from "../../api/types";
import { describeError } from "../../state/toastStore";
import { Button } from "../ui/Button";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { Input } from "../ui/Input";

export function ReferenceRepoDelete({
  repo,
  workspaceSlug,
  selectedIds,
  onChange,
  disabled = false,
}: {
  repo: ReferenceRepo;
  workspaceSlug: string;
  selectedIds: string[];
  onChange: (ids: string[]) => void;
  disabled?: boolean;
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  // Default unchecked, and kept across a failed attempt so a retry means what
  // the first try meant. One instance of this component per repo, so it never
  // carries a ticked box over to a different one: the clone is re-fetchable and
  // arming its removal is a choice made per repo.
  const [removeClone, setRemoveClone] = useState(false);

  const remove = useMutation({
    // The dialog keeps the failure inline beside the clone checkbox the
    // operator may want to change; the global toast would duplicate it.
    meta: { suppressErrorToast: true },
    mutationFn: () => api.deleteReferenceRepo(repo.id, removeClone),
    onSuccess: () => {
      setOpen(false);
      void qc.invalidateQueries({ queryKey: ["reference-repos", workspaceSlug] });
      // Only the deleted id, and only when it was ticked: a filter applied
      // unconditionally rewrites the composed session's selection on every
      // delete, and leaving it in holds an id that no longer exists.
      if (selectedIds.includes(repo.id)) {
        onChange(selectedIds.filter((id) => id !== repo.id));
      }
    },
  });

  const cloneId = `repo-clone-${repo.id}`;

  return (
    <>
      <Button
        variant="secondary"
        compact
        disabled={disabled}
        aria-label={`Delete ${repo.slug} from the catalog`}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen(true)}
      >
        Delete
      </Button>
      <ConfirmDialog
        open={open}
        eyebrow="Reference catalog"
        title={`Delete ${repo.slug} from the catalog?`}
        description={
          <p>
            It leaves this workspace&apos;s catalog and no new session can scope against it.
            Ticket studio sessions that referenced it stay readable.
          </p>
        }
        confirmLabel={`Delete ${repo.slug}`}
        pendingLabel={`Deleting ${repo.slug}…`}
        errorText={remove.error ? describeError(remove.error, "the delete request failed") : null}
        danger
        isSaving={remove.isPending}
        onClose={() => {
          setOpen(false);
          remove.reset();
        }}
        onConfirm={() => remove.mutate()}
      >
        <label className="studio-card-hint" htmlFor={cloneId}>
          <Input
            id={cloneId}
            type="checkbox"
            checked={removeClone}
            disabled={remove.isPending}
            onChange={(event) => setRemoveClone(event.target.checked)}
          />{" "}
          Also delete the clone at {repo.local_path}
        </label>
      </ConfirmDialog>
    </>
  );
}
