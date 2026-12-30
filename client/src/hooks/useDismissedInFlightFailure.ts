/**
 * The failure of a request whose only surface was dismissed while it was still
 * in flight.
 *
 * `ConfirmDialog`'s two dismiss controls — Cancel and the close icon — stay
 * usable while the confirm is in flight, so a caller that renders its failure
 * *inline in that dialog* (`meta.suppressErrorToast`, on the grounds that the
 * dialog already says it) can have its only failure surface taken away before
 * the request answers. Left alone, a destructive delete that then fails reaches
 * nobody: no alert, no toast, and the item still in the list.
 *
 * So the dismissal is remembered, and a failure that arrives after it is
 * reported as a toast instead — the inline alert is gone, and the operator is
 * somewhere else in the app by then. A failure that arrives with the dialog
 * still open is left to the inline alert, which is beside the controls the
 * operator may want to change before retrying.
 *
 * Callers must also hold back `mutation.reset()` while `isPending`: resetting
 * detaches the observer, so the error never arrives for this hook to report.
 */

import { useRef } from "react";

import { toastActionFailed } from "../state/toastStore";

export interface DismissedInFlightFailure {
  /** Remember that the dialog was dismissed with the request still in flight. */
  noteDismissal: () => void;
  /**
   * Report `error` to the operator when the dialog that would have shown it
   * inline was dismissed first. Returns whether it toasted, so the caller can
   * clear the now-unread inline channel.
   */
  reportIfDismissed: (error: unknown) => boolean;
  /** The dismissed request succeeded: the next failure belongs to its own dialog. */
  forgetDismissal: () => void;
}

export function useDismissedInFlightFailure(title: string): DismissedInFlightFailure {
  const dismissed = useRef(false);
  return {
    noteDismissal: () => {
      dismissed.current = true;
    },
    forgetDismissal: () => {
      dismissed.current = false;
    },
    reportIfDismissed: (error: unknown) => {
      if (!dismissed.current) return false;
      dismissed.current = false;
      toastActionFailed(title, error);
      return true;
    },
  };
}
