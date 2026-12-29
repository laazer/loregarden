/**
 * Why an entry stopped, on request: the headline is a few words, and the
 * queue's own text and log open in a dialog.
 *
 * `.mq-log` is a bounded `overflow: auto` <pre> (lg-milestone-that-2215), so it
 * must be a tab stop: longer than its box, nothing else scrolls it without a mouse.
 */
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { MergeQueueEntry, MergeQueueView } from "../../../api/mergeQueueApi";
import queueFixture from "../../../test/fixtures/prod-shape/merge-queue-loregarden.json";
import { renderWithRouter } from "../../../test/renderWithRouter";
import { WhyStopped } from "../WhyStopped";

const entries = (queueFixture as unknown as MergeQueueView).entries;
const REGION = "Failing log tail";

function stopped(reason: MergeQueueEntry["stop_reason"]): MergeQueueEntry {
  const found = entries.find((entry) => entry.stop_reason === reason);
  if (!found) throw new Error(`the fixture has no entry stopped by ${reason}`);
  return found;
}

function open(entry: MergeQueueEntry) {
  renderWithRouter(<WhyStopped entry={entry} />);
  const why = screen.getByRole("button", { name: `Why PR #${entry.pr_number} stopped` });
  why.focus();
  fireEvent.click(why);
  return why;
}

describe("WhyStopped", () => {
  it("keeps the queue's text and log off the page until asked", () => {
    renderWithRouter(<WhyStopped entry={stopped("checks_failed")} />);
    expect(document.body.textContent).toBe("Why");
  });

  it("leads with what happened and what to do, then the record", () => {
    const entry = stopped("checks_failed");
    open(entry);
    expect(screen.getByRole("dialog", { name: "Checks failed" })).toBeInTheDocument();
    expect(entry.next_step).not.toBe("");
    const step = screen.getByText(entry.next_step);
    const record = screen.getByText(entry.detail);
    expect(step.compareDocumentPosition(record) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("names the conflicted files", () => {
    const entry = stopped("conflict");
    open(entry);
    expect(screen.getByRole("dialog", { name: "Conflicts with main" })).toBeInTheDocument();
    for (const file of entry.conflicted_files) expect(screen.getByText(file)).toBeInTheDocument();
  });

  it("makes the log a tab stop, reached from the reason above it — AC3", async () => {
    open(stopped("checks_failed"));
    const pane = screen.getByRole("group", { name: REGION });
    expect(pane).toHaveAttribute("tabindex", "0");
    expect(pane).toHaveClass("scroll-focus-ring");
    pane.focus();
    await userEvent.tab({ shift: true });
    expect(screen.getByRole("group", { name: "Full reason" })).toHaveFocus();
  });

  it("closes on Escape from inside the log and gives focus back — AC9", async () => {
    const why = open(stopped("checks_failed"));
    screen.getByRole("group", { name: REGION }).focus();
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(why).toHaveFocus();
  });

  it("renders no labelled pane for an entry that logged nothing — AC8", () => {
    const entry = { ...stopped("checks_failed"), log_tail: "" };
    open(entry);
    expect(screen.getByText(entry.detail)).toBeInTheDocument();
    expect(screen.queryByText(REGION)).toBeNull();
    expect(screen.queryByRole("group", { name: REGION })).toBeNull();
  });
});
