/** A skill as an agent gets it: its text up to the cap, then what the cap leaves out. */

import { useQuery } from "@tanstack/react-query";
import { useRef } from "react";

import { api } from "../../api/client";
import type { StudioSkill } from "../../api/types";
import { useHeldFailure } from "../../hooks/useHeldFailure";
import { skillCut } from "../../lib/skillIndex";
import { LoadFailed } from "../garden/GardenState";
import { Button } from "../ui/Button";
import { PaneSkeleton } from "../ui/PaneSkeleton";
import { promptKeys } from "./promptRecord";
import "./SkillReach.css";

export function SkillPromptTab({ skill, dirty }: { skill: StudioSkill; dirty: boolean }) {
  const cutAt = useRef<HTMLHeadingElement>(null);
  const text = useQuery({
    // The failure is drawn where the text would be.
    meta: { suppressErrorToast: true },
    queryKey: promptKeys.skillPrompt(skill.slug),
    queryFn: () => api.studioSkillPrompt(skill.slug),
  });
  const failure = useHeldFailure(text, skill.slug);
  if (!text.data) {
    return failure ? (
      <LoadFailed what="Its text" error={failure.error} onRetry={text.refetch} />
    ) : (
      <PaneSkeleton variant="block" label="Loading its text…" />
    );
  }
  const { kept, cut } = text.data;
  return (
    <>
      {dirty ? <p className="studio-record-section-hint">Without your unsaved changes.</p> : null}
      {cut ? (
        <Button
          variant="secondary"
          compact
          className="skill-prompt-jump"
          onClick={() => {
            cutAt.current?.scrollIntoView({ block: "center" });
            cutAt.current?.focus({ preventScroll: true });
          }}
        >
          Go to the cut
        </Button>
      ) : null}
      <pre className="skill-prompt-text">{kept}</pre>
      {cut ? (
        <>
          <h3 ref={cutAt} tabIndex={-1} className="skill-prompt-break">
            Cut off here: {skillCut(skill).toLocaleString()} characters
          </h3>
          <pre className="skill-prompt-text is-cut">{cut}</pre>
        </>
      ) : null}
    </>
  );
}
