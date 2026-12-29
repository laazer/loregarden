import type { CSSProperties } from "react";

import { cropLeaves } from "../../lib/gardenCrops";
import "./garden.css";

/** A plant seen from above. The same seed grows the same crop. */
export function GardenCrop({ seed, wilted, style }: { seed: string; wilted: boolean; style?: CSSProperties }) {
  return (
    <svg className={`garden-crop${wilted ? " is-wilted" : ""}`} viewBox="-20 -20 40 40" style={style} aria-hidden focusable="false">
      {cropLeaves(seed).map((leaf, index) => (
        <path key={index} data-tone={leaf.tone} d={leaf.path} transform={`rotate(${leaf.turn})`} />
      ))}
    </svg>
  );
}
