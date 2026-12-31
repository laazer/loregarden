/** The past runs a check would have caught, as it is typed now. Nothing is saved. */

import { useId } from "react";

import type { AgentRuleTried } from "../../api/studioTypes";
import { LoadFailed } from "../garden/GardenState";
import { Button } from "../ui/Button";
import { ModalShell } from "../ui/ModalShell";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { RuleRunList } from "./RuleRunList";
import { UnmeasuredRuns } from "./UnmeasuredRuns";
import { triedLabel } from "./agentRules";

interface Props {
  open: boolean;
  tried: AgentRuleTried | undefined;
  error: unknown;
  onRetry: () => Promise<unknown>;
  onClose: () => void;
}

export function RuleTryDialog({ open, tried, error, onRetry, onClose }: Props) {
  const titleId = useId();
  return (
    <ModalShell open={open} onDismiss={onClose} labelledBy={titleId} panelClassName="modal-panel-wide">
      <div className="modal-header">
        <h2 id={titleId} className="modal-title">
          {tried ? triedLabel(tried) : "Past runs"}
        </h2>
      </div>
      <div className="modal-body">
        {error ? (
          <LoadFailed line what="Past runs" error={error} onRetry={onRetry} />
        ) : tried ? (
          <>
            <UnmeasuredRuns count={tried.unmeasured_runs} />
            <RuleRunList runs={tried.runs} />
          </>
        ) : (
          <PaneSkeleton variant="list" rows={4} label="Checking past runs…" />
        )}
      </div>
      <div className="modal-footer">
        <Button variant="secondary" onClick={onClose}>
          Close
        </Button>
      </div>
    </ModalShell>
  );
}
