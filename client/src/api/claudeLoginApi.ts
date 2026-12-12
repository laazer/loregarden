import { request } from "./http";

/** `claude auth status`, read with the setup token unset. `logged_in` is null when it could not be read. */
export interface ClaudeAuthStatus {
  logged_in: boolean | null;
  auth_method: string | null;
  error: string | null;
}

export type ClaudeLoginPhase = "idle" | "waiting" | "succeeded" | "failed" | "cancelled";

/** A `claude auth login` the server started. */
export interface ClaudeLoginSession {
  phase: ClaudeLoginPhase;
  /** The sign-in page that shows a code to paste, for when the browser did not open. */
  manual_url: string | null;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
  code_submitted: boolean;
}

export interface ClaudeLoginResponse {
  /** Null while a login is waiting: status is read again once it ends. */
  status: ClaudeAuthStatus | null;
  session: ClaudeLoginSession;
}

export const claudeLoginApi = {
  read: () => request<ClaudeLoginResponse>("/api/claude-login"),
  start: () => request<ClaudeLoginResponse>("/api/claude-login/start", { method: "POST" }),
  submitCode: (code: string) =>
    request<ClaudeLoginResponse>("/api/claude-login/code", {
      method: "POST",
      body: JSON.stringify({ code }),
    }),
  cancel: () => request<ClaudeLoginResponse>("/api/claude-login/cancel", { method: "POST" }),
};
