import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "../../api/client";
import type { LinkedInitiative, UnlinkResult } from "../../api/referenceLibraryApi";
import { describeError, pushToast } from "../../state/toastStore";
import { Button } from "../ui/Button";

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** What an unlink did, in the words the operator reads back. */
function unlinkSummary(result: UnlinkResult): string {
  return (
    `Unlinked ${result.initiative}: ${plural(result.removed.length, "ticket")} left it` +
    (result.kept.length > 0 ? `; ${result.kept.length} stayed, held by another source` : "") +
    "."
  );
}

/**
 * Unlink one initiative from a source, after a confirm that says which tickets
 * leave it. Used on the source's detail and on its row in the library list, so
 * both refresh: the row's chips and the detail's list come from different queries.
 */
export function InitiativeUnlink({
  sourceId,
  initiative,
  onUnlinked,
}: {
  sourceId: string;
  initiative: LinkedInitiative;
  onUnlinked: (message: string) => void;
}) {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const unlink = useMutation({
    mutationFn: () => api.unlinkSourceInitiative(sourceId, initiative.id),
    onSuccess: (result) => {
      setConfirming(false);
      onUnlinked(unlinkSummary(result));
      void queryClient.invalidateQueries({ queryKey: ["reference-source", sourceId] });
      void queryClient.invalidateQueries({ queryKey: ["reference-library"] });
    },
    onError: (error) =>
      pushToast({ tone: "error", title: "Could not unlink the initiative", message: describeError(error) }),
  });

  if (!confirming) {
    return (
      <Button
        variant="plain"
        compact
        className="rl-unlink"
        aria-label={`Unlink ${initiative.external_id}`}
        onClick={() => setConfirming(true)}
      >
        Unlink…
      </Button>
    );
  }
  return (
    <span className="rl-confirm" role="group" aria-label={`Unlink ${initiative.external_id}?`}>
      <span>
        The {plural(initiative.members_added, "ticket")} this link added leave {initiative.external_id}; tickets added
        by hand or by another source stay.
      </span>
      <Button variant="secondary" compact disabled={unlink.isPending} onClick={() => unlink.mutate()}>
        {unlink.isPending ? "Unlinking…" : "Unlink"}
      </Button>
      <Button variant="plain" compact disabled={unlink.isPending} onClick={() => setConfirming(false)}>
        Cancel
      </Button>
    </span>
  );
}
