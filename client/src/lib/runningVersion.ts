/**
 * What the Versions dialog says about each half: is it running what main has?
 *
 * Kept apart from the dialog so each wording is decided once, from the data,
 * and an unknown is never phrased as "up to date".
 */

import type { FollowMainState, PartVersion, RunningVersion } from "../api/versionApi";

export type VersionTone = "ok" | "behind" | "unknown";

export interface PartStatus {
  tone: VersionTone;
  text: string;
}

/** The commit this page was served at, stamped into index.html by `vite.config.ts`. */
export function pageCommit(doc: Document = document): string {
  return doc.querySelector<HTMLMetaElement>('meta[name="loregarden-commit"]')?.content ?? "";
}

function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

/** Why the server has not picked main up yet, from follow-main's last tick. */
const FOLLOW_REASON: Record<FollowMainState, string> = {
  current: "follow-main reports it current; the reload may still be starting",
  pulled: "follow-main pulled main but saw no server change to reload for",
  reloading: "it is reloading now",
  waiting_for_idle: "it reloads once the runs in flight finish",
  holding: "it reloads once the runs in flight finish; new work is held until then",
  off_base: "it is not following main",
  diverged: "it is not following main",
  refused: "it is not following main",
  git_failed: "it is not following main",
  deps_failed: "follow-main pulled main, but client/node_modules is behind its lockfile",
};

export function serverStatus(version: RunningVersion): PartStatus {
  const part = version.server;
  if (part.behind === null) return { tone: "unknown", text: `Unknown: ${part.error}` };
  if (part.behind === 0) return { tone: "ok", text: "Running main's server code" };
  const changes = `${plural(part.behind, "server change")} on main not running yet`;
  if (version.follow) {
    const reason = FOLLOW_REASON[version.follow.state];
    const stuck = reason === FOLLOW_REASON.off_base;
    return { tone: "behind", text: `${changes}: ${reason}${stuck ? ` (${version.follow.detail})` : ""}` };
  }
  return {
    tone: "behind",
    text: version.follow_error
      ? `${changes}; follow-main's status is unreadable: ${version.follow_error}`
      : `${changes}; this server does not follow main, so it needs a manual reload`,
  };
}

export function clientStatus(commit: string, part: PartVersion | null): PartStatus {
  if (!commit) {
    return {
      tone: "unknown",
      text: "Unknown: this page carries no commit stamp. Reload it to get one.",
    };
  }
  if (part === null || part.behind === null) {
    return { tone: "unknown", text: `Unknown: ${part?.error ?? "the server did not check it"}` };
  }
  if (part.behind === 0) return { tone: "ok", text: "Running main's client code" };
  return {
    tone: "behind",
    text: `${plural(part.behind, "client change")} on main since this page loaded. Reload to pick them up.`,
  };
}
