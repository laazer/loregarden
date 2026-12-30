import { VISUAL_QA_ROUTES } from "../visualQa";

describe("visual QA opens one agent's Rules tab", () => {
  it("includes /studio/agents/planner?tab=rules", () => {
    expect(VISUAL_QA_ROUTES.some((route) => route.path === "/studio/agents/planner?tab=rules")).toBe(true);
  });
});
