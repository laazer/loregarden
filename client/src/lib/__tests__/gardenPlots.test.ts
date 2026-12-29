import { layOutGarden, squareCpus, type GardenPlots, type PlotRect } from "../gardenPlots";

const area = (rects: readonly PlotRect[]) => rects.reduce((sum, rect) => sum + rect.columns * rect.rows, 0);
const lay = (claims: number[], totalCpus: number, freeCpus: number, maxColumns = 7) =>
  layOutGarden(claims, (cpus) => cpus, { totalCpus, freeCpus, maxColumns });

/** Every square drawn, as "column:row"; a repeat is two things on one square. */
function squares(garden: GardenPlots<number>): string[] {
  return [...garden.beds.flatMap((bed) => bed.rects), ...garden.paved, ...garden.open].flatMap((rect) =>
    Array.from({ length: rect.columns * rect.rows }, (_, n) => `${rect.column + (n % rect.columns)}:${rect.row + Math.floor(n / rect.columns)}`),
  );
}

it("draws a full machine with no open plot", () => {
  const garden = lay([0.5, 0.5, 3, 3], 7, 0);
  expect(garden).toMatchObject({ columns: 7, down: false, open: [], paved: [] });
  expect(garden.beds.map((bed) => bed.item)).toEqual([3, 3, 0.5, 0.5]);
  expect(garden.beds[1].rects).toEqual([{ column: 4, row: 1, columns: 3, rows: 2 }]);
});

it("splits what no job holds into paved and open", () => {
  const garden = lay([1], 7, 3);
  expect(area(garden.paved)).toBe(6);
  expect(area(garden.open)).toBe(6);
});

it("never draws open ground the ledger does not call free", () => {
  expect(lay([], 7, 0.4).open).toEqual([]);
  expect(area(lay([], 7, 6.9).open)).toBe(13);
});

it("grows rather than leave a small claim off", () => {
  const garden = lay([0.25, 0.25, 0.25, 0.25, 0.25], 2, 0.75);
  expect(garden.beds).toHaveLength(5);
  expect(garden.open).toEqual([]);
});

it("runs down the page when it cannot run across, each bed still one block", () => {
  const garden = lay([0.5, 0.5, 3, 3], 7, 0, 3);
  expect(garden).toMatchObject({ columns: 2, down: true });
  expect(garden.beds.map((bed) => bed.rects)).toEqual([
    [{ column: 1, row: 1, columns: 2, rows: 3 }],
    [{ column: 1, row: 4, columns: 2, rows: 3 }],
    [{ column: 1, row: 7, columns: 1, rows: 1 }],
    [{ column: 2, row: 7, columns: 1, rows: 1 }],
  ]);
});

it("covers each square once, whatever is held", () => {
  for (const [total, maxColumns] of [[1, 7], [2, 7], [7, 7], [7, 3], [12, 5], [32, 7]]) {
    for (const claims of [[], [0.5], [1.5, 1], [2.5, 0.5, 0.25], [3, 1.5, 0.5]]) {
      const held = claims.reduce((sum, cpus) => sum + cpus, 0);
      const garden = lay(claims, total, Math.max(0, total - held - 0.7), maxColumns);
      const drawn = squares(garden);
      expect(new Set(drawn).size).toBe(drawn.length);
      expect(drawn.length).toBeGreaterThanOrEqual(total / squareCpus(total));
      expect(garden.columns).toBeLessThanOrEqual(Math.max(2, maxColumns));
    }
  }
});
