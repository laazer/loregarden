import type { WorkflowStageView } from "../../api/types";
import { rowStemPath, vineMark } from "../../lib/vine";
import { MarkShape } from "./VineNode";

import "./VineRow.css";

/**
 * A run's stages as a vine growing across its card: a leaf for each one done, a
 * glowing bud on the one running, and bare cane for what is left. As wide as
 * its card whatever the count, so how far the green reaches is how far along it is.
 *
 * Decoration: the card says the same in words.
 */
export function VineRow({
  stages,
  rerun,
  quiet,
}: {
  stages: readonly WorkflowStageView[];
  /** Done stages the run will visit again. */
  rerun: ReadonlySet<string>;
  /** Gone too long without writing: the vine loses its colour. */
  quiet: boolean;
}) {
  return (
    <span className="vine-row" data-quiet={quiet || undefined} aria-hidden>
      {stages.map((stage, index) => {
        const mark = vineMark(stage.status, false);
        return (
          <span
            key={stage.key}
            className="vine-row-node"
            data-mark={mark}
            data-side={index % 2 === 0 ? "up" : "down"}
            data-rerun={rerun.has(stage.key) || undefined}
            title={stage.name}
          >
            <svg className="vine-row-stem" viewBox="0 0 100 34" preserveAspectRatio="none">
              <path d={rowStemPath(index)} vectorEffect="non-scaling-stroke" />
            </svg>
            <svg className="vine-row-mark" viewBox="0 0 14 14">
              <MarkShape mark={mark} />
            </svg>
          </span>
        );
      })}
    </span>
  );
}
