import type { MergeQueueEntry } from "../../api/mergeQueueApi";
import { canopyLeaves } from "../../lib/gardenPlant";
import { STATE_LABELS, entryHeadline, entryName } from "./mergeQueueLabels";
import { Button } from "../ui/Button";
import "../garden/garden.css";
import "./LandingTree.css";

/** The crown's middle. It runs off the top and side of the frame: a big tree, seen close. */
const CROWN = { x: 128, y: 34 };

export const LEAF = "M0 0 C 2 -6, 9 -8, 17 -2 C 10 5, 3 5, 0 0 Z";

/** Enough to hide the limbs behind them. */
const FOLIAGE = 130;

/** Main, as a tree: foliage always, and a bright leaf on it for every landing today. */
function MainTree({ landed }: { landed: number }) {
  return (
    <svg className="landing-tree-main" viewBox="0 0 210 190" aria-hidden focusable="false">
      <g transform="translate(210 0) scale(-1 1)">
        <g className="landing-tree-wood">
          <path d="M96 182 C 112 172, 116 150, 116 112 C 116 84, 112 60, 104 36 L 122 30 C 126 48, 132 54, 134 40 L 148 34 C 146 72, 147 128, 149 146 C 151 166, 158 174, 174 182 C 160 180, 152 180, 146 186 C 138 180, 128 180, 120 186 C 114 181, 106 180, 96 182 Z" />
          {/* The queue's branch: its far end meets the one the line hangs from. */}
          <path d="M0 53.5 C 40 52, 84 62, 118 108 L 120 88 C 94 58, 50 44, 0 47.5 Z" />
        </g>
        <path className="landing-tree-bark" d="M124 172 C 128 150, 126 120, 123 92 M133 176 C 136 150, 135 118, 135 84 M142 166 C 141 146, 141 128, 141 108 M128 134 C 131 131, 131 126, 128 122" />
        <path className="landing-tree-shade" d="M20 44 C 6 18, 20 -12, 60 -30 L 200 -30 C 246 -6, 250 44, 226 68 C 214 92, 190 84, 176 88 C 160 100, 144 84, 126 90 C 108 100, 92 84, 78 82 C 54 86, 28 70, 20 44 Z" />
        {canopyLeaves(FOLIAGE, CROWN, 98, FOLIAGE).map((leaf, index) => (
          <path
            key={index}
            className="landing-tree-foliage"
            data-tone={index % 3}
            d={LEAF}
            transform={`translate(${leaf.x} ${leaf.y}) rotate(${index * 137.508}) scale(1.5)`}
          />
        ))}
        {canopyLeaves(landed, CROWN, 84).map((leaf, index) => (
          <path
            key={index}
            className="landing-tree-leaf"
            d={LEAF}
            transform={`translate(${leaf.x} ${leaf.y}) rotate(${leaf.turn}) scale(0.95)`}
          />
        ))}
      </g>
    </svg>
  );
}

/** A pull request as a fruit: green in line, in blossom under test, ripe as it merges. */
function Fruit({ entry }: { entry: MergeQueueEntry }) {
  const testing = entry.state === "testing" || entry.state === "staging";
  return (
    <svg className="landing-fruit" data-state={entry.state} viewBox="0 0 28 28" aria-hidden focusable="false">
      {testing ? (
        <>
          {[0, 72, 144, 216, 288].map((turn) => (
            <g key={turn} transform={`rotate(${turn} 14 14)`}>
              <path className="landing-petal" d="M14 14 C 8 10, 8 2.5, 12.6 1.4 L 14 2.6 L 15.4 1.4 C 20 2.5, 20 10, 14 14 Z" />
              <path className="landing-petal-vein" d="M14 11 V 6" />
            </g>
          ))}
          <circle className="landing-pistil" cx="14" cy="14" r="3.4" />
        </>
      ) : (
        <>
          <path className="landing-stalk" d="M14 8 C 14 5, 14 3, 14 0" />
          <path className="landing-fruit-leaf" d="M14 5 C 16 1.5, 20 0.8, 23 2.4 C 20.5 5.6, 17 6.6, 14 5 Z" />
          <path className="landing-flesh" d="M14 8 C 9 5, 4 8.5, 4 14.5 C 4 21, 9 26, 14 24.5 C 19 26, 24 21, 24 14.5 C 24 8.5, 19 5, 14 8 Z" />
          <path className="landing-shine" d="M7.4 14 C 7.4 11.4, 8.8 9.8, 10.8 9.6" />
          {entry.state === "failed" || entry.state === "timed_out" ? (
            <path className="landing-bruise" d="M8 15 L 12 13.5 L 14 17 L 18 15.5 L 20 19" />
          ) : null}
        </>
      )}
    </svg>
  );
}

/**
 * An entry on the tree, with its words: what it is while it hangs, and why it
 * fell once it has. A number alone sent the reader to every one in turn.
 */
function FruitButton({
  entry,
  fallen,
  picked,
  onPick,
}: {
  entry: MergeQueueEntry;
  fallen: boolean;
  picked: boolean;
  onPick: (entry: MergeQueueEntry) => void;
}) {
  const standing = fallen ? entryHeadline(entry) : STATE_LABELS[entry.state];
  return (
    <Button
      variant="plain"
      className="landing-fruit-button"
      aria-pressed={picked}
      aria-label={`PR #${entry.pr_number}, ${standing}: ${entryName(entry)}`}
      title={entryName(entry)}
      onClick={() => onPick(entry)}
    >
      <Fruit entry={entry} />
      <span className="landing-words">
        <span className="landing-number">#{entry.pr_number}</span>
        <span className="landing-name">{entryName(entry)}</span>
        {fallen || entry.state !== "queued" ? (
          <span className="landing-state" data-state={entry.state}>
            {standing}
          </span>
        ) : null}
      </span>
    </Button>
  );
}

/**
 * The merge queue as a tree. The line hangs from main's branch, next to land
 * nearest the trunk; what failed has dropped and lies on the ground; and the
 * bright leaves in the crown are what has already landed. Where it is narrow the
 * line hangs down the trunk instead. Picking a fruit reads it out underneath.
 */
export function LandingTree({
  line,
  fallen,
  landed,
  pickedId,
  onPick,
}: {
  line: readonly MergeQueueEntry[];
  fallen: readonly MergeQueueEntry[];
  /** Pull requests landed in the last 24 hours. */
  landed: number;
  pickedId: string | undefined;
  onPick: (entry: MergeQueueEntry) => void;
}) {
  const fruit = (fell: boolean) => (entry: MergeQueueEntry) => (
    <li key={entry.id}>
      <FruitButton entry={entry} fallen={fell} picked={entry.id === pickedId} onPick={onPick} />
    </li>
  );
  return (
    <div className="garden-scene landing-tree" data-bare={line.length === 0 || undefined}>
      <div className="landing-tree-air">
        <svg className="landing-tree-branch" viewBox="0 0 100 12" preserveAspectRatio="none" aria-hidden focusable="false">
          <path transform="translate(100 0) scale(-1 1)" d="M100 3 C 90 0.5, 80 1.5, 70 3.6 C 56 6.4, 44 1.5, 30 3.4 C 18 5, 8 7.4, 0 5.4 C 10 9, 20 7.6, 31 6.4 C 44 5.2, 56 10.4, 70 8.6 C 80 7.4, 90 7, 100 9 Z" />
        </svg>
        {/* ux-ok: with nothing in line the branch says so in words. */}
        {line.length ? (
          <ol className="landing-tree-line" aria-label="In line, next to land first">
            {line.map(fruit(false))}
          </ol>
        ) : (
          <p className="landing-tree-bare">Nothing in line</p>
        )}
      </div>
      <div className="landing-tree-ground">
        {/* ux-ok: bare ground is the good state; the panel's heading counts failures. */}
        {fallen.length ? (
          <ul className="landing-tree-fallen" aria-label="Stopped">
            {fallen.map(fruit(true))}
          </ul>
        ) : null}
      </div>
      <span className="landing-tree-landed">
        <b>{landed}</b> landed in 24h
      </span>
      <div className="landing-tree-trunkside">
        <MainTree landed={landed} />
      </div>
    </div>
  );
}
