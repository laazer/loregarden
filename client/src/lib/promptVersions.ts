/** Words for a prompt's saved versions: when, by whom, why, and what else changed. */

import type { PromptVersion } from "../api/types";
import { parseTimestamp } from "./timestamps";

const SETTING_NAMES: Record<string, string> = {
  name: "name",
  description: "description",
  default_model: "model",
  timeout: "timeout",
  default_skill: "skill",
  mcp_enabled: "MCP on or off",
  mcp_tools_json: "MCP tools",
  gate_checks_json: "gate checks",
  handoff_checks_json: "hand-off checks",
  tool_grants_json: "tool access",
  required_capabilities_json: "required capabilities",
};

export function versionDay(version: PromptVersion): string {
  return parseTimestamp(version.created_at)?.toLocaleDateString(undefined, { day: "numeric", month: "short" }) ?? "";
}

const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

/**
 * Why a version was saved. A migration's note opens with its id, which for a refresh
 * from the file is the only part that says why: `20261108_gatekeeper_rejects_on_criteria:
 * role body refreshed from seed (…)` reads "Gatekeeper rejects on criteria".
 */
export function versionReason(version: PromptVersion): string {
  const note = version.change_note.trim();
  const refreshed = /^\d+_(\w+): role body refreshed from seed/.exec(note);
  if (refreshed) return sentence(refreshed[1].replaceAll("_", " "));
  if (note) return note.replace(/^\d+_\w+: /, "");
  if (version.change === "first") return "First version";
  if (version.change === "settings" && version.changed_settings.length) return changedSettings(version);
  return "No reason given";
}

/** "Changed timeout and model", or "" when a version changed no setting. */
export function changedSettings(version: PromptVersion): string {
  const names = version.changed_settings.map((field) => SETTING_NAMES[field] ?? field);
  if (!names.length) return "";
  const last = names.pop();
  return `Changed ${names.length ? `${names.join(", ")} and ` : ""}${last}`;
}

/** "+ search memory and 2 more" for an automatic tool update. */
export function addedTools(version: PromptVersion): string {
  const [first, ...rest] = version.added_tools ?? [];
  if (!first) return "Tool list reordered or shortened";
  const name = first.replace(/^loregarden_/, "").replaceAll("_", " ");
  return `+ ${name}${rest.length ? ` and ${rest.length} more` : ""}`;
}
