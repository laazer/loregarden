/**
 * The submit-panel toggle's accessibility contract (lg-carry-product-3300, R1).
 *
 * `ts_ux_states_check.cjs` rule 6 flagged this button because it flips
 * `showSubmit` on click and exposed none of aria-pressed/expanded/checked/
 * selected: on and off looked identical to a screen reader or an agent.
 *
 * The gate only checks that *one of the four attributes is present*, so a
 * hardcoded `aria-expanded={true}` clears it and leaves the defect intact.
 * Every assertion below is written against that mutant: the attribute must
 * track `showSubmit` through the toggle AND through the other paths that write
 * it, must point at the panel it discloses with a per-instance id, and must
 * still render on the disabled control rather than disappearing.
 */

import { fireEvent, screen, within } from "@testing-library/react";

import { renderWithRouter as render } from "../../test/renderWithRouter";
import { InlineCodeDiffReview } from "../InlineCodeDiffReview";
import type { DiffArtifact } from "../../api/types";
import { listTicketDiffComments, type TicketDiffComment } from "../../lib/diffReviewApi";

jest.mock("../../lib/diffReviewApi", () => ({
  ...jest.requireActual("../../lib/diffReviewApi"),
  listTicketDiffComments: jest.fn(),
  addTicketDiffComment: jest.fn(),
  submitTicketDiffReviewToAgent: jest.fn(),
}));

const mockList = listTicketDiffComments as jest.MockedFunction<typeof listTicketDiffComments>;

const SUBMIT_LABEL = "Submit review to agent";

const diff: DiffArtifact = {
  file: "client/src/app.ts",
  add: "+2",
  del: "-1",
  files: "1 file",
  sections: [
    {
      path: "client/src/app.ts",
      add: 2,
      del: 1,
      lines: [
        { type: "h", ln: "", text: "@@ -1,2 +1,3 @@" },
        { type: "a", ln: "1", text: "+const a = 1;" },
        { type: "d", ln: "2", text: "-const b = 2;" },
      ],
    },
  ],
};

const openComment: TicketDiffComment = {
  id: "comment-1",
  ticket_id: "ticket-1",
  file_path: "client/src/app.ts",
  line_index: 1,
  line_kind: "a",
  content: "This needs a test.",
  resolved: false,
  created_at: "2026-01-01T00:00:00Z",
  created_by: "reviewer",
  updated_at: "2026-01-01T00:00:00Z",
};

/** Renders the review with `comments` already loaded, and settles that load. */
async function renderReview(comments: TicketDiffComment[] = [openComment]) {
  mockList.mockResolvedValue({ comments, total: comments.length });
  const result = render(<InlineCodeDiffReview ticketId="ticket-1" diff={diff} />);
  // The count in the toolbar is the tell that the comment load landed; without
  // waiting for it the toggle is still disabled for the wrong reason.
  await screen.findByText(
    `${comments.filter((c) => !c.resolved).length} open comment${
      comments.filter((c) => !c.resolved).length === 1 ? "" : "s"
    }`,
  );
  return result;
}

const toggle = () => screen.getByRole("button", { name: SUBMIT_LABEL });

beforeEach(() => {
  jest.clearAllMocks();
});

describe("the submit-panel disclosure toggle", () => {
  // AC1 / AC11: aria-expanded is the attribute a disclosure owes, and the three
  // latching attributes are the wrong answer for a control that opens a panel.
  it("exposes aria-expanded and none of the latching attributes", async () => {
    await renderReview();

    const button = toggle();
    expect(button).toHaveAttribute("aria-expanded");
    expect(button).not.toHaveAttribute("aria-pressed");
    expect(button).not.toHaveAttribute("aria-checked");
    expect(button).not.toHaveAttribute("aria-selected");
  });

  // AC12. The weakness: rule 6 passes on a hardcoded `aria-expanded={true}`,
  // and a one-shot assertion of either value passes on a hardcoded constant.
  // Reading it closed, open, then closed again is what rules both constants out.
  it("reads false, then true, then false again across the toggle", async () => {
    await renderReview();

    expect(toggle()).toHaveAttribute("aria-expanded", "false");

    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-expanded", "true");

    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
  });

  // Mutant killed: an implementation that keeps its own `const [aria, setAria]`
  // beside the toggle's onClick instead of binding `showSubmit`. The three
  // other writers of that state (:708, :732, :876) would then drift from it.
  // Cancel is the cheapest of those three to reach from a test.
  it("follows showSubmit when the panel closes itself rather than the toggle", async () => {
    await renderReview();

    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-expanded", "true");

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(toggle()).toHaveAttribute("aria-expanded", "false");
  });

  // AC1: aria-controls has to name the panel, not merely exist. Asserting the
  // panel carries that exact id is what separates a real pointer from a
  // plausible-looking string.
  it("points aria-controls at the submit panel that actually opens", async () => {
    const { container } = await renderReview();

    const controls = toggle().getAttribute("aria-controls");
    expect(controls).toBeTruthy();

    fireEvent.click(toggle());

    const panel = container.querySelector(".inline-code-diff-submit");
    expect(panel).not.toBeNull();
    expect(panel).toHaveAttribute("id", controls as string);
    // And it is the panel, not some other node that happens to hold the id.
    expect(
      within(panel as HTMLElement).getByRole("button", { name: "Send to agent" }),
    ).toBeInTheDocument();
  });

  // Mutant killed: `aria-controls="inline-code-diff-submit"` as a literal. Two
  // reviews on one page (a ticket's diff beside a branch's) would then both
  // claim the same id, and a screen reader would follow the wrong one. A
  // useId()-derived id is unique per instance; a literal is not.
  it("gives each review instance its own panel id", async () => {
    mockList.mockResolvedValue({ comments: [openComment], total: 1 });
    render(
      <>
        <InlineCodeDiffReview ticketId="ticket-1" diff={diff} submitActionLabel="Submit A" />
        <InlineCodeDiffReview ticketId="ticket-2" diff={diff} submitActionLabel="Submit B" />
      </>,
    );

    const a = await screen.findByRole("button", { name: "Submit A" });
    const b = await screen.findByRole("button", { name: "Submit B" });

    expect(a.getAttribute("aria-controls")).toBeTruthy();
    expect(b.getAttribute("aria-controls")).toBeTruthy();
    expect(a.getAttribute("aria-controls")).not.toBe(b.getAttribute("aria-controls"));
  });

  // AC12's last clause. A disabled control still owes its state: rendering the
  // attribute only when the button is usable is the omission rule 6 fires on,
  // and `unresolvedCount === 0` is the common case (the live maximum open
  // comment count is 1), so it would be the state most operators meet.
  it("still reports aria-expanded=false while disabled with no open comments", async () => {
    await renderReview([{ ...openComment, resolved: true }]);

    const button = toggle();
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("aria-expanded", "false");
  });
});
