import { render, screen } from "@testing-library/react";

import type { Approval } from "../../api/client";
import type { TicketReviewKit } from "../../api/reviewApi";
import { renderWithRouter } from "../../test/renderWithRouter";
import { ApprovalCard } from "../ApprovalCard";
import { ReviewShotsPrimitive } from "../chat/primitives/ReviewShotsPrimitive";

const TICKET_ID = "1ea947ed-5a75-4e26-82f9-6d79c680e720";
const SHOT = "9325d8f1ddf8464b9d645b2e8fc82569.png";

const KIT: TicketReviewKit = {
  scene: "",
  steps: [
    {
      action: "Look at the three tiny people.",
      expect: "You can tell the builds apart.",
      wrong_if: "",
      judges: "look",
      why_person: "A glance judgment.",
    },
  ],
  nothing_to_judge: "",
  screenshots: [{ capture_id: SHOT, caption: "Style v0001 on hive_office", scene: "" }],
  links: [],
  requests: [],
  unreadable: [],
};

const GATE: Approval = {
  id: "appr_1",
  title: "Resolve Approval exit actions",
  level: "high",
  workspace_slug: "blobert",
  stage_key: "approval",
  stage_name: "Approval",
  impact: "Stage 'Approval' requires human sign-off before completion.",
  checklist: ["Look at the three tiny people. Expect: You can tell the builds apart."],
  review_kit: KIT,
  ticket_id: TICKET_ID,
  ticket_external_id: "blob-sprite-studio-189",
  kind: "workflow_gate",
  status: "pending",
  run_id: "",
  tool_name: "",
  tool_input_json: "{}",
  cli_adapter: "",
};

describe("a gate's review kit on its approval card", () => {
  it("shows the screenshots the review captured, each opening full size", () => {
    renderWithRouter(<ApprovalCard approval={GATE} onApprove={() => {}} onReject={() => {}} />);

    const shot = screen.getByRole("img", { name: "Style v0001 on hive_office" });
    expect(shot).toHaveAttribute("src", expect.stringContaining(`/api/review/captures/${TICKET_ID}/${SHOT}`));
    expect(screen.getByRole("link", { name: "Open full size: Style v0001 on hive_office" })).toBeInTheDocument();
    expect(screen.getByText(/What to judge, from the review/)).toBeInTheDocument();
  });

  it("shows no screenshot block and the stage checklist heading without a kit", () => {
    renderWithRouter(
      <ApprovalCard approval={{ ...GATE, review_kit: null }} onApprove={() => {}} onReject={() => {}} />,
    );

    expect(screen.queryByRole("region", { name: "Screenshots captured for this review" })).toBeNull();
    expect(screen.getByText(/Testing checklist/)).toBeInTheDocument();
  });
});

describe("a decision question's review kit", () => {
  // blob-sprite-studio-190: "approve canonical v0002?" named its evidence by id
  // and showed no picture of what was being approved.
  const DECISION: Approval = {
    ...GATE,
    id: "appr_2",
    title: "Decision needed — Sprite batch: Dwayne Schryke pilot",
    stage_key: "generate",
    stage_name: "Generate",
    impact: "Approve Dwayne Schryke canonical draft v0002 before any action sheets?",
    kind: "block_decision",
    tool_input_json: JSON.stringify({
      questions: [
        {
          question: "Approve canonical v0002?",
          header: "Canonical",
          options: [{ label: "Approve v0002" }, { label: "Regenerate" }],
          multiSelect: false,
        },
      ],
    }),
  };

  it("shows the screenshots beside the question", () => {
    renderWithRouter(<ApprovalCard approval={DECISION} onApprove={() => {}} onReject={() => {}} />);

    expect(screen.getByRole("region", { name: "Screenshots captured for this review" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open full size: Style v0001 on hive_office" })).toBeInTheDocument();
    expect(screen.getByText(/What to judge, from the review/)).toBeInTheDocument();
  });
});

describe("review_shots card", () => {
  it("renders stored captures for the ticket", () => {
    render(
      <ReviewShotsPrimitive
        part={{ primitive: "review_shots", ticket_id: TICKET_ID, shots: [{ capture_id: SHOT, caption: "Sheet" }] }}
      />,
    );

    expect(screen.getByRole("img", { name: "Sheet" })).toHaveAttribute(
      "src",
      expect.stringContaining(`/api/review/captures/${TICKET_ID}/${SHOT}`),
    );
  });

  it("refuses a file path and says how to get the picture shown", () => {
    render(
      <ReviewShotsPrimitive
        part={{
          primitive: "review_shots",
          ticket_id: TICKET_ID,
          shots: [{ capture_id: "asset_generation/sprite_library/drafts/style/v0001/style.png" }],
        }}
      />,
    );

    expect(screen.queryByRole("img")).toBeNull();
    expect(screen.getByText(/attach the images as evidence/)).toBeInTheDocument();
  });
});
