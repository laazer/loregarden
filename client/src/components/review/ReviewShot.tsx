import { useState } from "react";

import { sceneName } from "../../lib/reviewScene";
import { isVideo } from "../../lib/shotMedia";
import { Button } from "../ui/Button";
import type { Shot } from "./ShotGallery";
import { ShotThumb } from "./ShotThumb";
import "./ReviewShot.css";

/**
 * One screenshot an agent captured. Its file lives beside the database rather
 * than in it, so it can be gone while the record remains; that is said in the
 * image's place, since a broken image reads as a page that did not load.
 */
export function ReviewShot({ shot, open, onOpen }: { shot: Shot; open: boolean; onOpen: () => void }) {
  const { src, caption, scene } = shot;
  const [missing, setMissing] = useState(false);
  const video = isVideo(src);
  const noun = video ? "video" : "screenshot";
  return (
    <li>
      {missing ? (
        <div className="review-shot-missing" role="status">
          <p>The {noun}&rsquo;s file did not load. If it stays missing, ask the agent to capture it again.</p>
          <Button variant="plain" className="tab-btn" onClick={() => setMissing(false)}>
            Try again
          </Button>
        </div>
      ) : (
        <Button
          variant="plain"
          className="review-shot-open"
          aria-haspopup="dialog"
          aria-expanded={open}
          aria-label={`${video ? "Play" : "View larger"}: ${caption || noun}`}
          onClick={onOpen}
        >
          <ShotThumb
            src={src}
            alt={caption || `The ${noun} the agent captured`}
            onError={() => setMissing(true)}
          />
        </Button>
      )}
      {scene ? (
        <span className="review-muted" title={scene}>
          Scene: <code className="review-mono">{sceneName(scene)}</code>
        </span>
      ) : null}
      {caption ? <span className="review-muted">{caption}</span> : null}
    </li>
  );
}
