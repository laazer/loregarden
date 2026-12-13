import { fireEvent, render, screen } from "@testing-library/react";

import type { Approval } from "../../api/chatTypes";
import { ApprovalCard } from "../ApprovalCard";

const REPUBLISH = "./scripts/loregarden-cli.sh mcp call loregarden_land_ticket ticket_id=lg-carry-product-817";

/** The card `tree_publish_scheduler` files when a tree's publish fails, as `approval_views` sends it. */
const PUBLISH_FAILED: Approval = {
  id: "appr_publish",
  title: "Publish failed: lg-carry-product-817",
  level: "high",
  workspace_slug: "loregarden",
  stage_key: "",
  stage_name: "",
  impact: "`integration/lg-carry-product-817` was not published: its cut 34371339bd35 fails verification.",
  ticket_id: "tkt_817",
  ticket_external_id: "lg-carry-product-817",
  kind: "human_action",
  prepared_action: {
    tier: "manual",
    attempted: "Published integration/lg-carry-product-817 after a landing.",
    prepared: "",
    command: REPUBLISH,
    script_path: "",
    captures: [],
  },
  close_only: false,
  ignore_only: false,
  self_closing: true,
  status: "pending",
  run_id: "",
  tool_name: "",
  tool_input_json: "{}",
  cli_adapter: "",
};

const buttonNames = () => screen.getAllByRole("button").map((b) => b.textContent);

describe("a publish-failed card", () => {
  it("offers no Approve or Reject, says it closes by itself, and can be dismissed", () => {
    const onApprove = jest.fn();
    const onReject = jest.fn();
    const onIgnore = jest.fn();
    render(<ApprovalCard approval={PUBLISH_FAILED} onApprove={onApprove} onReject={onReject} onIgnore={onIgnore} />);

    expect(buttonNames()).not.toContain("Approve");
    expect(buttonNames()).not.toContain("Reject");
    expect(screen.getByRole("note")).toHaveTextContent("closes by itself once the base holds the work");
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(onIgnore).toHaveBeenCalledTimes(1);
    expect(onApprove).not.toHaveBeenCalled();
    expect(onReject).not.toHaveBeenCalled();
  });

  it("still shows the command that publishes again", () => {
    render(<ApprovalCard approval={PUBLISH_FAILED} onApprove={jest.fn()} onReject={jest.fn()} onIgnore={jest.fn()} />);
    expect(screen.getByText(REPUBLISH, { selector: "pre" })).toBeInTheDocument();
  });

  it("keeps Approve on any other hand-over", () => {
    render(
      <ApprovalCard
        approval={{ ...PUBLISH_FAILED, title: "Something else", self_closing: false }}
        onApprove={jest.fn()}
        onReject={jest.fn()}
      />,
    );
    expect(buttonNames()).toContain("Approve");
  });
});
