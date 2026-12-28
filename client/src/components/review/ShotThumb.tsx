import { isVideo, posterSrc } from "../../lib/shotMedia";
import "./ShotThumb.css";

/** One capture drawn small: a picture, or a video's opening picture marked as one that plays. */
export function ShotThumb({ src, alt, onError }: { src: string; alt: string; onError?: () => void }) {
  if (!isVideo(src)) return <img src={src} alt={alt} loading="lazy" onError={onError} />;
  return (
    <span className="shot-thumb-video">
      <video src={posterSrc(src)} aria-label={alt || undefined} preload="metadata" muted playsInline onError={onError} />
      <svg className="shot-thumb-play" viewBox="0 0 24 24" aria-hidden>
        <circle cx="12" cy="12" r="11" />
        <path d="M10 8l6 4-6 4z" />
      </svg>
    </span>
  );
}
