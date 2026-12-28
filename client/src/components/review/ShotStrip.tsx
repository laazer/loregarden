import { useState } from "react";

import { isVideo, shotsTitle } from "../../lib/shotMedia";
import { Button } from "../ui/Button";
import { ShotGallery, type Shot } from "./ShotGallery";
import { ShotThumb } from "./ShotThumb";
import "./ShotStrip.css";

/** Tiles in the row, the "+N" one included. */
const TILES = 5;

/**
 * A set of captures as one short row, for a card that is there to be decided on.
 *
 * Its height is the same for one shot and for a hundred. Captions, the shots
 * past the row and a failed file's explanation are all in the gallery.
 */
export function ShotStrip({ shots }: { shots: Shot[] }) {
  const [activeSrc, setActiveSrc] = useState<string | null>(null);
  const shown = shots.length > TILES ? shots.slice(0, TILES - 1) : shots;
  const hidden = shots.length - shown.length;
  return (
    <>
      <ul className="shot-strip">
        {shown.map((shot) => (
          <li key={shot.src}>
            <Tile shot={shot} open={shot.src === activeSrc} onOpen={() => setActiveSrc(shot.src)} />
          </li>
        ))}
        {hidden > 0 ? (
          <li>
            <Button
              variant="plain"
              className="shot-strip-tile"
              aria-label={`View ${hidden} more ${shotsTitle(shots.slice(shown.length).map((shot) => shot.src)).toLowerCase()}`}
              onClick={() => setActiveSrc(shots[shown.length].src)}
            >
              +{hidden}
            </Button>
          </li>
        ) : null}
      </ul>
      <ShotGallery shots={shots} activeSrc={activeSrc} onSelect={setActiveSrc} onClose={() => setActiveSrc(null)} />
    </>
  );
}

function Tile({ shot, open, onOpen }: { shot: Shot; open: boolean; onOpen: () => void }) {
  const [missing, setMissing] = useState(false);
  const video = isVideo(shot.src);
  const name = shot.caption || (video ? "video" : "screenshot");
  return (
    <Button
      variant="plain"
      className="shot-strip-tile"
      aria-haspopup="dialog"
      aria-expanded={open}
      aria-label={missing ? `Did not load: ${name}` : `${video ? "Play" : "View larger"}: ${name}`}
      title={shot.caption || undefined}
      onClick={onOpen}
    >
      {missing ? "Did not load" : <ShotThumb src={shot.src} alt={name} onError={() => setMissing(true)} />}
    </Button>
  );
}
