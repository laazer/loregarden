// kept-for: lg-hive-office-2781 - test-design stub; implement stage mounts it behind Alt+G (design 084e6386 D7)
import type { ReactNode } from "react";

import type { SpriteBundle } from "../../../lib/hive/spriteBundle/types";

export interface HiveSpritePanelProps {
  bundle: SpriteBundle;
  legacyCount: number;
}

/** The Alt+G Sprites panel: bundle summary, load failures, substitutions. */
export function HiveSpritePanel(_props: HiveSpritePanelProps): ReactNode {
  throw new Error("HiveSpritePanel is not implemented");
}
