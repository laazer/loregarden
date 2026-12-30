/**
 * The four plants an empty or failed surface is drawn as. The drawing carries
 * the state, so each one means a single thing: `bare` nothing made yet,
 * `hidden` something is there but a filter is over it, `grown` all clear,
 * `wilted` the read failed.
 */

import "./GardenState.css";

export type GardenPlant = "bare" | "hidden" | "grown" | "wilted";

/** index.css's `--leaf-mask`, as a path: stem on the left at y 7, tip at x 28. */
const LEAF_OUTLINE =
  "M4 7 C 4 2.8, 7.6 1.1, 11.6 1.3 C 17.6 1.6, 23 4.4, 28 5.9 C 23 8.6, 17.6 12.2, 11.6 12.6 C 7.6 12.9, 4 11.2, 4 7 Z";
const LEAF = `M0 6.55 H4.6 V7.45 H0 Z ${LEAF_OUTLINE} M5.2 7.35 Q 15 6.75, 25.2 5.95 Q 15 6.1, 5.2 6.75 Z`;
const SEED = "M0 -8 C 5 -4, 6 3, 0 7 C -6 3, -5 -4, 0 -8 Z";
const BUD = "M0 -9 C 6 -4, 7 3, 0 8 C -7 3, -6 -4, 0 -9 Z";

interface LeafSpot {
  x: number;
  y: number;
  /** Degrees down from level. */
  droop: number;
  size: number;
  tone?: "old" | "new";
  left?: boolean;
}

function Leaf({ x, y, droop, size, tone, left = false, outline = false }: LeafSpot & { outline?: boolean }) {
  return (
    <path
      className="garden-leaf"
      data-tone={tone}
      fillRule="evenodd"
      d={outline ? LEAF_OUTLINE : LEAF}
      transform={`translate(${x} ${y}) scale(${left ? -1 : 1} 1) rotate(${droop}) scale(${size}) translate(0 -7)`}
    />
  );
}

function Leaves({ spots, outline }: { spots: readonly LeafSpot[]; outline?: boolean }) {
  return spots.map((spot, index) => <Leaf key={index} {...spot} outline={outline} />);
}

const GROWN: readonly LeafSpot[] = [
  { x: 100, y: 80, droop: -14, size: 1.35, tone: "old" },
  { x: 99, y: 76, droop: -16, size: 1.35, tone: "old", left: true },
  { x: 101.5, y: 60, droop: -26, size: 1.2 },
  { x: 101, y: 56, droop: -28, size: 1.2, left: true },
  { x: 101, y: 41, droop: -42, size: 0.9, tone: "new" },
  { x: 100.5, y: 39, droop: -44, size: 0.9, tone: "new", left: true },
];

const WILTED: readonly LeafSpot[] = [
  { x: 94, y: 76, droop: 38, size: 1.2, tone: "old" },
  { x: 93, y: 70, droop: 46, size: 1.2, tone: "old", left: true },
  { x: 100, y: 43, droop: 72, size: 1.1, left: true },
  { x: 122, y: 37, droop: 78, size: 1.15 },
  { x: 137, y: 57, droop: 96, size: 1.05 },
  // One that has dropped.
  { x: 144, y: 92, droop: 8, size: 0.95, tone: "old" },
];

const SPROUT: readonly LeafSpot[] = [
  { x: 0, y: -14, droop: -18, size: 1 },
  { x: 0, y: -18, droop: -18, size: 1, left: true },
  { x: 1, y: -36, droop: -34, size: 0.85 },
  { x: 0, y: -38, droop: -34, size: 0.85, left: true },
];

const SPROUTS = [
  { x: 58, y: 96, size: 0.72 },
  { x: 100, y: 92, size: 0.95 },
  { x: 142, y: 95, size: 0.72 },
];

const CRUMBS = [
  { x: 66, y: 103, r: 1.6 },
  { x: 129, y: 102, r: 2 },
  { x: 146, y: 106, r: 1.3 },
  { x: 84, y: 106, r: 1.2 },
];

/** A mound of soil, with a hole dug in it for the seed when `dug`. */
function Ground({ dug = false }: { dug?: boolean }) {
  return (
    <>
      <path
        className="garden-soil"
        d={`M22 112 C 40 ${dug ? 98 : 94}, 70 91, ${dug ? "88 92 C 94 99, 106 99, 112 92" : "100 91"} C 134 91, 160 97, 178 112 Z`}
      />
      <path
        className="garden-soil-edge"
        d={
          dug
            ? "M52 97 C 64 93, 76 91.5, 88 92 C 94 99, 106 99, 112 92 C 126 91.5, 138 93, 150 97"
            : "M52 96 C 76 90, 124 90, 150 96"
        }
      />
      {CRUMBS.map((crumb) => (
        <circle key={crumb.x} className="garden-crumb" cx={crumb.x} cy={crumb.y} r={crumb.r} />
      ))}
    </>
  );
}

function PlantScene({ plant }: { plant: GardenPlant }) {
  switch (plant) {
    case "bare":
      return (
        <>
          <Ground dug />
          <path className="garden-seed" transform="translate(100 88) rotate(18)" d={SEED} />
        </>
      );
    case "hidden":
      return (
        <>
          <Ground />
          {SPROUTS.map(({ x, y, size }) => (
            <g key={x} transform={`translate(${x} ${y}) scale(${size})`}>
              <path className="garden-stem" d="M0 0 C -2 -16, 2 -32, 0 -50" />
              <Leaves spots={SPROUT} outline />
            </g>
          ))}
        </>
      );
    case "grown":
      return (
        <>
          <Ground />
          <path className="garden-stem" d="M100 93 C 97 74, 104 56, 100 30" />
          <Leaves spots={GROWN} />
          <path className="garden-seed" transform="translate(100 24)" d={BUD} />
        </>
      );
    case "wilted":
      return (
        <>
          <Ground />
          <path className="garden-stem" d="M96 93 C 92 70, 90 44, 108 37 C 124 31, 136 42, 137 58" />
          <Leaves spots={WILTED} />
        </>
      );
  }
}

/** The full drawing. Decoration: the sentence beside it says the same thing. */
export function GardenScene({ plant }: { plant: GardenPlant }) {
  // A seed stands 58 units tall where a plant needs the whole 120.
  const top = plant === "bare" ? 62 : 0;
  return (
    <svg
      className="garden-plant"
      data-plant={plant}
      viewBox={`0 ${top} 200 ${120 - top}`}
      width={200}
      height={120 - top}
      aria-hidden
      focusable="false"
    >
      <PlantScene plant={plant} />
    </svg>
  );
}

const TILTED = "rotate(-24 14 14) translate(0 7)";

function MarkShape({ plant }: { plant: GardenPlant }) {
  switch (plant) {
    case "bare":
      return (
        <>
          <path className="garden-soil" d="M1 26 C 6 19, 22 19, 27 26 Z" />
          <path className="garden-soil-edge" d="M6 21.6 C 11 19.6, 17 19.6, 22 21.6" />
          <path className="garden-seed" transform="translate(14 12) rotate(18) scale(0.8)" d={SEED} />
        </>
      );
    case "hidden":
      return <path className="garden-leaf" transform={TILTED} d={LEAF_OUTLINE} />;
    case "grown":
      return <path className="garden-leaf" fillRule="evenodd" transform={TILTED} d={LEAF} />;
    case "wilted":
      return (
        <>
          <path className="garden-stem" d="M7 27 C 6 15, 8 6, 17 7" />
          <Leaf x={16} y={7} droop={68} size={0.85} />
        </>
      );
  }
}

/** The same four, at the size of a line of text. */
export function GardenMark({ plant }: { plant: GardenPlant }) {
  return (
    <svg className="garden-plant" data-plant={plant} viewBox="0 0 28 28" width={22} height={22} aria-hidden focusable="false">
      <MarkShape plant={plant} />
    </svg>
  );
}
