/**
 * A garden seen from above, laid out in squares of cpu. It is always
 * two squares deep and fills two at a time, so anything taking an even number
 * is a plain rectangle, and what is left open is together at the end.
 */

/** Half a cpu: what a run reserves, so it is one square on a machine this size. */
export const CPUS_PER_SQUARE = 0.5;
/** More squares than this are too small to write on, or a panel too tall to read. */
const MAX_SQUARES = 16;

/** The cpu one square stands for: half, doubled until the machine fits. */
export function squareCpus(totalCpus: number): number {
  let size = CPUS_PER_SQUARE;
  while (totalCpus / size > MAX_SQUARES) size *= 2;
  return size;
}

/** How deep the garden is. */
const DEPTH = 2;

/** A block of squares, in 1-based CSS grid lines. */
export interface PlotRect {
  column: number;
  row: number;
  columns: number;
  rows: number;
}

export interface GardenPlots<T> {
  columns: number;
  /** Whether it runs down the page rather than across it. */
  down: boolean;
  /** Each bed's blocks, largest first: one unless it starts or ends part-way down a column. */
  beds: { item: T; squares: number; rects: PlotRect[] }[];
  /** Squares other programs are using. */
  paved: PlotRect[];
  open: PlotRect[];
}

/** The blocks covering squares `start` up to `end`, in a garden that runs across. */
function blocks(start: number, end: number, rows: number): PlotRect[] {
  const rects: PlotRect[] = [];
  let at = start;
  while (at < end) {
    const row = at % rows;
    const whole = row === 0 ? Math.floor((end - at) / rows) : 0;
    const size = whole > 0 ? { columns: whole, rows } : { columns: 1, rows: Math.min(rows - row, end - at) };
    rects.push({ column: Math.floor(at / rows) + 1, row: row + 1, ...size });
    at += size.columns * size.rows;
  }
  return rects.sort((a, b) => b.columns * b.rows - a.columns * a.rows);
}

function onItsSide({ column, row, columns, rows }: PlotRect): PlotRect {
  return { column: row, row: column, columns: rows, rows: columns };
}

/**
 * Lay out what is held. A claim is never drawn smaller than one square, so a
 * machine full of quarter-cpu claims can need more squares than it has cpus;
 * the garden grows rather than leave a job off it. Where that is too long to run
 * across `maxColumns`, it runs down instead. Open ground is only drawn
 * where cpu is really free: `freeCpus` is the ledger's own answer, and the
 * squares that rounding leaves over count as paved.
 */
export function layOutGarden<T>(
  items: readonly T[],
  cpusOf: (item: T) => number,
  { totalCpus, freeCpus, maxColumns }: { totalCpus: number; freeCpus: number; maxColumns: number },
): GardenPlots<T> {
  const size = squareCpus(totalCpus);
  const sized = items
    .map((item) => ({ item, squares: Math.max(1, Math.round(cpusOf(item) / size)) }))
    .sort((a, b) => b.squares - a.squares);
  const planted = sized.reduce((sum, bed) => sum + bed.squares, 0);
  const total = Math.max(planted, Math.round(totalCpus / size), 1);
  const length = Math.ceil(total / DEPTH);
  const down = length > maxColumns;
  const cover = (start: number, end: number) => {
    const rects = blocks(start, end, DEPTH);
    return down ? rects.map(onItsSide) : rects;
  };
  const openSquares = Math.min(total - planted, Math.floor(Math.max(0, freeCpus) / size + 1e-6));

  let at = 0;
  const beds = sized.map(({ item, squares }) => {
    const start = at;
    at += squares;
    return { item, squares, rects: cover(start, at) };
  });
  return {
    columns: down ? DEPTH : length,
    down,
    beds,
    paved: cover(planted, total - openSquares),
    open: cover(total - openSquares, total),
  };
}
