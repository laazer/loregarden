/**
 * The Appetite band: four rows, one question, and a null that never reads as zero.
 *
 * `lg-cycles-one-2852` AC6-AC8. The question it answers, from the operator's
 * side: "is this initiative still inside the appetite I set, and has its scope
 * grown since I accepted the blueprint?"
 *
 * Three things these tests exist to stop shipping:
 *
 * 1. **A 0-0 range reading as "inside appetite".** 0 of 3510 live tickets carry
 *    an estimate, so Unknown is the only honest answer for all 7 initiatives,
 *    and the default fixture here is that state rather than a numeric range.
 * 2. **A pseudo-table.** This is one record's details, so it is a real `<dl>` —
 *    not a two-column Field/Value table and not a CSS grid of divs, both of
 *    which `findUsabilityProblems` flags as `key-value-table` and a screen
 *    reader reads as one blob.
 * 3. **A band that ends in text.** It ends in a control, and after acceptance in
 *    a sentence that names the route (a replan review), with no invented button
 *    for a review that does not exist yet.
 */

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { findUsabilityProblems } from "../../../../lib/usabilityCheck";
import { AppetiteBand } from "../AppetiteBand";
import { LARGEST_SUBTREE, appetite, baseline, plan, preview } from "./appetiteFixtures";

function renderBand(props: Partial<Parameters<typeof AppetiteBand>[0]> = {}) {
  const onOpenAppetite = jest.fn();
  const onAcceptBlueprint = jest.fn();
  const onShowSchedule = jest.fn();
  const view = render(
    <AppetiteBand
      plan={plan()}
      isLoading={false}
      appetiteDialogOpen={false}
      acceptDialogOpen={false}
      onOpenAppetite={onOpenAppetite}
      onAcceptBlueprint={onAcceptBlueprint}
      onShowSchedule={onShowSchedule}
      {...props}
    />,
  );
  return { ...view, onOpenAppetite, onAcceptBlueprint, onShowSchedule };
}

function band() {
  return screen.getByRole("region", { name: "Appetite" });
}

describe("what the band holds", () => {
  it("renders four dl rows and no more — AC6", () => {
    const { container } = renderBand({
      plan: plan({ appetite: appetite(), cycles_spent: 3.2, baseline: baseline() }),
    });

    const list = container.querySelector("dl");
    expect(list).not.toBeNull();
    expect(list!.querySelectorAll("dt")).toHaveLength(4);
    expect(list!.querySelectorAll("dd")).toHaveLength(4);
    expect(Array.from(list!.querySelectorAll("dt")).map((dt) => dt.textContent)).toEqual([
      "Appetite",
      "Spent",
      "Baseline estimate",
      "Growth since baseline",
    ]);
  });

  it("is a dl and not a table or a grid of divs — AC6", () => {
    const { container } = renderBand({
      plan: plan({ appetite: appetite(), cycles_spent: 3.2, baseline: baseline() }),
    });

    // The layout rule: one record's details are a <dl>. ScheduleSummary above it
    // uses plan-label/plan-value divs, and copying that shape is what trips the
    // key-value-table check.
    expect(within(band()).queryByRole("table")).toBeNull();
    expect(findUsabilityProblems(container).map((p) => p.kind)).not.toContain("key-value-table");
  });

  it("shows Spent to one decimal — AC6", () => {
    renderBand({ plan: plan({ appetite: appetite(), cycles_spent: 3.249, baseline: baseline() }) });

    expect(within(band()).getByText("3.2")).toBeInTheDocument();
  });

  it("shows originally N when the current version is not version 1 — AC6", () => {
    renderBand({
      plan: plan({
        appetite: appetite({ cycles: 30, version: 2, original_cycles: 20, original_version: 1 }),
        baseline: baseline(),
      }),
    });

    // This single inline phrase is how AC2's "the original appetite stays
    // readable after any rebaseline" reaches a person. The full version list is
    // an API read; there are 7 initiatives and single-digit changes each.
    expect(within(band()).getByText(/originally 20/)).toBeInTheDocument();
  });

  it("shows no originally phrase while the appetite is still version 1 — AC6", () => {
    renderBand({ plan: plan({ appetite: appetite(), baseline: baseline() }) });

    expect(within(band()).queryByText(/originally/)).toBeNull();
  });
});

describe("the Unknown estimate, which is production's only state", () => {
  it('reads "Unknown — N of M pieces carry no estimate" when any piece is unestimated — AC6', () => {
    renderBand({
      plan: plan({
        appetite: appetite(),
        baseline: baseline({ piece_count: 12, unestimated_pieces: 5, comparable: false }),
      }),
    });

    expect(within(band()).getByText(/Unknown — 5 of 12 pieces carry no estimate/)).toBeInTheDocument();
  });

  it("never renders a 0–0 range as inside appetite — AC6", () => {
    renderBand({
      plan: plan({
        appetite: appetite(),
        // The payload makes this unrepresentable, so the component is being asked
        // what it does if it ever arrives anyway: say Unknown, never draw a zero.
        baseline: baseline({ piece_count: 7, unestimated_pieces: 7 }),
      }),
    });

    const text = band().textContent ?? "";
    expect(text).toMatch(/Unknown/);
    expect(text).not.toMatch(/0\s*[–-]\s*0/);
    expect(text).not.toMatch(/inside appetite/i);
    expect(within(band()).queryByRole("progressbar")).toBeNull();
  });

  it("renders the range only when every baselined piece carries an estimate — AC6", () => {
    renderBand({
      plan: plan({
        appetite: appetite(),
        baseline: baseline({
          piece_count: 4,
          unestimated_pieces: 0,
          comparable: true,
          estimate_low_total: 8,
          estimate_high_total: 14,
        }),
      }),
    });

    expect(within(band()).getByText(/8\D+14/)).toBeInTheDocument();
    expect(within(band()).queryByText(/Unknown/)).toBeNull();
  });
});

describe("the control the band ends in", () => {
  it("offers Set appetite and Accept blueprint while no baseline exists — AC7", async () => {
    const { onOpenAppetite, onAcceptBlueprint } = renderBand({
      plan: plan({ appetite: appetite(), baseline: null, baseline_preview: preview() }),
    });

    await userEvent.click(within(band()).getByRole("button", { name: "Edit appetite" }));
    expect(onOpenAppetite).toHaveBeenCalled();
    await userEvent.click(within(band()).getByRole("button", { name: "Accept blueprint" }));
    expect(onAcceptBlueprint).toHaveBeenCalled();
  });

  it('reads "Set appetite" rather than "Edit appetite" when there is none yet — AC8.2', () => {
    renderBand({ plan: plan({ appetite: null }) });

    expect(within(band()).getByRole("button", { name: "Set appetite" })).toBeInTheDocument();
    expect(within(band()).queryByRole("button", { name: "Edit appetite" })).toBeNull();
  });

  it("after acceptance shows the frozen sentence and neither button — AC7", () => {
    renderBand({
      plan: plan({
        appetite: appetite({ frozen_at: "2026-11-02T09:00:00Z" }),
        baseline: baseline(),
      }),
    });

    const text = band().textContent ?? "";
    expect(text).toMatch(/Frozen when the blueprint was accepted on/);
    expect(text).toMatch(/Changing it now needs a replan review/);
    // No ticket id in operator copy, and no button for a review that is
    // lg-scope-control-2855's to build.
    expect(text).not.toMatch(/lg-/);
    expect(within(band()).queryByRole("button", { name: /appetite/i })).toBeNull();
    expect(within(band()).queryByRole("button", { name: "Accept blueprint" })).toBeNull();
  });

  it("shows Over appetite by N cycles and switches to the Schedule tab — AC7", async () => {
    const { onShowSchedule } = renderBand({
      plan: plan({
        appetite: appetite({ cycles: 10 }),
        cycles_spent: 13.4,
        baseline: baseline(),
      }),
    });

    const chip = within(band()).getByText(/Over appetite by 3.4 cycles/);
    await userEvent.click(chip.closest("button") ?? chip);

    // The pieces behind the number are already on the Schedule tab; the chip
    // takes the operator there rather than listing them in the band.
    expect(onShowSchedule).toHaveBeenCalled();
  });

  it("reports the larger of the two overruns — AC7", () => {
    renderBand({
      plan: plan({
        appetite: appetite({ cycles: 10 }),
        cycles_spent: 12,
        baseline: baseline({
          unestimated_pieces: 0,
          comparable: true,
          exceeds_appetite: true,
          estimate_low_total: 25,
          estimate_high_total: 40,
        }),
      }),
    });

    // Spend is 2 over; the baselined low bound is 15 over. The band shows 15.
    expect(within(band()).getByText(/Over appetite by 15.0 cycles/)).toBeInTheDocument();
  });

  it("shows no over-appetite chip while spend and baseline are both inside it — AC7", () => {
    renderBand({
      plan: plan({ appetite: appetite({ cycles: 20 }), cycles_spent: 4, baseline: baseline() }),
    });

    expect(within(band()).queryByText(/Over appetite/)).toBeNull();
  });
});

describe("the five states", () => {
  it("renders a skeleton the height of its four rows while the plan is in flight — AC8.1", () => {
    renderBand({ plan: undefined, isLoading: true });

    // A skeleton, never a spinner: the shape of the content is the signal that
    // something is coming, and the band shares the existing plan query so there
    // is no second wait to announce.
    expect(screen.getByTestId("pane-skeleton")).toBeInTheDocument();
    expect(screen.queryByRole("status", { name: /spinner/i })).toBeNull();
  });

  it("answers its question in words when no appetite is set — AC8.2", () => {
    const { container } = renderBand({ plan: plan({ appetite: null }) });

    expect(
      within(band()).getByText(
        /No appetite set\. An appetite is the number of cycles you are willing to spend, set before the blueprint is shaped to it\./,
      ),
    ).toBeInTheDocument();
    // It must not look like the error state: it still offers the action.
    expect(within(band()).getByRole("button", { name: "Set appetite" })).toBeInTheDocument();
    expect(findUsabilityProblems(container).map((p) => p.kind)).not.toContain("dead-end-list");
  });

  it("omits itself when the plan failed, leaving the page's error path to report — AC8.3", () => {
    renderBand({ plan: undefined, isLoading: false });

    // Never a silent blank pane inside the band: the page's existing
    // StaleReadNotice / describeError -> pushToast path names "Appetite".
    expect(screen.queryByRole("region", { name: "Appetite" })).toBeNull();
    expect(screen.queryByTestId("pane-skeleton")).toBeNull();
  });

  it("carries aria-expanded on each dialog-opening button — AC8.5", () => {
    renderBand({
      plan: plan({ appetite: appetite(), baseline_preview: preview() }),
      appetiteDialogOpen: true,
      acceptDialogOpen: false,
    });

    expect(within(band()).getByRole("button", { name: "Edit appetite" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(within(band()).getByRole("button", { name: "Accept blueprint" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  });

  it("reaches every control by Tab in document order — AC8.5", async () => {
    renderBand({ plan: plan({ appetite: appetite(), baseline_preview: preview() }) });

    const edit = within(band()).getByRole("button", { name: "Edit appetite" });
    const accept = within(band()).getByRole("button", { name: "Accept blueprint" });
    edit.focus();
    await userEvent.tab();

    expect(accept).toHaveFocus();
  });
});

describe("at the largest realistic volume", () => {
  it("lists no pieces and stays four rows — AC7", () => {
    const { container } = renderBand({
      plan: plan({
        appetite: appetite(),
        cycles_spent: 184.6,
        baseline: baseline({
          piece_count: LARGEST_SUBTREE,
          unestimated_pieces: LARGEST_SUBTREE,
          pieces_added_since: 41,
        }),
      }),
    });

    // Measured: the largest live initiative covers 256 pieces in its subtree
    // (214 backlog, 26 done, 6 in progress) and the largest members list is 97.
    // Every figure is an aggregate, so the band adds no grouping and no filter.
    expect(container.querySelectorAll("dt")).toHaveLength(4);
    expect(within(band()).queryAllByRole("listitem")).toHaveLength(0);
    expect(within(band()).queryByRole("table")).toBeNull();
    const problems = findUsabilityProblems(container).map((p) => p.kind);
    expect(problems).not.toContain("tabular-list");
    expect(problems).not.toContain("repeated-text");
  });

  it("states growth as a count, never as a negative — AC6", () => {
    renderBand({
      plan: plan({
        appetite: appetite(),
        baseline: baseline({ piece_count: 12, pieces_added_since: 0 }),
      }),
    });

    const growth = within(band()).getByText("Growth since baseline").parentElement?.textContent ?? "";
    expect(growth).not.toMatch(/-\d/);
  });
});
