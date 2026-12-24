// used-by: client/src/dev/hiveGallery/__tests__/HiveGallery.test.tsx - dev-only entry hive-gallery.html
import type { ReactElement } from "react";

import type { Clock } from "../../lib/wallClock";
import type { GalleryCase } from "./cases";

export interface HiveGalleryProps {
  clock: Clock;
  /** Defaults to `GALLERY_CASES`. */
  cases?: readonly GalleryCase[];
}

export function HiveGallery(_props: HiveGalleryProps): ReactElement {
  throw new Error("HiveGallery is a contract stub; the implement stage of lg-hive-office-2870 builds it");
}
