import { useEffect, useRef, useState, type MouseEvent } from "react";

export interface CheckAgain {
  checking: boolean;
  run: (event: MouseEvent<HTMLButtonElement>) => void;
}

/**
 * An operator-asked re-read, busy only for its own click (a poll never
 * disables the button).
 *
 * A browser blurs a button when it becomes disabled, so if the same button is
 * still rendered after the re-read, focus goes back to it. When the answer
 * changes the state so the focused button is no longer
 * rendered, focus moves to the section heading instead of dropping to
 * `<body>`. The re-render that removes the button can land after the refetch
 * settles, so the button is remembered until it is either gone or no longer
 * focused.
 */
export function useCheckAgain(refetch: () => Promise<unknown>, headingId: string): CheckAgain {
  const [checking, setChecking] = useState(false);
  const focusedButton = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    const button = focusedButton.current;
    if (button === null) return;
    const active = document.activeElement;
    const dropped = active === null || active === document.body;
    if (button.isConnected && dropped) {
      button.focus();
      return;
    }
    if (button.isConnected && active === button) return;
    focusedButton.current = null;
    if (!button.isConnected && dropped) {
      document.getElementById(headingId)?.focus();
    }
  });

  const run = (event: MouseEvent<HTMLButtonElement>) => {
    if (checking) return;
    const button = event.currentTarget;
    const hadFocus = document.activeElement === button;
    setChecking(true);
    // refetch() resolves with the failure in its result rather than rejecting;
    // the section draws that failure from the query's own state.
    void refetch().finally(() => {
      if (hadFocus) focusedButton.current = button;
      setChecking(false);
    });
  };

  return { checking, run };
}
