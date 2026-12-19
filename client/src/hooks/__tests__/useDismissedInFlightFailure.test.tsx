/**
 * lg-carry-product-826 — the hook that reports a failure whose only surface
 * was dismissed while the request was still in flight.
 *
 * The two caller-level tests (`ReferenceRepoDelete.adversarial`,
 * `ReferenceLibraryTabDelete.adversarial`) drive the dismissal through the
 * real dialog, which is the behaviour the criterion names. They cannot see the
 * half that only shows when NOTHING was dismissed: a hook that toasts every
 * failure passes both of them, and double-reports the failure that arrives
 * with the dialog still open — beside the inline alert that both callers set
 * `meta.suppressErrorToast` to keep as the sole surface. That mutant is what
 * this file kills.
 *
 * Deliberately over the real `toastStore`: the thing under test is "the
 * operator is told", and a mocked `toastActionFailed` asserts a call instead.
 */

import { act, render } from "@testing-library/react";

import { ApiError } from "../../api/http";
import { useToastStore } from "../../state/toastStore";
import { useDismissedInFlightFailure } from "../useDismissedInFlightFailure";

let hook: ReturnType<typeof useDismissedInFlightFailure>;
let rerender: (ui: React.ReactElement) => void;

function Probe({ title }: { title: string }) {
  hook = useDismissedInFlightFailure(title);
  return null;
}

const toasts = () => useToastStore.getState().toasts;

beforeEach(() => {
  useToastStore.setState({ toasts: [] });
  ({ rerender } = render(<Probe title="Delete hermes-agent" />));
});

it("tells nobody about a failure that arrived with the dialog still open", () => {
  // The mutant: drop the `dismissed.current` guard and toast unconditionally.
  // Both caller tests still pass, and the operator reads the same failure
  // twice — once inline beside the controls they may want to change, once as a
  // sticky toast the `suppressErrorToast` comments exist to prevent.
  let reported = true;
  act(() => {
    reported = hook.reportIfDismissed(new ApiError(500, "clone is in use"));
  });
  expect(reported).toBe(false);
  expect(toasts()).toHaveLength(0);
});

it("carries the reason, not just the fact, once the dialog is gone", () => {
  // The mutant: toast a bare "Action failed" with the error dropped. The
  // caller tests assert only that *something* reached the operator, so the
  // reason — the only thing that says what to do next — can go missing.
  act(() => {
    hook.noteDismissal();
    hook.reportIfDismissed(new ApiError(409, "the pass is 3 days old"));
  });
  expect(toasts()).toHaveLength(1);
  expect(toasts()[0].tone).toBe("error");
  expect(toasts()[0].title).toBe("Delete hermes-agent failed");
  expect(toasts()[0].message).toContain("the pass is 3 days old");
});

it("reports one dismissal once, so a retry's failure stays inline", () => {
  // The mutant: leave `dismissed.current` set after reporting. The operator
  // reopens the dialog, retries, fails again with it open — and gets a toast
  // for a failure the inline alert is already showing.
  act(() => {
    hook.noteDismissal();
    hook.reportIfDismissed(new ApiError(500, "first"));
  });
  let reported = true;
  act(() => {
    reported = hook.reportIfDismissed(new ApiError(500, "second"));
  });
  expect(reported).toBe(false);
  expect(toasts()).toHaveLength(1);
  expect(toasts()[0].message).toContain("first");
});

it("remembers a dismissal across a re-render, which is how a closing dialog arrives", () => {
  // The mutant: hold the flag in `useState` or a plain local. `onClose` sets
  // state, so the dismissal and the failure are never in the same render — a
  // flag that does not survive the re-render reports nothing, and the caller
  // tests cannot tell that apart from a correct hold-back.
  act(() => {
    hook.noteDismissal();
  });
  act(() => {
    rerender(<Probe title="Delete hermes-agent" />);
  });
  act(() => {
    hook.reportIfDismissed(new ApiError(500, "clone is in use"));
  });
  expect(toasts()).toHaveLength(1);
});
