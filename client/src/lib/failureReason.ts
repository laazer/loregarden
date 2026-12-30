import { errorStatus } from "../state/toastStore";

/**
 * Why a read failed, in one plain sentence. The raw message is a program's and
 * belongs behind a button; this is what a person can act on.
 */
export function failureReason(error: unknown): string {
  const status = errorStatus(error);
  if (status === null) {
    // `fetch` rejects with a TypeError only when no answer came back at all.
    return error instanceof TypeError ? "The server isn’t answering." : "Something went wrong while reading it.";
  }
  if (status === 404) return "The server has no record of it.";
  if (status === 401 || status === 403) return "The server refused access to it.";
  if (status === 408 || status === 504) return "The server took too long to answer.";
  if (status === 502 || status === 503) return "The server isn’t ready yet.";
  if (status >= 500) return "The server hit an error.";
  return "The server refused the request.";
}
