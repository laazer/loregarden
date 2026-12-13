/**
 * A keyboard way into the composer's drop zone (lg-carry-product-3300, R2).
 *
 * `ts_ux_states_check.cjs` rule 7 flagged `StudioChatComposer`'s box because it
 * takes dropped files and nothing in that file takes the same input another
 * way: anyone not dragging with a mouse could not attach a file to a studio
 * chat at all. This is the one finding of the three that costs a person
 * something real.
 *
 * The fix is structural — the composer renders `ComposerAttachButton` itself,
 * under the same `onFiles` gate its `onDrop` is under, so no caller can wire a
 * drop with no picker — and the three callers that render their own button in
 * `toolbar` today drop theirs in the same change. Hence the pair of claims
 * tested here: exactly one `Attach files` control per composer, never two, and
 * never zero where a drop works.
 */

import { fireEvent, render, screen } from "@testing-library/react";
import fs from "fs";
import path from "path";

import { StudioChatComposer } from "../StudioChat";

type ComposerProps = Partial<Parameters<typeof StudioChatComposer>[0]>;

function renderComposer(props: ComposerProps = {}) {
  return render(
    <StudioChatComposer
      value=""
      onChange={jest.fn()}
      onSubmit={jest.fn()}
      placeholder="Message"
      sendLabel="Send"
      {...props}
    />,
  );
}

const aFile = () => new File(["hello"], "notes.txt", { type: "text/plain" });

const attachButton = () => screen.queryByRole("button", { name: "Attach files" });

describe("the composer's file picker", () => {
  // AC2 / AC9: the drop path and the picker are gated on the same prop, so they
  // can never be configured apart.
  it("renders exactly one Attach files control when onFiles is wired", () => {
    const onFiles = jest.fn();
    renderComposer({ onFiles });

    expect(screen.getAllByRole("button", { name: "Attach files" })).toHaveLength(1);
  });

  // AC9: a composer with no drop path offers no picker either — the three
  // callers that pass no `onFiles` (TicketChatView ×2, TicketStudioChat) gain
  // nothing and show nothing.
  it("renders no Attach files control when onFiles is absent", () => {
    renderComposer();

    expect(attachButton()).not.toBeInTheDocument();
    // And nothing claims a picker exists either.
    expect(document.querySelector('input[type="file"]')).toBeNull();
  });

  // AC2: "a keyboard-reachable `<input type="file">` in the rendered DOM" is
  // the criterion — asserting the button alone would pass on a paperclip that
  // opens nothing.
  it("renders a real file input behind the button", () => {
    renderComposer({ onFiles: jest.fn() });

    const input = document.querySelector('input[type="file"]') as HTMLInputElement | null;
    expect(input).not.toBeNull();
    expect(input).toHaveAttribute("multiple");
  });

  // AC10: the input stays out of the tab order and out of the accessibility
  // tree — the picker is reached through the named button, and a screen reader
  // never announces a bare file input.
  it("keeps the input out of the tab order and hidden from assistive tech", () => {
    renderComposer({ onFiles: jest.fn() });

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    expect(input).toHaveAttribute("tabindex", "-1");
    expect(input).toHaveAttribute("aria-hidden");
  });

  // AC2: both paths call the same `onFiles`, so a picked file reaches the same
  // attachment tray a dropped one does. Asserting only that the picker fires
  // *something* would pass on a second, divergent code path.
  it("hands a picked file to the same onFiles the drop path calls", () => {
    const onFiles = jest.fn();
    const { container } = renderComposer({ onFiles });

    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [aFile()] } });

    expect(onFiles).toHaveBeenCalledTimes(1);
    expect(onFiles).toHaveBeenCalledWith([expect.objectContaining({ name: "notes.txt" })]);

    onFiles.mockClear();
    fireEvent.drop(container.querySelector(".lg-chat-composer") as HTMLElement, {
      dataTransfer: { files: [aFile()], types: ["Files"] },
    });

    expect(onFiles).toHaveBeenCalledTimes(1);
    expect(onFiles).toHaveBeenCalledWith([expect.objectContaining({ name: "notes.txt" })]);
  });

  // AC10: the paperclip sits in the toolbar's tab order ahead of the send
  // control. Mutant killed: rendering it after `toolbar` and the spacer, which
  // puts it past Send and makes the keyboard order read backwards.
  it("sits ahead of the send control in tab order", () => {
    const { container } = renderComposer({ onFiles: jest.fn() });

    const paperclip = screen.getByRole("button", { name: "Attach files" });
    const send = container.querySelector(".lg-chat-composer-send") as HTMLElement;
    expect(send).not.toBeNull();
    expect(paperclip.compareDocumentPosition(send) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(paperclip).not.toHaveAttribute("tabindex", "-1");
  });

  // AC10: `toolbar` content a caller still passes keeps its place, and the
  // paperclip is additional rather than a replacement — otherwise migrating the
  // three callers would silently drop their menus.
  it("renders the caller's toolbar content alongside the paperclip", () => {
    renderComposer({
      onFiles: jest.fn(),
      toolbar: <button type="button">Chat options</button>,
    });

    expect(screen.getByRole("button", { name: "Attach files" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Chat options" })).toBeInTheDocument();
  });

  // Mutant killed: rendering the paperclip with no `disabled` wiring.
  // `BaxterChatPage.tsx:197` passes `disabled={blocked}` today and also passes
  // `disabled={blocked}` to the composer, so dropping that caller's button
  // without forwarding the composer's own `disabled` loses a live behaviour:
  // a blocked chat would offer a paperclip that attaches to nothing.
  it("disables the paperclip when the composer is disabled", () => {
    renderComposer({ onFiles: jest.fn(), disabled: true });

    expect(screen.getByRole("button", { name: "Attach files" })).toBeDisabled();
  });
});

/**
 * Two claims jsdom cannot answer, because they are about what the *gate* reads
 * and about files this test does not render.
 *
 * Rule 7's drop-zone branch is a regex over the file's own text
 * (`ts_ux_states_check.cjs:793` tests `/type\s*=\s*["']file["']/`), so an
 * imported component is invisible to it — the real control and a `ux-ok:`
 * waiver naming it are both required, and the waiver is never a substitute.
 * And "exactly one per composer, never two" depends on three caller files
 * dropping their own button, which only a source read can confirm without
 * rendering three pages.
 */
describe("StudioChat.tsx and its callers, as source text", () => {
  const SRC = path.resolve(__dirname, "../../..");
  const read = (relative: string) => fs.readFileSync(path.join(SRC, relative), "utf8");

  const STUDIO_CHAT = "components/studio/StudioChat.tsx";

  it("renders ComposerAttachButton rather than duplicating the input", () => {
    const source = read(STUDIO_CHAT);

    expect(source).toMatch(/ComposerAttachButton/);
    // Out of scope, explicitly: duplicating the input, ATTACHMENT_ACCEPT or the
    // value reset into this file to satisfy rule 7's textual test.
    expect(source).not.toMatch(/type\s*=\s*["']file["']/);
    expect(source).not.toMatch(/ATTACHMENT_ACCEPT/);
  });

  it("waives rule 7 by naming the component that holds the input", () => {
    const source = read(STUDIO_CHAT);

    const marker = source.indexOf("ux-ok:");
    expect(marker).toBeGreaterThan(-1);
    const waiver = source.slice(marker, marker + 400);
    // It must name the component the gate cannot see…
    expect(waiver).toMatch(/ComposerAttachButton/);
    // …and point at where that input actually lives.
    expect(waiver).toMatch(/ComposerAttachments/);
    expect(waiver.replace("ux-ok:", "").trim().length).toBeGreaterThanOrEqual(12);
  });

  // AC9: "exactly one `Attach files` control per composer, never two." Dropping
  // the callers' buttons in the same change as adding the composer's own is the
  // only ordering that never shows two at once.
  it.each([
    "pages/BaxterChatPage.tsx",
    "pages/HomePage.tsx",
    "components/views/primitives/chatSessionPrimitive.tsx",
  ])("no longer renders its own ComposerAttachButton: %s", (relative) => {
    expect(read(relative)).not.toMatch(/<ComposerAttachButton\b/);
  });

  // `AppActionBar.tsx:453` is not a StudioChatComposer and is untouched — a
  // sweep that deleted every `<ComposerAttachButton/>` in the tree would take
  // its paperclip away too, and `AppActionBar.test.tsx` is where that would
  // surface. Pinned here so the intent is written down beside the sweep.
  it("leaves AppActionBar's own paperclip alone", () => {
    expect(read("components/AppActionBar.tsx")).toMatch(/<ComposerAttachButton\b/);
  });
});
