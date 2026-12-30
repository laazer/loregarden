import { errorStatus } from "../state/toastStore";

/**
 * What `fetch` rejects with when no answer came back, per engine (Chromium,
 * Safari, Firefox). It is a TypeError, and so is a bug in our own code, so the
 * type alone would blame the server for a page that crashed.
 */
const NO_ANSWER = /^(Failed to fetch|Load failed|NetworkError\b)/;

/**
 * Why a read failed, in one plain sentence. The raw message is a program's and
 * belongs behind a button; this is what a person can act on.
 */
export function failureReason(error: unknown): string {
  const status = errorStatus(error);
  if (status === null) {
    return error instanceof TypeError && NO_ANSWER.test(error.message)
      ? "The server isn’t answering."
      : "Something went wrong.";
  }
  if (status === 404) return "The server has no record of it.";
  if (status === 401 || status === 403) return "The server refused access to it.";
  if (status === 408 || status === 504) return "The server took too long to answer.";
  if (status === 502 || status === 503) return "The server isn’t ready yet.";
  if (status >= 500) return "The server hit an error.";
  return "The server refused the request.";
}
