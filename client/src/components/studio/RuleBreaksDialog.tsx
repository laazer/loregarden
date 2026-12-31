/**
 * The runs that broke one rule.
 */

import { useId } from "react";

import type { AgentRuleBreaksPayload } from "../../api/studioTypes";
import { LoadFailed } from "../garden/GardenState";
import { Button } from "../ui/Button";
import { ModalShell } from "../ui/ModalShell";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { RuleRunList } from "./RuleRunList";

export interface BreaksQuery {
  data: AgentRuleBreaksPayload | undefined;
  isPending: boolean;
  isError: boolean;
  error: unknown;
  refetch: () => Promise<unknown>;
}

interface Props {
  open: boolean;
  ruleText: string;
  breaks: BreaksQuery;
  onClose: () => void;
}

export function RuleBreaksDialog({ open, ruleText, breaks, onClose }: Props) {
  const titleId = useId();

  return (
    <ModalShell open={open} onDismiss={onClose} labelledBy={titleId} panelClassName="modal-panel-wide">
      <div className="modal-header">
        <div>
          <h2 id={titleId} className="modal-title">
            Runs that broke this rule
          </h2>
          {ruleText ? <p className="modal-subtitle">{ruleText}</p> : null}
        </div>
      </div>
      <div className="modal-body">
        {breaks.isPending ? (
          <PaneSkeleton variant="list" rows={4} label="Loading the runs that broke this rule…" />
        ) : breaks.isError ? (
          <LoadFailed line what="Those runs" error={breaks.error} onRetry={breaks.refetch} />
        ) : (
          <RuleRunList key={ruleText} runs={breaks.data?.runs ?? []} />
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
