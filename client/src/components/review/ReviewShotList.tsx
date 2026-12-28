import { useState } from "react";

import { ReviewShot } from "./ReviewShot";
import { ShotGallery, type Shot } from "./ShotGallery";

/** A set of captures with their captions, each opening the gallery on itself. */
export function ReviewShotList({ shots }: { shots: Shot[] }) {
  const [activeSrc, setActiveSrc] = useState<string | null>(null);
  return (
    <>
      <ul className="review-shots">
        {shots.map((shot) => (
          <ReviewShot
            key={shot.src}
            shot={shot}
            open={shot.src === activeSrc}
            onOpen={() => setActiveSrc(shot.src)}
          />
        ))}
      </ul>
      <ShotGallery shots={shots} activeSrc={activeSrc} onSelect={setActiveSrc} onClose={() => setActiveSrc(null)} />
    </>
  );
}
