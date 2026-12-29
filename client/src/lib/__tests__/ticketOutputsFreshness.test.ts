/**
 * The seam between the listing row and the reader header.
 *
 * `openOutput` is the ONLY producer of a `ReaderDocument` from an artifact feed
 * row, so it is the only place `ReaderDocument.freshness` can ever be set. The
 * surfaces suite feeds `useReaderStore.open()` by hand, which is why it is green
 * while the running app renders no chip, no `Re-anchor…` button and never mounts
 * the modal: every one of those is gated on a field nothing assigns.
 */
import type { DocumentFreshness, TicketArtifactItem } from "../../api/types";
import { useReaderStore } from "../../state/readerStore";
import { openOutput } from "../ticketOutputs";

const UNANCHORED: DocumentFreshness = {
  state: "unanchored",
  anchored_at: null,
  anchor_count: 0,
  drifts: [],
  foreign_citations: [],
  reason: "this document has never been anchored to any source",
};

const DRIFTED: DocumentFreshness = {
  state: "drifted",
  anchored_at: "2026-12-10T00:00:00Z",
  anchor_count: 7,
  drifts: [{ path: "server/loregarden/services/gates/gate_runner.py", drift: "changed" }],
  foreign_citations: [],
  reason: "1 of 7 anchored files has changed",
};

function documentRow(freshness: DocumentFreshness | undefined): TicketArtifactItem {
  return {
    id: "a1",
    kind: "finding",
    title: "Prior art — reference survey",
    run_id: null,
    stage_key: null,
    system: false,
    evidence_kind: "",
    commit_sha: "",
    created_at: null,
    content_bytes: 0,
    content: { format: "markdown", body: "# Prior art" },
    freshness,
  };
}

describe("openOutput carries the row's freshness onto the reader document", () => {
  beforeEach(() => {
    useReaderStore.getState().close();
  });

  // Every state, not just one: a fix that threads the field for the state it was
  // reported against and drops the rest is the same defect with a smaller mouth.
  it.each([
    ["unanchored", UNANCHORED],
    ["drifted", DRIFTED],
  ])("carries %s through, so the reader reads the state the row showed", (_label, freshness) => {
    openOutput(documentRow(freshness), { ticketId: "t1" });

    expect(useReaderStore.getState().document?.freshness).toEqual(freshness);
  });

  it("leaves freshness absent for a row the server said nothing about", () => {
    openOutput(documentRow(undefined), { ticketId: "t1" });

    expect(useReaderStore.getState().document?.freshness).toBeUndefined();
  });
});
