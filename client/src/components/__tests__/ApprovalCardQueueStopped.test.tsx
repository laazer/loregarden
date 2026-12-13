import { fireEvent, render, screen } from "@testing-library/react";

import type { Approval } from "../../api/chatTypes";
import { ApprovalCard } from "../ApprovalCard";
import { PendingApprovalsSection } from "../PendingApprovalsSection";

const RETRY = "./scripts/loregarden-cli.sh mcp call loregarden_dequeue_merge entry_id=mq_1 action=retry";

/** The card `merge_queue_reports.report_stopped` files, as `approval_views` sends it. */
const STOPPED: Approval = {
  id: "appr_queue",
  title: "Merge queue stopped: PR #1326",
  level: "high",
  workspace_slug: "loregarden",
  stage_key: "",
  stage_name: "",
  impact: "**Why:** `checks_failed`. PR #1326 left the merge queue failed: check(s) failed on abc123",
  ticket_id: "tkt_1",
  ticket_external_id: "lg-merge-1",
  kind: "human_action",
  prepared_action: {
    tier: "manual",
    attempted: "Landed PR #1326 through the merge queue.",
    prepared: "",
    command: RETRY,
    script_path: "",
    captures: [],
  },
  close_only: false,
  ignore_only: true,
  status: "pending",
  run_id: "",
  tool_name: RETRY,
  tool_input_json: "{}",
  cli_adapter: "",
};

const buttonNames = () => screen.getAllByRole("button").map((b) => b.textContent);

describe("a merge-queue stopped card", () => {
  it("offers Ignore, and Inspect where the surface has it, and no Approve or Reject", () => {
    const onIgnore = jest.fn();
    const onApprove = jest.fn();
    const onReject = jest.fn();
    const onInspect = jest.fn();
    render(
      <ApprovalCard
        approval={STOPPED}
        onApprove={onApprove}
        onReject={onReject}
        onIgnore={onIgnore}
        onInspect={onInspect}
      />,
    );
    expect(buttonNames()).toEqual(["Ignore", "Inspect"]);
    fireEvent.click(screen.getByRole("button", { name: "Inspect" }));
    expect(onInspect).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Ignore" }));
    expect(onIgnore).toHaveBeenCalledTimes(1);
    expect(onIgnore.mock.calls[0][0]).toEqual(expect.any(String));
    expect(onApprove).not.toHaveBeenCalled();
    expect(onReject).not.toHaveBeenCalled();
  });

  it("still shows the retry command, as text rather than a button", () => {
    render(<ApprovalCard approval={STOPPED} onApprove={jest.fn()} onReject={jest.fn()} onIgnore={jest.fn()} />);
    expect(screen.getByText(RETRY, { selector: "pre" })).toBeInTheDocument();
  });

  it("Ignore closes the card through Reject where the surface has no Ignore flow", () => {
    const onReject = jest.fn();
    render(<ApprovalCard approval={STOPPED} onApprove={jest.fn()} onReject={onReject} />);
    expect(buttonNames()).toEqual(["Ignore"]);
    fireEvent.click(screen.getByRole("button", { name: "Ignore" }));
    expect(onReject).toHaveBeenCalledTimes(1);
  });

  it("Ignore is disabled while the card is being resolved", () => {
    render(
      <ApprovalCard approval={STOPPED} onApprove={jest.fn()} onReject={jest.fn()} onIgnore={jest.fn()} isSubmitting />,
    );
    expect(screen.getByRole("button", { name: "Ignore" })).toBeDisabled();
  });

  it("says Merged later when its PR merged after it stopped, and nothing when it has not", () => {
    const { rerender } = render(
      <ApprovalCard approval={STOPPED} onApprove={jest.fn()} onReject={jest.fn()} onIgnore={jest.fn()} />,
    );
    expect(screen.queryByText("Merged later")).not.toBeInTheDocument();
    rerender(
      <ApprovalCard
        approval={{ ...STOPPED, merged_later: true }}
        onApprove={jest.fn()}
        onReject={jest.fn()}
        onIgnore={jest.fn()}
      />,
    );
    expect(screen.getByText("Merged later")).toBeInTheDocument();
  });

  it("a ticket's pending section ignores it, and leaves other cards their own buttons", () => {
    const onIgnore = jest.fn();
    const other: Approval = { ...STOPPED, id: "appr_other", title: "Human action — publish", ignore_only: false };
    render(
      <PendingApprovalsSection
        approvals={[STOPPED, other]}
        onApprove={jest.fn()}
        onReject={jest.fn()}
        onIgnore={onIgnore}
      />,
    );
    expect(buttonNames()).toEqual(["Ignore", "Approve", "Reject"]);
    fireEvent.click(screen.getByRole("button", { name: "Ignore" }));
    expect(onIgnore).toHaveBeenCalledWith(STOPPED, expect.any(String));
  });
});
