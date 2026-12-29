/** Plants seen from above: what grows in a bed, and where in it each one stands. */

/** Leaves laid in a ring, `length` and `width` in a crop's own 20-unit radius. */
interface LeafRing {
  tone: "outer" | "mid" | "heart";
  leaves: number;
  length: number;
  width: number;
}

const CROPS: readonly (readonly LeafRing[])[] = [
  // Lettuce: broad and full.
  [
    { tone: "outer", leaves: 7, length: 19, width: 10 },
    { tone: "mid", leaves: 6, length: 13, width: 8 },
    { tone: "heart", leaves: 5, length: 7, width: 5 },
  ],
  // Fern: narrow, open to the ground between.
  [
    { tone: "outer", leaves: 9, length: 20, width: 4.5 },
    { tone: "mid", leaves: 7, length: 13, width: 3.6 },
    { tone: "heart", leaves: 4, length: 6, width: 3 },
  ],
  // Basil: leaves in crossed pairs.
  [
    { tone: "outer", leaves: 4, length: 19, width: 10.5 },
    { tone: "mid", leaves: 4, length: 12.5, width: 8 },
    { tone: "heart", leaves: 4, length: 6.5, width: 4.6 },
  ],
];

/** A stable number in [0, 1) for a string, so a job's bed is the same on every render. */
export function seededUnit(seed: string): number {
  let hash = 2166136261;
  for (let index = 0; index < seed.length; index += 1) {
    hash = Math.imul(hash ^ seed.charCodeAt(index), 16777619);
  }
  // FNV's low bits barely move between near-identical seeds; fold the high ones in.
  hash = Math.imul(hash ^ (hash >>> 15), 2246822519);
  return ((hash ^ (hash >>> 13)) >>> 0) / 2 ** 32;
}

/** One leaf pointing up from the middle of the plant. */
function leafPath(length: number, width: number): string {
  const side = (sign: number) => `${sign * width * 0.75} ${-length * 0.3}, ${sign * width * 0.6} ${-length * 0.82}`;
  return `M0 0 C ${side(1)}, 0 ${-length} C ${-width * 0.6} ${-length * 0.82}, ${-width * 0.75} ${-length * 0.3}, 0 0 Z`;
}

export interface CropLeaf {
  tone: LeafRing["tone"];
  path: string;
  turn: number;
}

/** A crop's leaves, outermost first. Which crop it is follows from the seed. */
export function cropLeaves(seed: string): CropLeaf[] {
  const crop = CROPS[Math.floor(seededUnit(seed) * CROPS.length)];
  return crop.flatMap(({ tone, leaves, length, width }, ring) =>
    Array.from({ length: leaves }, (_, index) => ({
      tone,
      path: leafPath(length, width),
      turn: Math.round(((index + ring * 0.5) * 360) / leaves),
    })),
  );
}

export interface CropSpot {
  /** Percent across and down the ground. */
  x: number;
  y: number;
  /** Around 1. */
  scale: number;
  turn: number;
}

/** Plants in staggered rows across a bed, none quite in line or alike. */
export function plantRows(perRow: number, rows: number, seed: string): CropSpot[] {
  return Array.from({ length: rows }, (_, row) =>
    Array.from({ length: perRow }, (__, index) => {
      const jitter = (what: string) => seededUnit(`${seed}/${row}/${index}/${what}`) - 0.5;
      const stagger = row % 2 === 0 ? 0.42 : 0.58;
      return {
        x: ((index + stagger + jitter("x") * 0.16) / perRow) * 100,
        y: ((row + 0.5 + jitter("y") * 0.16) / rows) * 100,
        scale: 1 + jitter("scale") * 0.36,
        turn: Math.round(jitter("turn") * 360),
      };
    }),
  ).flat();
}
