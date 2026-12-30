/** The prompt an agent runs on beside the file it came from, and the one way to put the file's back. */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, type StudioAgent } from "../../api/client";
import { useHeldFailure } from "../../hooks/useHeldFailure";
import { LoadFailed } from "../garden/GardenState";
import { Button } from "../ui/Button";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { AgentPromptReplaceDialog } from "./AgentPromptReplaceDialog";
import { PromptDiffView } from "./PromptDiffView";
import { refreshAgent, updatesEffect } from "./roleFile";

interface Props {
  agent: StudioAgent;
  /** The editor holds edits replacing the prompt would drop. */
  dirty: boolean;
  /** The live prompt is its file's now, so there is nothing left to compare. */
  onReplaced: () => void;
}

export function AgentPromptCompare({ agent, dirty, onReplaced }: Props) {
  const client = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const comparison = useQuery({
    // The failure is drawn where the comparison would be.
    meta: { suppressErrorToast: true },
    queryKey: ["studio-agent-role-file", agent.slug],
    queryFn: () => api.studioAgentRoleFile(agent.slug),
  });
  const failure = useHeldFailure(comparison, agent.slug);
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
      <AgentPromptReplaceDialog
        open={confirming}
        agent={agent}
        title="Use the file’s version?"
        confirmLabel="Use the file’s version"
        dirty={dirty}
        consequences={[
          "The next run uses the file’s text.",
          edited ? "The edits made here stay in version history only." : null,
          updatesEffect(agent, data.file_text, data.file_text),
        ]}
        replace={() => api.adoptStudioAgentRoleFile(agent.slug)}
        onDone={() => {
          setConfirming(false);
          void refreshAgent(client, agent.slug).then(onReplaced);
        }}
        onClose={() => setConfirming(false)}
      />
    </>
  );
}
