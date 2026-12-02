import { fireEvent, screen } from "@testing-library/react";

import type { Approval } from "../../api/client";
import { renderWithRouter } from "../../test/renderWithRouter";
import { ApprovalCard } from "../ApprovalCard";

const QUESTION = "Approve canonical draft v0002 as the locked identity?";
const APPROVE = "Approve v0002";
const REJECT = "Reject — regenerate canonical (say what is wrong)";

function question(needsWords: string[]): Approval {
  return {
    id: "appr_v0002",
    title: "Assumed — Sprite batch: Dwayne Schryke pilot",
    level: "high",
    workspace_slug: "blobert",
    stage_key: "generate",
    stage_name: "Generate",
    impact: "Proceeding with 'Approve v0002'.",
    checklist: [],
    route_options: [],
    ticket_id: "ticket_190",
    ticket_external_id: "blob-sprite-studio-190",
    kind: "operator_question",
    status: "pending",
    run_id: "",
    tool_name: "",
    tool_input_json: JSON.stringify({
      questions: [
        {
          question: QUESTION,
          header: "Assumption",
          multiSelect: false,
          options: [{ label: APPROVE }, { label: REJECT }],
        },
      ],
      operator_question: {
        default: APPROVE,
        confidence: "medium",
        reversibility: "costly",
        affects: "generate",
        asked_at_stage: "generate",
        context: "",
        needs_words: needsWords,
      },
    }),
    cli_adapter: "",
  };
}

function renderCard(needsWords: string[] = [REJECT]) {
  const onApprove = jest.fn();
  renderWithRouter(
    <ApprovalCard approval={question(needsWords)} onApprove={onApprove} onReject={jest.fn()} onIgnore={jest.fn()} />,
  );
  return { onApprove };
}

describe("an option that needs the operator's words", () => {
  it("cannot be sent bare, and sends the words with the pick", () => {
    const { onApprove } = renderCard();

    fireEvent.click(screen.getByRole("radio", { name: REJECT }));
    const send = screen.getByRole("button", { name: "Override & send back" });
    const words = screen.getByRole("textbox", { name: /needs your words/ });
    expect(send).toBeDisabled();
    expect(words).toBeRequired();

    fireEvent.change(words, { target: { value: "the sleeves should be short" } });
    fireEvent.click(send);

    expect(onApprove).toHaveBeenCalledWith(
      expect.objectContaining({ answers: { [QUESTION]: REJECT }, response: "the sleeves should be short" }),
    );
  });

  it("asks nothing extra of an option that needs no words", () => {
    const { onApprove } = renderCard([]);

    fireEvent.click(screen.getByRole("radio", { name: REJECT }));
    fireEvent.click(screen.getByRole("button", { name: "Override & send back" }));

    expect(onApprove).toHaveBeenCalledWith(expect.objectContaining({ answers: { [QUESTION]: REJECT } }));
  });

  it("calls words typed beside the default an override, because they send the stage back", () => {
    renderCard();

    expect(screen.getByRole("button", { name: "Confirm" })).toBeEnabled();
    fireEvent.change(screen.getByRole("textbox", { name: /sent with your choice/ }), {
      target: { value: "and make the buckle silver" },
    });

    expect(screen.getByRole("button", { name: "Override & send back" })).toBeEnabled();
  });
});
