/** The Skills index: every skill with its use, and how much of it a prompt leaves out. */

import type { SkillUsage, StudioSkill } from "../api/types";
import type { SortDirection } from "./indexSort";

export interface SkillIndexRow {
  skill: StudioSkill;
  /** Characters past the cap, which no agent reads. */
  cut: number;
  /** The stages that run it, each named once however many workflows have it. */
  stages: string[];
  runs: number;
  lastRunAt: string | null;
}

export type SkillSortKey = "name" | "reach" | "stages" | "runs" | "lastRun";

export function skillCut(skill: Pick<StudioSkill, "prompt_length" | "prompt_cap">): number {
  return Math.max(0, skill.prompt_length - skill.prompt_cap);
}

export function skillIndexRows(skills: readonly StudioSkill[], usage: readonly SkillUsage[]): SkillIndexRow[] {
  const bySlug = new Map(usage.map((row) => [row.slug, row]));
  return skills.map((skill) => {
    const row = bySlug.get(skill.slug);
    return {
      skill,
      cut: skillCut(skill),
      stages: [...new Set(row?.uses.map((use) => use.stage))],
      runs: row?.runs ?? 0,
      lastRunAt: row?.last_run_at ?? null,
    };
  });
}

const COMPARE: Record<SkillSortKey, (a: SkillIndexRow, b: SkillIndexRow) => number> = {
  name: (a, b) => a.skill.name.localeCompare(b.skill.name),
  reach: (a, b) => a.skill.prompt_length - b.skill.prompt_length,
  stages: (a, b) => a.stages.length - b.stages.length,
  runs: (a, b) => a.runs - b.runs,
  lastRun: (a, b) => (a.lastRunAt ?? "").localeCompare(b.lastRunAt ?? ""),
};

/** Sorted by `key`; ties go to the skill with more runs, then by name. */
export function sortSkillRows(
  rows: readonly SkillIndexRow[],
  key: SkillSortKey,
  direction: SortDirection,
): SkillIndexRow[] {
  const sign = direction === "ascending" ? 1 : -1;
  return [...rows].sort(
    (a, b) => sign * COMPARE[key](a, b) || b.runs - a.runs || a.skill.name.localeCompare(b.skill.name),
  );
}

export function matchesSkillFilter({ skill }: SkillIndexRow, query: string): boolean {
  const needle = query.trim().toLowerCase();
  return [skill.name, skill.slug, skill.description].some((text) => text.toLowerCase().includes(needle));
}
