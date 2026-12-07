/**
 * S3, S6 and S7.5 — handing the value over.
 *
 * The question this surface answers (UX1): the action was refused, the message
 * names a path, how does the operator get it out of here? The answer is one
 * named control, and the thing worth asserting about it is that the clipboard
 * receives the WHOLE message — the clamp still clips pixels, so a copy that
 * trimmed, normalised or path-extracted would hand over exactly the broken
 * value the operator can already see.
 *
 * The fixture is the real 239-character refusal from the live database, pushed
 * through the real route (`ApiError` → `toastActionFailed` → `describeError`),
 * because the defect only exists at that length.
 *
 * S6.4 fence, deliberately honoured by omission: nothing here asserts how many
 * characters are visible or clipped. jsdom has no layout and `max-height:
 * 5.8em` hides nothing in it, so any such number would be an estimate wearing
 * a measurement's clothes. That measurement is `npm run visual-qa`'s.
 */

import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { LazyMotion, MotionConfig, domAnimation } from "motion/react";

import { ApiError } from "../../api/http";
import {
  CHAT_DELETE_REFUSAL_MESSAGE,
  CHAT_DELETE_REFUSAL_TITLE,
  CHAT_DELETE_REFUSAL_WORKTREE_PATH,
} from "../../test/chatDeleteRefusal";
import { pushToast, toastActionFailed, useToastStore } from "../../state/toastStore";
import { ToastHost } from "../ToastHost";

const writeText = jest.fn<Promise<void>, [string]>();

beforeEach(() => {
  jest.clearAllMocks();
  writeText.mockResolvedValue(undefined);
  useToastStore.getState().clear();
});

/**
 * `userEvent.setup()` installs a clipboard stub of its own, so the stub this
 * file asserts against has to be defined AFTER it. Defined before, every
 * assertion about what reached the clipboard reads zero calls while the button
 * still says "Copied" — a test that fails for a reason that has nothing to do
 * with the criterion.
 */
function setupUser() {
  const user = userEvent.setup();
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  return user;
}

/** The host under the app's own motion providers, as AppLayout mounts it. */
function renderHost() {
  return render(
    <LazyMotion features={domAnimation} strict>
      <MotionConfig reducedMotion="user">
        <ToastHost />
      </MotionConfig>
    </LazyMotion>,
  );
}

/** The refusal exactly as the operator meets it: server detail through the store. */
function raiseRefusal() {
  act(() => {
    toastActionFailed(CHAT_DELETE_REFUSAL_TITLE, new ApiError(409, CHAT_DELETE_REFUSAL_MESSAGE));
  });
}

const COPY_NAME = `Copy message: ${CHAT_DELETE_REFUSAL_TITLE} failed`;
const COPIED_NAME = `Copied message: ${CHAT_DELETE_REFUSAL_TITLE} failed`;

describe("S6.1 — the fixture is the real refusal, at its real length", () => {
  it("is 239 characters, with the 86-character path at 108-194", () => {
    // Asserted so a later edit cannot quietly shorten the fixture back into the
    // short string UX3 forbids — which would leave every test below passing
    // while covering none of the case the ticket is about.
    expect(CHAT_DELETE_REFUSAL_MESSAGE).toHaveLength(239);
    expect(CHAT_DELETE_REFUSAL_WORKTREE_PATH).toHaveLength(86);
    expect(CHAT_DELETE_REFUSAL_MESSAGE.indexOf(CHAT_DELETE_REFUSAL_WORKTREE_PATH)).toBe(108);
  });

  it("S6.2 — reaches toast.message verbatim through the real route", () => {
    raiseRefusal();

    const [toast] = useToastStore.getState().toasts;
    expect(toast.title).toBe("Delete session failed");
    expect(toast.message).toBe(CHAT_DELETE_REFUSAL_MESSAGE);
  });
});

describe("S3 — the copy control", () => {
  it("S3.1 — renders a copy control for a toast that carries a message", () => {
    renderHost();
    raiseRefusal();

    expect(screen.getByRole("button", { name: COPY_NAME })).toBeInTheDocument();
  });

  it("S3.1 — renders no copy control at all for a toast with no message", () => {
    // UX8: nothing, not a disabled button. A disabled control is a promise the
    // surface cannot keep, and it takes a tab stop to say so.
    renderHost();
    act(() => {
      pushToast({ tone: "error", title: "Save file failed" });
    });

    expect(screen.queryByRole("button", { name: /^Copy/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Dismiss: Save file failed" })).toBeInTheDocument();
  });

  it("S3.3 — puts the whole of toast.message on the clipboard, character for character", async () => {
    const user = setupUser();
    renderHost();
    raiseRefusal();

    await user.click(screen.getByRole("button", { name: COPY_NAME }));

    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    const copied = writeText.mock.calls[0][0];
    expect(copied).toBe(CHAT_DELETE_REFUSAL_MESSAGE);
    expect(copied).toHaveLength(239);
    expect(copied).toContain(CHAT_DELETE_REFUSAL_WORKTREE_PATH);
  });

  it("S3.2 — names its own toast, before and after the copy", async () => {
    const user = setupUser();
    renderHost();
    raiseRefusal();

    await user.click(screen.getByRole("button", { name: COPY_NAME }));

    await waitFor(() =>
      expect(screen.getByRole("button", { name: COPIED_NAME })).toBeInTheDocument(),
    );
  });

  it("S3.2 — two stacked toasts present two distinct copy controls", () => {
    renderHost();
    act(() => {
      pushToast({ tone: "error", title: "Delete session failed", message: "a path" });
      pushToast({ tone: "error", title: "Start run failed", message: "worktree is dirty" });
    });

    const names = screen
      .getAllByRole("button", { name: /^Copy message: / })
      .map((button) => button.getAttribute("aria-label"));
    expect(names).toEqual(["Copy message: Delete session failed", "Copy message: Start run failed"]);
  });

  it("S3.2 — four stacked toasts do not present four controls with one name", () => {
    renderHost();
    act(() => {
      for (const n of [1, 2, 3, 4]) {
        pushToast({ tone: "error", title: `Action ${n} failed`, message: `detail ${n}` });
      }
    });

    const names = screen
      .getAllByRole("button", { name: /^Copy message: / })
      .map((button) => button.getAttribute("aria-label"));
    expect(new Set(names).size).toBe(4);
  });

  it("S3.4 — the control column is copy then close, in DOM and in tab order", async () => {
    const user = setupUser();
    renderHost();
    raiseRefusal();

    const toast = screen.getByRole("alert");
    const copy = screen.getByRole("button", { name: COPY_NAME });
    const close = screen.getByRole("button", { name: "Dismiss: Delete session failed" });

    // Glyph, body, copy, close: the copy control precedes the close button, and
    // both follow the message, so reading order and tab order agree.
    expect(copy.compareDocumentPosition(close) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(toast.querySelector(".toast__body")).not.toBeNull();
    expect(
      toast
        .querySelector(".toast__body")!
        .compareDocumentPosition(copy) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();

    act(() => copy.focus());
    await user.tab();
    expect(close).toHaveFocus();
  });

  it("S3.4 — adds no tabIndex anywhere in the toast", () => {
    renderHost();
    raiseRefusal();

    const toast = screen.getByRole("alert");
    expect(toast.hasAttribute("tabindex")).toBe(false);
    expect(toast.querySelectorAll("[tabindex]")).toHaveLength(0);
  });
});

describe("S7.5 — a clipboard refusal does not take the source toast with it", () => {
  it("adds a second toast and leaves the first one's id untouched", async () => {
    const user = setupUser();
    writeText.mockRejectedValue(new Error("Document is not focused"));
    Object.defineProperty(document, "execCommand", { value: () => false, configurable: true });

    renderHost();
    raiseRefusal();
    const sourceId = useToastStore.getState().toasts[0].id;

    await user.click(screen.getByRole("button", { name: COPY_NAME }));

    await waitFor(() => expect(useToastStore.getState().toasts).toHaveLength(2));
    const toasts = useToastStore.getState().toasts;
    expect(toasts.map((t) => t.title)).toEqual([
      "Delete session failed",
      "Couldn't copy message: Delete session failed",
    ]);
    // The source toast is the one the operator still needs: same id, same
    // message, still on screen. The dedupe cannot match it — different title.
    expect(toasts[0].id).toBe(sourceId);
    expect(toasts[0].message).toBe(CHAT_DELETE_REFUSAL_MESSAGE);
    // Read off the message node: its path is split into segment spans
    // (lg-milestone-that-1316), so no single element holds the whole string.
    const messages = Array.from(document.querySelectorAll(".toast__message"));
    expect(messages.map((node) => node.textContent)).toContain(CHAT_DELETE_REFUSAL_MESSAGE);
  });
});

/**
 * lg-work-model-2935 AC8 — the seam that keeps AC7's notice honest.
 *
 * The board's refusal toast renders a truncation notice FIRST — "<shown> of
 * <refused> shown — Copy message for all." — and then at most ONE refusal line
 * (AC7, amended round 2 on a measured 258px toast). `ToastItem` copies
 * `toast.message`, so that notice would be a false statement: Copy would hand
 * back the one line already on screen. `copyMessage` is the additive, optional
 * field that carries the uncapped list, and `ToastHost` prefers it as the copy
 * value.
 *
 * Two things stay exactly as they are, and both are asserted here because an
 * additive field is the kind of change that quietly moves them:
 *
 *  - the GATE on the copy control is `toast.message`, so a message-less toast
 *    still renders no control (UX8) even if something handed it a
 *    `copyMessage`;
 *  - the store's dedupe key is tone + title + message, with `copyMessage` out
 *    of it, so a repeated refusal still refreshes its twin in place rather than
 *    stacking.
 *
 * `copyMessage` is typed locally rather than read off `Toast`, so this suite
 * compiles before the field lands; the assertions are the contract.
 */

type WithCopyMessage = { copyMessage?: string };

/** The capped-vs-full pair the board produces, at the shape AC7 specifies. */
const CAPPED_TITLE = "5 of 6 not started";
const FULL_LINES = [
  "lg-board-a: It has no success criteria, so nothing says when it is done. — Add criteria",
  "lg-board-b: It has no success criteria, so nothing says when it is done. — Add criteria",
  "lg-board-c: It is still conceptual: the approach has not been tried. — Resolve conceptual",
  "lg-board-d: not ready: waiting on lg-board-a",
  "lg-board-e: It has no success criteria, so nothing says when it is done. — Add criteria",
];
const NOTICE = `1 of ${FULL_LINES.length} shown — Copy message for all.`;
// Notice FIRST, then one refusal line: the clamp can then never be what hides
// the notice (AC7 round 2).
const CAPPED_MESSAGE = [NOTICE, FULL_LINES[0]].join("\n");
const FULL_MESSAGE = FULL_LINES.join("\n");

function raiseCapped(over: Partial<WithCopyMessage> = {}) {
  act(() => {
    pushToast({
      tone: "warning",
      title: CAPPED_TITLE,
      message: CAPPED_MESSAGE,
      copyMessage: FULL_MESSAGE,
      ...over,
    } as Parameters<typeof pushToast>[0] & WithCopyMessage);
  });
}

const CAPPED_COPY_NAME = `Copy message: ${CAPPED_TITLE}`;

describe("AC8 — copyMessage is what the clipboard gets", () => {
  it("copies the UNCAPPED list, not the capped message on screen", async () => {
    // The whole point. MUTANT KILLED: leaving `value={toast.message}` alone
    // passes every existing assertion in this file and makes AC7's trailer a
    // lie — this is the only test that can tell the two apart.
    const user = setupUser();
    renderHost();
    raiseCapped();

    await user.click(screen.getByRole("button", { name: CAPPED_COPY_NAME }));

    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    const copied = writeText.mock.calls[0][0];
    expect(copied).toBe(FULL_MESSAGE);
    expect(copied.split("\n")).toHaveLength(5);
    expect(copied).not.toContain("shown — Copy message");
  });

  it("renders the CAPPED message, so the field changes nothing on screen", async () => {
    // MUTANT KILLED: rendering `copyMessage ?? message` in `.toast__message`
    // satisfies the clipboard test above and re-opens the silent 4-line clip
    // AC7 exists to close.
    renderHost();
    raiseCapped();

    const message = await screen.findByText(/1 of 5 shown — Copy message for all\./);
    expect(message.textContent).toBe(CAPPED_MESSAGE);
    expect(message.textContent).not.toContain("lg-board-e");
    // MUTANT KILLED: a host that reorders or re-joins the message could move
    // the notice below the clip, which is the defect round 2 measured.
    expect(message.textContent!.split("\n")[0]).toBe(NOTICE);
  });

  it("falls back to message for every toast that carries no copyMessage", async () => {
    // MUTANT KILLED: `value={toast.copyMessage}` with no fallback hands the
    // clipboard `undefined` on all 82 of the tree's other push sites.
    const user = setupUser();
    renderHost();
    raiseRefusal();

    await user.click(screen.getByRole("button", { name: COPY_NAME }));

    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    expect(writeText.mock.calls[0][0]).toBe(CHAT_DELETE_REFUSAL_MESSAGE);
  });

  it("renders no copy control for a message-less toast that carries a copyMessage", () => {
    // MUTANT KILLED: moving the gate to `toast.copyMessage ?? toast.message`
    // puts a control on a toast with nothing on screen to copy — UX8's
    // "nothing, not a disabled button" quietly inverted by an additive field.
    renderHost();
    act(() => {
      pushToast({
        tone: "warning",
        title: "Nothing on screen",
        copyMessage: FULL_MESSAGE,
      } as Parameters<typeof pushToast>[0] & WithCopyMessage);
    });

    expect(screen.queryByRole("button", { name: /^Copy/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Dismiss: Nothing on screen" })).toBeInTheDocument();
  });
});

describe("AC8 — the refusal toast's own announcement and controls", () => {
  it("is role=alert for the warning tone, with Copy and Close as tab stops", async () => {
    // A refusal nobody is told about is the silent failure this toast exists to
    // prevent (`ToastHost.tsx:144`: error and warning are alerts, info and
    // success are statuses).
    const user = setupUser();
    renderHost();
    raiseCapped();

    expect(await screen.findByRole("alert")).toHaveTextContent(CAPPED_TITLE);

    const copy = screen.getByRole("button", { name: CAPPED_COPY_NAME });
    const close = screen.getByRole("button", { name: `Dismiss: ${CAPPED_TITLE}` });
    await user.tab();
    expect(document.activeElement).toBe(copy);
    await user.tab();
    expect(document.activeElement).toBe(close);
  });

  it("does not move focus when it is raised over whatever the operator is doing", async () => {
    // AC8: "focus moves only when the operator closes it". A toast that stole
    // focus would take the keyboard away mid-edit on a 30s board poll.
    renderHost();
    const outside = document.createElement("button");
    document.body.appendChild(outside);
    outside.focus();

    raiseCapped();

    await screen.findByRole("alert");
    expect(document.activeElement).toBe(outside);
    outside.remove();
  });
});

describe("AC8 — the dedupe key is unchanged", () => {
  it("refreshes the twin in place when the same refusal is raised again", async () => {
    // tone + title + message, with `copyMessage` deliberately out of it: a
    // repeat keeps its id so React keeps the DOM node under the operator's
    // pointer mid-selection. An additive field added to the key would stack two
    // identical toasts instead.
    renderHost();
    raiseCapped();
    const first = useToastStore.getState().toasts[0].id;

    raiseCapped();

    const { toasts } = useToastStore.getState();
    expect(toasts).toHaveLength(1);
    expect(toasts[0].id).toBe(first);
  });

  it("still dedupes two pushes whose copyMessage differs, and keeps the later list", async () => {
    // Derived from the same refusal set as `message`, so two pushes that dedupe
    // on message cannot legitimately disagree on `copyMessage`. If one ever
    // does, the toast on screen must not be left describing one batch while its
    // clipboard carries another — the refreshed value wins, like every other
    // field in the refreshed bundle.
    renderHost();
    raiseCapped();
    raiseCapped({ copyMessage: `${FULL_MESSAGE}\nlg-board-f: refused` });

    const { toasts } = useToastStore.getState();
    expect(toasts).toHaveLength(1);
    expect((toasts[0] as unknown as WithCopyMessage).copyMessage).toContain("lg-board-f");
  });
});
