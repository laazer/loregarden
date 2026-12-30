/**
 * The runs that broke one rule: newest first, paged after 50, with a link
 * to the ticket timeline, chat, branch triage, or the run code as text.
 */

import { useEffect, useId, useState } from "react";
import { Link } from "react-router-dom";

import type { AgentRuleBreakRun, AgentRuleBreaksPayload } from "../../api/studioTypes";
import { formatRelativeAge } from "../../lib/timestamps";
import { describeError } from "../../state/toastStore";
import { Button } from "../ui/Button";
import { ModalShell } from "../ui/ModalShell";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { RULES_PAGE } from "./agentRules";

export interface BreaksQuery {
  data: AgentRuleBreaksPayload | undefined;
  isPending: boolean;
  isError: boolean;
  error: unknown;
  refetch: () => unknown;
}

interface Props {
  open: boolean;
  ruleText: string;
  breaks: BreaksQuery;
  onClose: () => void;
}

function newestFirst(runs: readonly AgentRuleBreakRun[]): AgentRuleBreakRun[] {
  return [...runs].sort((a, b) => b.finished_at.localeCompare(a.finished_at));
}

export function RuleBreaksDialog({ open, ruleText, breaks, onClose }: Props) {
  const titleId = useId();
  const [shown, setShown] = useState(RULES_PAGE);

  useEffect(() => {
    if (open) setShown(RULES_PAGE);
  }, [open, ruleText]);

  const runs = newestFirst(breaks.data?.runs ?? []);
  const visible = runs.slice(0, shown);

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
          <div className="agent-rules-error" role="alert">
            <span>
              Could not load the runs that broke this rule: {describeError(breaks.error, "the request failed")}
            </span>
            <Button variant="secondary" compact onClick={() => void breaks.refetch()}>
              Try again
            </Button>
          </div>
        ) : (
          <>
            <ul className="agent-rule-breaks-list">
              {visible.map((run) => (
                <li key={run.run_id} className="agent-rule-breaks-row">
                  <span className="agent-rule-breaks-age">{formatRelativeAge(run.finished_at)}</span>
                  <span className="agent-rule-breaks-did">{run.did}</span>
                  {run.href && run.link_label ? (
                    <Link to={run.href}>{run.link_label}</Link>
                  ) : (
                    <span className="agent-rule-breaks-code">{run.run_code}</span>
                  )}
                  {run.href && run.link_label ? (
                    <span className="agent-rule-breaks-code">{run.run_code}</span>
                  ) : null}
                </li>
              ))}
            </ul>
            {runs.length > shown ? (
              <Button variant="secondary" compact onClick={() => setShown((count) => count + RULES_PAGE)}>
                Show more
              </Button>
            ) : null}
          </>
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
