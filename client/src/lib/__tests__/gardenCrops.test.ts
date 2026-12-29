import { cropLeaves, plantRows, seededUnit } from "../gardenCrops";

it("grows the same plants from the same seed, and not all one kind", () => {
  expect(cropLeaves("lease-1")).toEqual(cropLeaves("lease-1"));
  expect(plantRows(4, 3, "lease-1")).toEqual(plantRows(4, 3, "lease-1"));
  const kinds = new Set(Array.from({ length: 30 }, (_, index) => cropLeaves(`lease-${index}`).length));
  expect(kinds.size).toBe(3);
});

it("keeps every plant on its ground", () => {
  for (const [perRow, rows] of [[1, 1], [6, 3], [2, 5]]) {
    const spots = plantRows(perRow, rows, "seed");
    expect(spots).toHaveLength(perRow * rows);
    for (const { x, y } of spots) {
      expect(x).toBeGreaterThan(0);
      expect(x).toBeLessThan(100);
      expect(y).toBeGreaterThan(0);
      expect(y).toBeLessThan(100);
    }
  }
});

it("spreads near-identical seeds", () => {
  const values = Array.from({ length: 200 }, (_, index) => seededUnit(`0/${index}/x`));
  expect(Math.min(...values)).toBeLessThan(0.1);
  expect(Math.max(...values)).toBeGreaterThan(0.9);
});
