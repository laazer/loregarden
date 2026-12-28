import type { TicketDetail } from "../../api/client";
import { criteriaDrafts, draftCriteria, draftCriterionIds, newCriterionDraft } from "../criterionDrafts";
import { ticketFieldPatch, ticketSnapshot, type TicketFieldSnapshot } from "../ticketFieldDiff";

const BASE: TicketFieldSnapshot = {
  title: "t",
  description: "",
  acceptanceCriteria: ["width is read", "errors name the arm"],
  acceptanceCriterionIds: ["a1", "b2"],
  checkedAcceptanceCriteria: [],
  tags: [],
  state: "backlog",
  priority: 2,
};

describe("criterion ids in a save", () => {
  it("reads each criterion's id off the ticket into its editor row", () => {
    const rows = criteriaDrafts(["width is read", "errors name the arm"], [], ["a1", "b2"]);

    expect(rows.map((row) => row.id)).toEqual(["a1", "b2"]);
    expect(ticketSnapshot({ acceptance_criteria: ["x"], acceptance_criterion_ids: ["a1"] } as TicketDetail).acceptanceCriterionIds).toEqual(["a1"]);
  });

  it("keeps a reworded row's id, gives an added row none, and drops a blank row's id with it", () => {
    const [first, second] = criteriaDrafts(["width is read", "errors name the arm"], [], ["a1", "b2"]);
    const rows = [{ ...first, text: "width is read twice" }, newCriterionDraft("  "), second, newCriterionDraft("retries are bounded")];

    expect(draftCriteria(rows)).toEqual(["width is read twice", "errors name the arm", "retries are bounded"]);
    expect(draftCriterionIds(rows)).toEqual(["a1", "b2", ""]);
  });

  it("sends the ids beside the criteria when the criteria change", () => {
    const next = { ...BASE, acceptanceCriteria: ["width is read twice", "errors name the arm"] };

    expect(ticketFieldPatch(BASE, next)).toEqual({
      acceptance_criteria: ["width is read twice", "errors name the arm"],
      acceptance_criterion_ids: ["a1", "b2"],
    });
  });

  it("sends no ids when the criteria did not change, when ids and criteria do not pair, or when no line has one", () => {
    expect(ticketFieldPatch(BASE, { ...BASE, title: "u" })).toEqual({ title: "u" });
    const unpaired = { ...BASE, acceptanceCriteria: ["only one"], acceptanceCriterionIds: ["a1", "b2"] };
    expect(ticketFieldPatch(BASE, unpaired)).toEqual({ acceptance_criteria: ["only one"] });
    const unread = { ...BASE, acceptanceCriteria: ["width is read twice"], acceptanceCriterionIds: [""] };
    expect(ticketFieldPatch(BASE, unread)).toEqual({ acceptance_criteria: ["width is read twice"] });
  });
});
