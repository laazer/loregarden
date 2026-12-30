/** An agent's live prompt against its file: the words for it, and what a change does to it. */

import type { QueryClient } from "@tanstack/react-query";

import type { RoleFileState, StudioAgent } from "../../api/types";

/** Only a prompt that differs from its file is worth a tag. */
const DIFFERS: Partial<Record<RoleFileState, string>> = {
  edited: "Edited here",
  out_of_date: "Out of date",
};

export function roleFileTag(agent: StudioAgent): string | null {
  return (agent.role_file_state && DIFFERS[agent.role_file_state]) ?? null;
}

export const UPDATES_STOP = "Updates from its file will stop.";
export const UPDATES_RESUME = "Updates from its file resume.";

/**
 * What putting `next` live does to the updates a built-in agent gets from its file:
 * they stop once a person's text differs from it, and resume when it matches again.
 * Null when this change makes no difference to them.
 *
 * `fileText` is undefined when the file could not be read, and then counts as different.
 */
export function updatesEffect(agent: StudioAgent, next: string, fileText: string | undefined): string | null {
  const state = agent.role_file_state;
  if (!agent.built_in || (state !== "matches" && state !== "out_of_date" && state !== "edited")) return null;
  if (fileText !== undefined && next.trim() === fileText.trim()) return state === "edited" ? UPDATES_RESUME : null;
  if (state === "edited" || next.trim() === agent.role_body.trim()) return null;
  return UPDATES_STOP;
}

/** Re-read everything a new version of `slug` changes on screen. */
export async function refreshAgent(client: QueryClient, slug: string): Promise<void> {
  await Promise.all([
    client.invalidateQueries({ queryKey: ["studio-agents"] }),
    client.invalidateQueries({ queryKey: ["studio-agent-versions", slug] }),
    client.invalidateQueries({ queryKey: ["studio-agent-role-file", slug] }),
  ]);
}
