import { fireEvent, render, screen } from "@testing-library/react";

import { UpdateStateModal, type StateUpdateDraft } from "../UpdateStateModal";
import { statePatch } from "../../lib/stateUpdatePatch";
import type { TicketDetail } from "../../api/client";

/**
 * lg-living-map-3460 — parking a ticket from the Update State modal says what it
 * waits for.
 *
 * The server refuses to park without a reason. Before this the modal offered
 * Parked with nothing else, so choosing it would answer with a 400. Picking
 * Parked now asks what the ticket waits for, keeps Save off until that is said,
 * and sends it, with an optional day to look again.
 */

const TICKET = {
  id: "t1",
  external_id: "lg-adopt-from-3458",
  title: "Measure review dispatch-by-diff",
  state: "backlog",
  state_locked: false,
  workflow_stage_key: "triage",
  workflow_stage_status: "pending",
  stages: [{ key: "triage", name: "Triage", status: "pending", optional: false }],
} as unknown as TicketDetail;

function renderModal(ticket: TicketDetail = TICKET) {
  const onSave = jest.fn().mockResolvedValue(undefined);
  render(
    <UpdateStateModal
      open
      ticket={ticket}
      workflowStages={[]}
      isSaving={false}
      onClose={jest.fn()}
      onSave={onSave}
    />,
  );
  return { onSave };
}

function pickParked() {
  fireEvent.click(screen.getByRole("radio", { name: "Parked" }));
}

describe("UpdateStateModal parking", () => {
  it("asks what a ticket being parked waits for, and holds Save until it is said", () => {
    renderModal();
    expect(screen.queryByLabelText("What is it waiting for?")).toBeNull();

    pickParked();

    const reason = screen.getByLabelText("What is it waiting for?");
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    fireEvent.change(reason, { target: { value: "   " } });
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    fireEvent.change(reason, { target: { value: "The 30-day window to close" } });
    expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled();
  });

  it("sends the reason and the day to look again with the move to parked", () => {
    const { onSave } = renderModal();
    pickParked();
    fireEvent.change(screen.getByLabelText("What is it waiting for?"), {
      target: { value: " The 30-day window to close " },
    });
    fireEvent.change(screen.getByLabelText("Look again on (optional)"), {
      target: { value: "2099-01-18" },
    });

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    const [draft, original] = onSave.mock.calls[0] as [StateUpdateDraft, StateUpdateDraft];
    expect(statePatch(draft, original)).toEqual({
      state: "parked",
      auto_state: false,
      wait_reason: "The 30-day window to close",
      wake_at: "2099-01-18",
    });
  });

  it("asks nothing of a ticket already parked, or of any other move", () => {
    renderModal({ ...TICKET, state: "parked" } as TicketDetail);
    expect(screen.queryByLabelText("What is it waiting for?")).toBeNull();
  });
});

describe("statePatch", () => {
  const base: StateUpdateDraft = {
    state: "backlog",
    stateLocked: false,
    workflowStageKey: "triage",
    workflowStageStatus: "pending",
    stageStatuses: {},
    waitReason: "",
    wakeAt: "",
    waitsForPr: "",
  };

  it("leaves the wait out of a move to anything but parked", () => {
    const draft = { ...base, state: "in_progress" as const, waitReason: "stale text" };
    expect(statePatch(draft, base)).toEqual({ state: "in_progress", auto_state: false });
  });

  it("sends the pull request to wait for, and only when parking", () => {
    const named = { ...base, waitReason: "Launcher fix", waitsForPr: " laazer/lore-eden#92 " };
    expect(statePatch({ ...named, state: "parked" }, base)).toMatchObject({
      waits_for_pr: "laazer/lore-eden#92",
    });
    expect(statePatch({ ...named, state: "in_progress" }, base)).not.toHaveProperty("waits_for_pr");
  });

  it("sends no wake date when none was picked", () => {
    const draft = { ...base, state: "parked" as const, waitReason: "Needs a sign-off" };
    expect(statePatch(draft, base)).toEqual({
      state: "parked",
      auto_state: false,
      wait_reason: "Needs a sign-off",
    });
  });
});
