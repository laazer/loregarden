/** Where a rule or its check does not hold, each with why. */

import type { AgentRuleGap } from "../../api/studioTypes";
import { WhyDialog } from "../ui/WhyDialog";
import { gapLabel } from "./agentRules";

export function RuleGaps({ gaps, title }: { gaps: AgentRuleGap[]; title: string }) {
  return gaps.map((gap) => {
    const label = gapLabel(gap.adapter);
    return (
      <WhyDialog key={gap.adapter} label={label} title={title} trigger={label} className="agent-rules-gap">
        {gap.reason}
      </WhyDialog>
    );
  });
}
