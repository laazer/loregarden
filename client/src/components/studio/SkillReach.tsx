/** How much of a skill an agent reads: the part a prompt carries, and the part past the cap. */

import type { StudioSkill } from "../../api/types";
import { skillCut } from "../../lib/skillIndex";
import "./SkillReach.css";

interface Props {
  skill: Pick<StudioSkill, "prompt_length" | "prompt_cap">;
  /** What a full-width bar stands for: the longest skill in a list, or this one. */
  scale: number;
  /** One skill's own page: a full-width bar, and the figures it is drawn from. */
  large?: boolean;
}

export function SkillReach({ skill, scale, large }: Props) {
  const { prompt_length: length, prompt_cap: cap } = skill;
  const cut = skillCut(skill);
  const share = (characters: number) => `${(characters / Math.max(scale, 1)) * 100}%`;
  const words = large
    ? cut
      ? `${cut.toLocaleString()} of ${length.toLocaleString()} characters cut off`
      : `${length.toLocaleString()} of ${cap.toLocaleString()} characters`
    : cut
      ? `${cut.toLocaleString()} cut off`
      : "all of it";
  return (
    <span className={`skill-reach${large ? " is-large" : ""}`}>
      <span className="skill-reach-bar" aria-hidden>
        <span className="skill-reach-kept" style={{ width: share(Math.min(length, cap)) }} />
        {cut ? <span className="skill-reach-cut" style={{ width: share(cut) }} /> : null}
      </span>
      <span className={cut ? "skill-reach-lost" : "skill-reach-whole"}>{words}</span>
    </span>
  );
}
