/**
 * Runs that broke a rule: newest first, paged after 50, with a link to the
 * ticket timeline, chat, branch triage, or the run code as text.
 */

import { useState } from "react";
import { Link } from "react-router-dom";

import type { AgentRuleBreakRun } from "../../api/studioTypes";
import { formatRelativeAge } from "../../lib/timestamps";
import { Button } from "../ui/Button";
import { RULES_PAGE } from "./agentRules";

export function RuleRunList({ runs }: { runs: readonly AgentRuleBreakRun[] }) {
  const [shown, setShown] = useState(RULES_PAGE);
  const newest = [...runs].sort((a, b) => b.finished_at.localeCompare(a.finished_at));
  const visible = newest.slice(0, shown);
  return (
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
  );
}
