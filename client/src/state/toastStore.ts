import { create } from "zustand";

// Imported from `api/http`, where the class is defined, rather than through the
// `api/client` barrel: a test that mocks the barrel leaves `ApiError` undefined
// and `describeError` throws inside the failure it was called to describe.
import { ApiError } from "../api/http";

export type ToastTone = "error" | "warning" | "success" | "info";

export interface Toast {
  id: string;
  tone: ToastTone;
  title: string;
  message: string;
  /** ms on screen before auto-dismiss; 0 keeps it until dismissed. */
  duration: number;
  /**
   * Bumped every time this failure is raised again. A repeat keeps its `id`
   * so React keeps the DOM node — the node must not be remounted under the
   * operator's pointer mid-selection — and `useAutoDismiss` keys its deadline
   * on this instead, so the toast still says "still happening" with a fresh
   * clock. Taken from the monotonic `seq`, never a clock or a random, so the
   * arithmetic is exact under fake timers.
   */
  revision: number;
  /**
   * The live per-call claims on this toast, used as a set.
   *
   * A toast's identity is its `id`; a caller's handle is a claim. `push`
   * returns a claim, never an id, because a deduped push refreshes an existing
   * toast and so cannot hand back anything unique about it. `release` drops one
   * claim and takes the toast only when the set empties; `dismiss` takes the
   * toast outright, claims and all.
   */
  claims: string[];
}

export interface ToastInput {
  tone?: ToastTone;
  title: string;
  message?: string;
  duration?: number;
}

/**
 * An error toast is sticky, and that is a WCAG 2.2.1 (Timing Adjustable, Level
 * A) requirement rather than a preference: a bounded timer on content the
 * operator has to read and act on — a refusal naming an 86-character worktree
 * path they have to get to — fails it, and pause-on-hover mitigates it only for
 * someone holding a mouse. A caller with a failure that carries nothing to copy
 * and re-reports itself can still ask for a bounded one.
 */
const DEFAULT_DURATION: Record<ToastTone, number> = {
  error: 0,
  warning: 7000,
  success: 4000,
  info: 5000,
};

/**
 * Cap the stack. A failing poll or a bulk action can fail many times in a row,
 * and a wall of toasts hides the app instead of reporting on it.
 */
const MAX_TOASTS = 4;

let seq = 0;

/**
 * A claim id, from the same monotonic `seq` that mints toast ids and
 * `revision` — never a clock and never `Math.random()`, so the arithmetic
 * stays exact under fake timers. The `claim-` prefix keeps the two
 * vocabularies disjoint: no claim can ever be mistaken for a toast id.
 */
function mintClaim(): string {
  return `claim-${++seq}`;
}

interface ToastState {
  toasts: Toast[];
  /** Raise or refresh a toast, and return THIS CALL's claim on it. */
  push: (input: ToastInput) => string;
  /** Give up one claim; removes the toast only when its last claim goes. */
  release: (claimId: string) => void;
  /** Take the toast away now, claims and all — the operator's route. */
  dismiss: (id: string) => void;
  clear: () => void;
}

export const useToastStore = create<ToastState>((set, get) => ({
  toasts: [],
  push: (input) => {
    const tone = input.tone ?? "error";
    const raised = {
      tone,
      title: input.title,
      message: input.message ?? "",
      duration: input.duration ?? DEFAULT_DURATION[tone],
      revision: ++seq,
    };

    // A repeated failure refreshes its twin IN PLACE rather than stacking or
    // being re-raised with a new id: same id, same index, same DOM node — only
    // `revision` and `duration` move. A new id would remount the node, taking
    // the message out from under a pointer mid-selection, which is the defect
    // the dedupe was meant to help with.
    const existing = get().toasts.find(
      (toast) =>
        toast.tone === raised.tone &&
        toast.title === raised.title &&
        toast.message === raised.message,
    );
    if (existing) {
      // `claims` is built explicitly AFTER the spread, and is deliberately not
      // a field of `raised`: letting the refreshed bundle carry the claim set
      // would reset it to this call's claim alone, and the first caller to
      // settle would again take a toast its twin is still relying on — the
      // defect, for exactly the repeated-failure case the dedupe exists for.
      const claim = mintClaim();
      set((state) => ({
        toasts: state.toasts.map((toast) =>
          toast.id === existing.id
            ? { ...toast, ...raised, claims: [...toast.claims, claim] }
            : toast,
        ),
      }));
      return claim;
    }

    const toast: Toast = { id: `toast-${++seq}`, ...raised, claims: [mintClaim()] };
    set((state) => ({ toasts: [...state.toasts, toast].slice(-MAX_TOASTS) }));
    return toast.claims[0];
  },
  release: (claimId) =>
    set((state) => {
      // Only ever maps or filters the EXISTING array, so a claim held past its
      // toast's removal — by the close button, by a `MAX_TOASTS` eviction, or
      // by `clear()` — cannot resurrect it, and a claim is looked up by the
      // toast holding it rather than by its dedupe key, so it cannot take a
      // byte-identical twin raised after it.
      const holder = state.toasts.find((toast) => toast.claims.includes(claimId));
      if (!holder) return state;

      const remaining = holder.claims.filter((claim) => claim !== claimId);
      if (remaining.length === 0) {
        return { toasts: state.toasts.filter((toast) => toast.id !== holder.id) };
      }
      return {
        toasts: state.toasts.map((toast) =>
          toast.id === holder.id ? { ...toast, claims: remaining } : toast,
        ),
      };
    }),
  dismiss: (id) => set((state) => ({ toasts: state.toasts.filter((t) => t.id !== id) })),
  clear: () => set({ toasts: [] }),
}));

/** Push a toast from outside React (mutation cache, plain catch blocks). */
export function pushToast(input: ToastInput): string {
  return useToastStore.getState().push(input);
}

/**
 * Give up this call's claim on a toast pushed from outside React.
 *
 * The sibling of `pushToast`, for a sticky toast (`duration: 0`) that reports
 * an action still in flight: the caller holds the CLAIM `pushToast` returned
 * and releases it when the action settles, on either branch. The toast goes
 * when the last caller relying on it releases, so an overlapping twin keeps
 * its indicator.
 */
export function releaseToast(claimId: string): void {
  useToastStore.getState().release(claimId);
}

/**
 * Best readable line for whatever a rejected action threw.
 *
 * `fallback` is what the caller wants shown when the throw carries no message
 * of its own ("Failed to delete branch") — it replaces the inline
 * `err instanceof Error ? err.message : "…"` ternary, which loses the ApiError
 * status line and was copy-pasted across ~45 call sites.
 */
export function describeError(error: unknown, fallback = "Unexpected error"): string {
  if (error instanceof ApiError) {
    return error.message || `Request failed (${error.status})`;
  }
  if (error instanceof Error) {
    return error.message || error.name;
  }
  if (typeof error === "string" && error) return error;
  return fallback;
}

/**
 * The HTTP status a failed request carried, or null if it was not one.
 *
 * A sibling of `describeError`: the narrowing lives here so callers asking
 * "was this a 409?" do not each write their own `instanceof ApiError` at the
 * call site. Status is what distinguishes a refusal the caller may override
 * from one it may not.
 */
export function errorStatus(error: unknown): number | null {
  return error instanceof ApiError ? error.status : null;
}

/**
 * Report an action that did not complete.
 *
 * `title` names the action ("Delete ticket"), not the failure — the toast
 * appends "failed" so every call reads the same way.
 */
/**
 * A degraded-but-continuing step: the action still happened, and this names what
 * could not be checked or did not run alongside it.
 */
export function toastWarning(title: string, error: unknown, fallback: string): string {
  return pushToast({ tone: "warning", title, message: describeError(error, fallback) });
}

export interface ToastActionFailedOptions {
  /**
   * ms before the toast expires. Omitted, an error toast is sticky — the one
   * caller that passes it is `queryCache.onError`, whose cold-cache load
   * failure carries nothing to copy and re-reports itself on the next poll.
   */
  duration?: number;
}

export function toastActionFailed(
  title: string,
  error: unknown,
  options?: ToastActionFailedOptions,
): string {
  return pushToast({
    tone: "error",
    title: title.endsWith("failed") ? title : `${title} failed`,
    message: describeError(error),
    duration: options?.duration,
  });
}
