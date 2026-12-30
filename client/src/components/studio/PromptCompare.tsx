/** The live text of an agent or a skill beside the file it came from, and the one way to put the file's back. */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { useHeldFailure } from "../../hooks/useHeldFailure";
import { LoadFailed } from "../garden/GardenState";
import { Button } from "../ui/Button";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { PromptDiffView } from "./PromptDiffView";
import { PROMPT_SOURCES, promptKeys, refreshPrompt, updatesEffect, type PromptRecord } from "./promptRecord";
import { PromptReplaceDialog } from "./PromptReplaceDialog";

interface Props {
  record: PromptRecord;
  /** The editor holds edits replacing the prompt would drop. */
  dirty: boolean;
  /** The live text is its file's now, so there is nothing left to compare. */
  onReplaced: () => void;
}

export function PromptCompare({ record, dirty, onReplaced }: Props) {
  const client = useQueryClient();
  const source = PROMPT_SOURCES[record.kind];
  const [confirming, setConfirming] = useState(false);
  const comparison = useQuery({
    // The failure is drawn where the comparison would be.
    meta: { suppressErrorToast: true },
    queryKey: promptKeys.file(record),
    queryFn: () => source.compare(record.slug),
  });
  const failure = useHeldFailure(comparison, record.slug);
  const data = comparison.data;
  if (!data) {
    return failure ? (
      <LoadFailed what="Its file" error={failure.error} onRetry={comparison.refetch} />
    ) : (
      <PaneSkeleton variant="block" label="Loading its file…" />
    );
  }
  const edited = data.state === "edited";
  return (
    <>
      <PromptDiffView
        label="Live prompt and its file"
        before={data.live_text}
        after={data.file_text}
        beforeLabel="Live now"
        afterLabel={<span className="agent-record-mono">{data.role_file}</span>}
        afterAction={
          <Button
            variant="primary"
            compact
            aria-haspopup="dialog"
            aria-expanded={confirming}
            onClick={() => setConfirming(true)}
          >
            Use the file’s version
          </Button>
        }
      />
      <PromptReplaceDialog
        open={confirming}
        record={record}
        title="Use the file’s version?"
        confirmLabel="Use the file’s version"
        dirty={dirty}
        consequences={[
          "The next run uses the file’s text.",
          data.file_cut
            ? `${data.file_cut.toLocaleString()} ${data.file_cut === 1 ? "character" : "characters"} at its end will be cut off before an agent reads it.`
            : null,
          edited ? "The edits made here stay in version history only." : null,
          updatesEffect(record, data.file_text, data.file_text),
        ]}
        replace={() => source.adoptFile(record.slug)}
        onDone={() => {
          setConfirming(false);
          void refreshPrompt(client, record).then(onReplaced);
        }}
        onClose={() => setConfirming(false)}
      />
    </>
  );
}
