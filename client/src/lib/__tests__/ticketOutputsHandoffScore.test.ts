import type { TicketArtifactItem } from "../../api/types";
import { outputBadge } from "../ticketOutputs";

function handoffArtifact(handoff: Record<string, unknown>): TicketArtifactItem {
  return {
    id: "a1",
    kind: "handoff",
    title: "test_designer → test_breaker",
    run_id: null,
    stage_key: null,
    system: false,
    evidence_kind: "",
    commit_sha: "",
    created_at: null,
    content_bytes: 0,
    content: { handoff },
  };
}

describe("a handoff's badge", () => {
  it("counts the claims that still stand, not the gate's complete-with-evidence count", () => {
    const badge = outputBadge(
      handoffArtifact({ required_items_met: 3, required_items_proven: 1, total_required_items: 3 }),
    );

    expect(badge).toEqual({ text: "1/3 required proven", tone: "warn" });
  });

  it("reads a handoff written before the strict count had its own field from required_items_met", () => {
    const badge = outputBadge(handoffArtifact({ required_items_met: 2, total_required_items: 2 }));

    expect(badge).toEqual({ text: "2/2 required proven", tone: "good" });
  });
});
