// kept-for: lg-hive-office-2781 - test-design stub; implement stage replaces both SpriteOrFallback copies with it (spec 0c0bf5b2 R4)
import type { ReactNode } from "react";

import type { HiveCharacterSprite } from "../../../lib/hive/spriteUrls";

export interface HiveSpriteProps {
  spriteKey: string;
  sprite: HiveCharacterSprite;
  fallbackText: string;
  isDev?: boolean;
  className?: string;
  alt?: string;
}

/** One character sprite: legacy PNG or bundle sheet crop, with the D4/D5 failure paths. */
export function HiveSprite(_props: HiveSpriteProps): ReactNode {
  throw new Error("HiveSprite is not implemented");
}
