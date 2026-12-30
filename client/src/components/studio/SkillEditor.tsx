/** One skill's page in Agent Studio: `/studio/skills/<slug>`. It owns the draft and the save. */

import { useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { api } from "../../api/client";
import type { SkillUsage, StudioSkill } from "../../api/types";
import { studioPath, studioSkillComparePath } from "../../lib/appNavigation";
import { formatRelativeAge } from "../../lib/timestamps";
import { Button } from "../ui/Button";
import { Input } from "../ui/Input";
import { LivePromptField } from "./LivePromptField";
import { refreshPrompt, skillPrompt } from "./promptRecord";
import { PromptSaveDialog } from "./PromptSaveDialog";
import { RoleFileLink } from "./RoleFileLink";
import { SkillOverview, type SkillTab } from "./SkillOverview";
import { SkillPromptTab } from "./SkillPromptTab";
import { RecordTag, StudioEditorShell, type EditorTab } from "./StudioEditorShell";

const TABS: EditorTab<SkillTab>[] = [
  { id: "overview", label: "Overview" },
  { id: "instructions", label: "Instructions" },
  { id: "prompt", label: "As the agent sees it" },
];

const draftOf = ({ description, body }: StudioSkill) => ({ description, body });

function useSummary(slug: string, usage: UseQueryResult<SkillUsage[]>): string | null {
  const row = usage.data?.find((item) => item.slug === slug);
  if (!row) return null;
  if (!row.last_run_at) return "Has not run yet.";
  return `${row.runs.toLocaleString()} finished ${row.runs === 1 ? "run" : "runs"} · last run ${formatRelativeAge(row.last_run_at)}`;
}

interface Props {
  skill: StudioSkill;
  usage: UseQueryResult<SkillUsage[]>;
}

export function SkillEditor({ skill, usage }: Props) {
  const client = useQueryClient();
  const fieldId = useId();
  const [params, setParams] = useSearchParams();
  const [draft, setDraft] = useState(() => draftOf(skill));
  const [askReason, setAskReason] = useState(false);
  const tab = TABS.find((item) => item.id === params.get("tab"))?.id ?? "overview";
  const record = skillPrompt(skill);

  // Hydrate on a new saved version, not on every refetch, which would discard unsaved edits.
  const latest = useRef(skill);
  latest.current = skill;
  useEffect(() => setDraft(draftOf(latest.current)), [skill.version]);

  const openTab = (next: SkillTab, compare = false) => {
    const search = new URLSearchParams(params);
    if (next === "overview") search.delete("tab");
    else search.set("tab", next);
    if (compare) search.set("view", "compare");
    else search.delete("view");
    setParams(search, { replace: true });
  };

  const dirty = draft.body !== skill.body || draft.description !== skill.description;
  const save = async (reason: string) => {
    // The name goes with it: a body saved without one is renamed to its slug.
    await api.updateStudioSkill(skill.slug, { ...draft, name: skill.name, change_note: reason });
    void refreshPrompt(client, record);
  };

  return (
    <StudioEditorShell
      backTo={studioPath("skills")}
      backLabel="Skills"
      title={skill.name}
      slug={skill.name === skill.slug ? undefined : skill.slug}
      tags={
        <>
          <RecordTag>{skill.built_in ? "built-in" : "custom"}</RecordTag>
          <RoleFileLink record={skill} to={studioSkillComparePath(skill.slug)} />
          {dirty ? <RecordTag tone="warn">unsaved changes</RecordTag> : null}
        </>
      }
      summary={useSummary(skill.slug, usage)}
      actions={
        <Button
          variant="primary"
          className="btn-cta"
          disabled={!dirty || !draft.body.trim()}
          aria-haspopup="dialog"
          aria-expanded={askReason}
          onClick={() => setAskReason(true)}
        >
          Save skill
        </Button>
      }
      tabs={TABS}
      activeTab={tab}
      onTab={(next) => openTab(next)}
    >
      {tab === "overview" ? (
        <SkillOverview skill={skill} usage={usage} dirty={dirty} onOpen={(next) => openTab(next)} />
      ) : null}
      {tab === "instructions" ? (
        <>
          <div className="studio-field">
            <label htmlFor={`${fieldId}-description`} className="studio-field-label">
              Description
            </label>
            <Input
              id={`${fieldId}-description`}
              className="studio-input"
              value={draft.description}
              onChange={(event) => setDraft({ ...draft, description: event.target.value })}
            />
          </div>
          <LivePromptField
            id={`${fieldId}-body`}
            label="Skill text"
            text={draft.body}
            onText={(body) => setDraft({ ...draft, body })}
            record={record}
            dirty={dirty}
            comparing={params.get("view") === "compare"}
            onCompare={(compare) => openTab("instructions", compare)}
          />
        </>
      ) : null}
      {tab === "prompt" ? <SkillPromptTab skill={skill} dirty={dirty} /> : null}
      <PromptSaveDialog
        open={askReason}
        record={record}
        nextPrompt={draft.body}
        onSave={save}
        onSaved={() => setAskReason(false)}
        onClose={() => setAskReason(false)}
      />
    </StudioEditorShell>
  );
}
