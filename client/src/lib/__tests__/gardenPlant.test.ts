import { CANOPY_MAX, canopyLeaves } from "../gardenPlant";

describe("canopyLeaves", () => {
  const centre = { x: 90, y: 60 };

  it("adds a landing at the edge without moving the others, and stops when full", () => {
    expect(canopyLeaves(9, centre, 60).slice(0, 8)).toEqual(canopyLeaves(8, centre, 60));
    expect(canopyLeaves(500, centre, 60)).toHaveLength(CANOPY_MAX);
    expect(canopyLeaves(0, centre, 60)).toEqual([]);
  });
});
