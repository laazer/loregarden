/**
 * Which commit the server booted on and this page loaded, each against main.
 *
 * Mirrors `RunningVersion` in `services/running_version.py`.
 */

import { request } from "./http";

export interface CommitRef {
  sha: string;
  short: string;
  subject: string;
  committed_at: string;
}

/** One half: what it runs, and how many of main's commits to its directory it lacks. */
export interface PartVersion {
  running: CommitRef | null;
  /** null with `error` set when it could not be worked out — never "up to date". */
  behind: number | null;
  error: string;
}

/** Mirrors `FollowMainState` in `models/domain/checkout_enums.py`. */
export type FollowMainState =
  | "current"
  | "pulled"
  | "reloading"
  | "waiting_for_idle"
  | "holding"
  | "off_base"
  | "diverged"
  | "refused"
  | "git_failed"
  | "deps_failed";

export interface RunningVersion {
  main: CommitRef | null;
  main_error: string;
  server: PartVersion;
  booted_at: string;
  client: PartVersion | null;
  follow: { state: FollowMainState; detail: string; at: string } | null;
  follow_error: string;
}

export const versionApi = {
  running: (clientCommit: string): Promise<RunningVersion> =>
    request<RunningVersion>(
      `/api/system/version${clientCommit ? `?client=${encodeURIComponent(clientCommit)}` : ""}`,
    ),
};
