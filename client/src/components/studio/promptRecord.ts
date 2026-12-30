/**
 * An agent or a skill, as the parts of Studio that compare, save and restore its live text
 * read it. The two are stored apart and answer on different routes; what a person does
 * with their text is the same.
 */

import type { QueryClient } from "@tanstack/react-query";

import { api } from "../../api/client";
import type { PromptVersion, RoleFileComparison, RoleFileState, StudioAgent, StudioSkill } from "../../api/types";

export type PromptKind = "agent" | "skill";

export interface PromptRecord {
  kind: PromptKind;
  slug: string;
  name: string;
  /** The live text. */
  text: string;
  built_in: boolean;
  role_file_state?: RoleFileState | null;
  version?: number;
}

export function agentPrompt(agent: StudioAgent): PromptRecord {
  const { slug, name, role_body: text, built_in, role_file_state, version } = agent;
  return { kind: "agent", slug, name, text, built_in, role_file_state, version };
}

export function skillPrompt(skill: StudioSkill): PromptRecord {
  const { slug, name, body: text, built_in, role_file_state, version } = skill;
  return { kind: "skill", slug, name, text, built_in, role_file_state, version };
}

interface PromptSource {
  /** What its text is called, as it starts a sentence. */
  textName: string;
  /** What a restore puts back besides the text, after "Its ". */
  restores: string;
  compare: (slug: string) => Promise<RoleFileComparison>;
  adoptFile: (slug: string) => Promise<unknown>;
  versions: (slug: string) => Promise<PromptVersion[]>;
  version: (slug: string, version: number) => Promise<PromptVersion>;
  restore: (slug: string, version: number) => Promise<unknown>;
}

export const PROMPT_SOURCES: Record<PromptKind, PromptSource> = {
  agent: {
    textName: "Role text",
    restores: "prompt, settings and tools",
    compare: (slug) => api.studioAgentRoleFile(slug),
    adoptFile: (slug) => api.adoptStudioAgentRoleFile(slug),
    versions: (slug) => api.studioAgentVersions(slug),
    version: (slug, version) => api.studioAgentVersion(slug, version),
    restore: (slug, version) => api.restoreStudioAgentVersion(slug, version),
  },
  skill: {
    textName: "Skill text",
    restores: "text, name and description",
    compare: (slug) => api.studioSkillFile(slug),
    adoptFile: (slug) => api.adoptStudioSkillFile(slug),
    versions: (slug) => api.studioSkillVersions(slug),
    version: (slug, version) => api.studioSkillVersion(slug, version),
    restore: (slug, version) => api.restoreStudioSkillVersion(slug, version, `Restored from v${version}`),
  },
};

export const promptKeys = {
  list: (kind: PromptKind) => [`studio-${kind}s`],
  file: ({ kind, slug }: Pick<PromptRecord, "kind" | "slug">) => [`studio-${kind}-role-file`, slug],
  versions: ({ kind, slug }: Pick<PromptRecord, "kind" | "slug">) => [`studio-${kind}-versions`, slug],
  version: ({ kind, slug }: Pick<PromptRecord, "kind" | "slug">, version: number | null) => [
    `studio-${kind}-version`,
    slug,
    version,
  ],
  /** A skill's text as a prompt carries it. */
  skillPrompt: (slug: string) => ["studio-skill-prompt", slug],
};

/** Only a text that differs from its file is worth a tag. */
const DIFFERS: Partial<Record<RoleFileState, string>> = {
  edited: "Edited here",
  out_of_date: "Out of date",
};

export function roleFileTag(record: Pick<PromptRecord, "role_file_state">): string | null {
  return (record.role_file_state && DIFFERS[record.role_file_state]) ?? null;
}

export const UPDATES_STOP = "Updates from its file will stop.";
export const UPDATES_RESUME = "Updates from its file resume.";

/**
 * What putting `next` live does to the updates a built-in record gets from its file:
 * they stop once a person's text differs from it, and resume when it matches again.
 * Null when this change makes no difference to them.
 *
 * `fileText` is undefined when the file could not be read, and then counts as different.
 */
export function updatesEffect(record: PromptRecord, next: string, fileText: string | undefined): string | null {
  const state = record.role_file_state;
  if (!record.built_in || (state !== "matches" && state !== "out_of_date" && state !== "edited")) return null;
  if (fileText !== undefined && next.trim() === fileText.trim()) return state === "edited" ? UPDATES_RESUME : null;
  if (state === "edited" || next.trim() === record.text.trim()) return null;
  return UPDATES_STOP;
}

/** Re-read everything a new version of this record changes on screen. */
export async function refreshPrompt(
  client: QueryClient,
  record: Pick<PromptRecord, "kind" | "slug">,
): Promise<void> {
  const stale = [promptKeys.list(record.kind), promptKeys.versions(record), promptKeys.file(record)];
  if (record.kind === "skill") stale.push(promptKeys.skillPrompt(record.slug));
  await Promise.all(stale.map((queryKey) => client.invalidateQueries({ queryKey })));
}
