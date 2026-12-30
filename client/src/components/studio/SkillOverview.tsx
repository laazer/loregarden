/** A skill page's first tab: does all of it arrive, where is it used, and what changed. */

import type { UseQueryResult } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import type { SkillUsage, StudioSkill } from "../../api/types";
import { studioAgentPath, studioWorkflowPath } from "../../lib/appNavigation";
import { skillCut } from "../../lib/skillIndex";
import { LoadFailed } from "../garden/GardenState";
import { Button } from "../ui/Button";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { skillPrompt } from "./promptRecord";
import { PromptVersionHistory } from "./PromptVersionHistory";
import { SkillReach } from "./SkillReach";
import "./AgentOverview.css";

export type SkillTab = "overview" | "instructions" | "prompt";

/** Room kept past the cap, so a skill near it does not look as if it fills the bar. */
const HEADROOM = 1.1;

function UsedAt({ uses }: { uses: SkillUsage["uses"] }) {
  if (!uses.length) return <p className="studio-record-muted">No stage</p>;
  return (
    <table className="agent-record-table">
      <thead>
        <tr>
          <th scope="col">Workflow</th>
          <th scope="col">Stage</th>
          <th scope="col">Agent</th>
        </tr>
      </thead>
      <tbody>
        {uses.map((use) => (
          <tr key={`${use.workflow}/${use.stage}/${use.agent_id}`}>
            <th scope="row" className="agent-record-stage">
              <Link to={studioWorkflowPath(use.workflow)}>{use.workflow}</Link>
            </th>
            <td className="agent-record-mono">{use.stage}</td>
            <td className="agent-record-mono">
              {use.agent_id ? <Link to={studioAgentPath(use.agent_id)}>{use.agent_id}</Link> : "—"}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

interface Props {
  skill: StudioSkill;
  usage: UseQueryResult<SkillUsage[]>;
  /** The editor holds edits not saved yet. */
  dirty: boolean;
  onOpen: (tab: SkillTab) => void;
}

export function SkillOverview({ skill, usage, dirty, onOpen }: Props) {
  return (
    <>
      {skill.description ? <p className="studio-record-description">{skill.description}</p> : null}
      <div className="studio-record-columns">
        <section className="studio-record-section" aria-labelledby="skill-reach">
          <h3 id="skill-reach" className="studio-record-section-title">
            Reaches the agent
          </h3>
          <SkillReach skill={skill} scale={Math.max(skill.prompt_length, skill.prompt_cap * HEADROOM)} large />
          <div className="agent-record-edit-links">
            <Button variant="secondary" compact onClick={() => onOpen("instructions")}>
              Edit skill text
            </Button>
            {skillCut(skill) ? (
              <Button variant="secondary" compact onClick={() => onOpen("prompt")}>
                See what is cut
              </Button>
            ) : null}
          </div>
        </section>
        <section className="studio-record-section" aria-labelledby="skill-used-at">
          <h3 id="skill-used-at" className="studio-record-section-title">
            Used at
          </h3>
          {usage.data ? (
            <UsedAt uses={usage.data.find((row) => row.slug === skill.slug)?.uses ?? []} />
          ) : usage.isError ? (
            <LoadFailed line what="Its stages" error={usage.error} onRetry={usage.refetch} />
          ) : (
            <PaneSkeleton variant="list" rows={3} label="Loading its stages…" />
          )}
        </section>
      </div>
      <PromptVersionHistory record={skillPrompt(skill)} dirty={dirty} />
    </>
  );
}
