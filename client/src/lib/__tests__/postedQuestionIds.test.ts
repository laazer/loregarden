import { postedQuestionIds } from "../operatorQuestions";

describe("postedQuestionIds", () => {
  it("collects the approvals a thread already shows as question cards, and nothing else", () => {
    const ids = postedQuestionIds([
      { id: "m1", role: "user", content: "hi" },
      {
        id: "m2",
        role: "system",
        content: "asked",
        parts: [
          { primitive: "text", content: "`lg-x-1` asked a question." },
          { primitive: "operator_question", approval_id: "ap-1", ticket_id: "t-1" },
        ],
      },
      { id: "m3", role: "assistant", content: "", parts: [{ primitive: "gate", ticket_id: "t-1" }] },
    ]);

    expect([...ids]).toEqual(["ap-1"]);
  });
});
