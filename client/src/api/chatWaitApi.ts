/**
 * A chat wait's log, for the "Waiting on background work" card's log modal.
 *
 * Takes the wait's id, never a path: the server reads the file the wait
 * registered and nothing else.
 */

import { request } from "./http";

export interface ChatWaitLog {
  wait_id: string;
  log_path: string;
  status: "outstanding" | "continued" | "cancelled" | "timed_out" | "capped" | "interrupted";
  /** False until the waited command writes its first byte. */
  exists: boolean;
  size_bytes: number;
  /** True when `text` starts partway through the file. */
  truncated: boolean;
  text: string;
}

export const chatWaitKeys = {
  log: (waitId: string) => ["chat-wait", waitId, "log"] as const,
};

export const chatWaitApi = {
  log: (waitId: string): Promise<ChatWaitLog> =>
    request<ChatWaitLog>(`/api/chat-waits/${encodeURIComponent(waitId)}/log`),
};
