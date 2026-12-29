/**
 * R12 / AC12: one component carries BOTH the freshness state and the anchor age.
 *
 * Design decisions D1, D4, D5 and D6 in artifact
 * e4e79202-e8be-427a-a1aa-2e427a3c8e06; verbatim copy and thresholds in surface
 * record 0d4dad61-4147-489f-9924-5231539e3248 (lg-code-knowledge-1189).
 *
 * Why it exists: defect 6 of the surveyed reference. The published site rendered
 * neither the anchor date nor the hash list, so a reader could not tell a page
 * anchored yesterday from one anchored against deleted files.
 *
 * Props contract this stage fixes, since the criteria specify the SURFACE and
 * not the signature:
 *
 *   <DocumentFreshnessChip freshness={DocumentFreshness} className?=... />
 *
 * where `DocumentFreshness` is the shape that rides in the artifact row
 * (`api/types.ts`): { state, anchored_at, anchor_count, drifts,
 * foreign_citations, reason }. Recorded as an assumption on the ticket; if
 * implement picks another spelling these tests move with it and the behaviour
 * they pin does not.
 */

import { render, screen } from "@testing-library/react";

import type { DocumentFreshness } from "../../../api/types";
import { DocumentFreshnessChip } from "../DocumentFreshnessChip";

const ANCHORED_AT = "2026-12-10T00:00:00Z";

function freshness(overrides: Partial<DocumentFreshness> = {}): DocumentFreshness {
  return {
    state: "fresh",
    anchored_at: ANCHORED_AT,
    anchor_count: 7,
    drifts: [],
    foreign_citations: [],
    reason: "",
    ...overrides,
  };
}

/** D1's rendering: the word, then the age, in one chip. */
const WORDS: Record<DocumentFreshness["state"], string> = {
  fresh: "Fresh",
  drifted: "Drifted",
  unanchored: "Not anchored",
  source_gone: "Source gone",
  detector_unavailable: "Cannot check",
};

/** D4's mapping, which adds no tone to `lib/statusTone.ts`. */
const TONES: Record<DocumentFreshness["state"], string> = {
  fresh: "done",
  drifted: "wait",
  unanchored: "idle",
  source_gone: "bad",
  detector_unavailable: "you",
};

const STATES = Object.keys(WORDS) as DocumentFreshness["state"][];

describe("DocumentFreshnessChip", () => {
  it.each(STATES)("renders %s with its own word and its own tone", (state) => {
    const { container } = render(<DocumentFreshnessChip freshness={freshness({ state })} />);

    const chip = container.querySelector(".status-chip");
    expect(chip).not.toBeNull();
    expect(chip).toHaveAttribute("data-tone", TONES[state]);
    expect(chip!.textContent).toContain(WORDS[state]);
  });

  it("gives the five states five distinct words, because colour alone cannot carry them", () => {
    /**
     * BREAK: AC10 separates DRIFTED, SOURCE_GONE and DETECTOR_UNAVAILABLE by
     * name. Folding two of them onto one word — "Stale" — would satisfy a test
     * that only checks the tone, and would be the reference's defect 5 arriving
     * as the fix: a deleted file and an unavailable detector reading the same.
     */
    const words = STATES.map(
      (state) =>
        render(<DocumentFreshnessChip freshness={freshness({ state })} />).container.querySelector(
          ".status-chip",
        )!.textContent,
    );

    expect(new Set(words).size).toBe(5);
    expect(new Set(STATES.map((state) => TONES[state])).size).toBe(5);
  });

  it("renders the anchor age beside the state for every anchored state", () => {
    /** AC12: the state and the age are in the SAME component, never two. */
    for (const state of ["fresh", "drifted", "source_gone", "detector_unavailable"] as const) {
      const { container } = render(<DocumentFreshnessChip freshness={freshness({ state })} />);

      expect(container.querySelector(".status-chip")!.textContent).toMatch(
        new RegExp(`^${WORDS[state]} · \\d+d( ago)?$`),
      );
    }
  });

  it("renders UNANCHORED quietly: no age, the idle tone, and the title that says why", () => {
    /**
     * D5. It is 1,930 of 1,930 documents on day one, so it is the common case.
     * A mark that shouts on every row teaches the operator within a week to stop
     * reading the mark — defect 6 of the reference wearing the fix's own hat.
     */
    const { container } = render(
      <DocumentFreshnessChip freshness={freshness({ state: "unanchored", anchored_at: null, anchor_count: 0 })} />,
    );

    const chip = container.querySelector(".status-chip")!;
    expect(chip.textContent).toBe("Not anchored");
    expect(chip).toHaveAttribute("data-tone", "idle");
    expect(chip).toHaveAttribute("title", "Never anchored.");
    expect(chip.textContent).not.toMatch(/\d/);
  });

  it("never tones a chip by its age", () => {
    /**
     * D6 and AC1. A chip that went amber at 30 days would make a clock the most
     * visible definition of staleness in the product, which is the thing the
     * ticket rejects: a timestamp only tells you the clock moved. The measured
     * median document is 52 days old, so an age tint would colour most of the corpus.
     */
    const young = render(
      <DocumentFreshnessChip freshness={freshness({ anchored_at: "2026-12-28T00:00:00Z" })} />,
    ).container.querySelector(".status-chip");
    const old = render(
      <DocumentFreshnessChip freshness={freshness({ anchored_at: "2026-01-01T00:00:00Z" })} />,
    ).container.querySelector(".status-chip");

    expect(young!.getAttribute("data-tone")).toBe(old!.getAttribute("data-tone"));
    expect(young!.getAttribute("data-tone")).toBe("done");
  });

  it("is announced by its words alone, with the glyph hidden from assistive tech", () => {
    /** D1: a screen reader hears "Drifted · 19d", not "amber dot Drifted". */
    const { container } = render(
      <DocumentFreshnessChip freshness={freshness({ state: "drifted" })} />,
    );

    expect(container.querySelector(".status-chip-glyph")).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByText(/^Drifted ·/)).toBeInTheDocument();
  });

  it("is a chip even when the row carries no freshness at all", () => {
    /**
     * BREAK: the empty state. An ABSENT chip is indistinguishable from a surface
     * that forgot to render one, which is precisely the reference's defect 6. A
     * document the server said nothing about reads `Not anchored`, not blank.
     */
    const { container } = render(<DocumentFreshnessChip freshness={undefined} />);

    const chip = container.querySelector(".status-chip");
    expect(chip).not.toBeNull();
    expect(chip!.textContent).toBe("Not anchored");
    expect(chip).toHaveAttribute("data-tone", "idle");
  });

  it("adds no tone of its own to the shared vocabulary", async () => {
    /**
     * D4 / threshold "New status tones added = 0". `statusTone.ts` exists
     * because green had come to mean four things; a sixth vocabulary would be
     * that mistake again, and it is the kind of thing a later chip adds quietly.
     */
    const { STATUS_TONE_COLORS } = await import("../../../lib/statusTone");

    expect(Object.keys(STATUS_TONE_COLORS).sort()).toEqual(
      ["bad", "done", "idle", "run", "wait", "you"],
    );
    expect(new Set(Object.values(TONES)).size).toBeLessThanOrEqual(
      Object.keys(STATUS_TONE_COLORS).length,
    );
  });
});

/**
 * lg-code-knowledge-1189, review (visual_qa): UNANCHORED is reached by more than
 * one road, and the chip may not assert the one it likes.
 *
 * `TITLES.unanchored` is the literal string "Never anchored.", and D1 scopes it
 * to "a document with no anchoring". But the server returns UNANCHORED for a
 * document that HAS an anchoring row whenever the anchor set is deficient — an
 * unattested foreign citation, or a cited source that was never anchored. The
 * chip then states something false about the row in front of it, and because the
 * server's own `reason` is appended to the same attribute it contradicts itself
 * inside one string.
 *
 * Measured in Chromium against a snapshot of the real corpus, after one
 * re-anchor of document 7c9f67fa (anchor_count 1, anchored_at set two minutes
 * earlier), the title attribute read verbatim:
 *
 *   "Never anchored. 2 citation(s) resolve to no file tracked here and nobody
 *    has attested that they name another repository: graphify/reflect.py,
 *    graphify/hooks.py"
 *
 * This ticket exists because absence of evidence was reported as positive
 * evidence; a chip that reports "never happened" about a thing that happened is
 * the same error pointed the other way, and it is the sentence an operator reads
 * to decide whether their re-anchor did anything.
 *
 * Pins the pattern, not the one site: the claim is only that a chip for an
 * anchored-but-not-fresh document does not tell the reader it was never
 * anchored, and that the age it does have is not withheld.
 */
it("does not claim a document with an anchoring was never anchored", () => {
  render(
    <DocumentFreshnessChip
      freshness={freshness({
        state: "unanchored",
        anchored_at: ANCHORED_AT,
        anchor_count: 1,
        foreign_citations: ["graphify/reflect.py", "graphify/hooks.py"],
        reason:
          "2 citation(s) resolve to no file tracked here and nobody has attested that they name another repository",
      })}
    />,
  );

  const chip = document.querySelector(".status-chip") as HTMLElement;
  expect(chip.getAttribute("title")).not.toMatch(/never anchored/i);
  // It was anchored, so the age D1 puts in this same component is known.
  expect(chip.textContent).toMatch(/·/);
});
