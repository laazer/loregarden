import { useEffect, useId, useRef, useState } from "react";

import { scrollIntoRow } from "../../lib/scrollWithin";
import { sceneName } from "../../lib/reviewScene";
import { isVideo } from "../../lib/shotMedia";
import { IconCloseButton } from "../IconCloseButton";
import { Button } from "../ui/Button";
import { ModalShell } from "../ui/ModalShell";
import { ShotThumb } from "./ShotThumb";
import "./ShotGallery.css";

/** One captured picture or video, addressed by the URL it loads from. */
export interface Shot {
  src: string;
  caption: string;
  scene: string;
}

/**
 * Every shot in one set, one at a time and as large as the window allows.
 *
 * `activeSrc` rather than an index: the set is re-read while the gallery is up,
 * and a new capture arriving first must not swap the picture being looked at.
 */
export function ShotGallery({
  shots,
  activeSrc,
  onSelect,
  onClose,
}: {
  shots: Shot[];
  /** Null while the gallery is closed. */
  activeSrc: string | null;
  onSelect: (src: string) => void;
  onClose: () => void;
}) {
  const titleId = useId();
  const index = shots.findIndex((shot) => shot.src === activeSrc);
  return (
    <ModalShell
      open={index !== -1}
      onDismiss={onClose}
      labelledBy={titleId}
      panelClassName="shot-gallery"
    >
      {index === -1 ? null : (
        <GalleryBody titleId={titleId} shots={shots} index={index} onSelect={onSelect} onClose={onClose} />
      )}
    </ModalShell>
  );
}

function GalleryBody({
  titleId,
  shots,
  index,
  onSelect,
  onClose,
}: {
  titleId: string;
  shots: Shot[];
  index: number;
  onSelect: (src: string) => void;
  onClose: () => void;
}) {
  const [actualSize, setActualSize] = useState(false);
  const stageRef = useRef<HTMLDivElement>(null);
  const shot = shots[index];
  const several = shots.length > 1;
  const video = isVideo(shot.src);
  const scrolls = actualSize && !video;

  // Wraps, so neither arrow is ever disabled under the focus that pressed it.
  const step = (by: number) => onSelect(shots[(index + by + shots.length) % shots.length].src);

  useEffect(() => {
    if (!several) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      // Focus in a stage that scrolls means the arrows pan; in a video, that they seek.
      if ((scrolls || video) && event.target instanceof Node && stageRef.current?.contains(event.target)) return;
      event.preventDefault();
      step(event.key === "ArrowLeft" ? -1 : 1);
    }
    // On the document: clicking the picture's surround leaves focus on the panel.
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  });

  return (
    <>
      <div className="shot-gallery-head">
        <h2 id={titleId} className="shot-gallery-title">
          {video ? "Video" : "Screenshot"} {index + 1} of {shots.length}
        </h2>
        {video ? null : (
          <Button
            variant="secondary"
            compact
            aria-pressed={actualSize}
            onClick={() => setActualSize((current) => !current)}
          >
            Actual size
          </Button>
        )}
        <a className="shot-gallery-original" href={shot.src} target="_blank" rel="noreferrer">
          Open in new tab
        </a>
        <IconCloseButton onClick={onClose} />
      </div>
      <div className="shot-gallery-main">
        {several ? <StepButton label="Previous screenshot" path="M15 18l-6-6 6-6" onClick={() => step(-1)} /> : null}
        <div
          ref={stageRef}
          className={`shot-gallery-stage${scrolls ? " shot-gallery-stage--actual" : ""}`}
          role="group"
          aria-label={video ? "Video" : "Screenshot"}
          // Only a stage that scrolls is worth a tab stop.
          tabIndex={scrolls ? 0 : undefined}
        >
          <StageMedia key={shot.src} shot={shot} />
        </div>
        {several ? <StepButton label="Next screenshot" path="M9 18l6-6-6-6" onClick={() => step(1)} /> : null}
      </div>
      <div className="shot-gallery-about" aria-live="polite">
        {shot.caption ? (
          <div
            key={shot.src}
            className="shot-gallery-caption scroll-focus-ring"
            role="group"
            aria-label="Caption"
            tabIndex={0}
          >
            {shot.caption}
          </div>
        ) : (
          <p className="shot-gallery-quiet">No caption was given.</p>
        )}
        {shot.scene ? (
          <p className="shot-gallery-quiet" title={shot.scene}>
            Scene: <code>{sceneName(shot.scene)}</code>
          </p>
        ) : null}
      </div>
      {several ? <Filmstrip shots={shots} index={index} onSelect={onSelect} /> : null}
    </>
  );
}

function StepButton({ label, path, onClick }: { label: string; path: string; onClick: () => void }) {
  return (
    <Button variant="plain" className="shot-gallery-step" aria-label={label} title={label} onClick={onClick}>
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden>
        <path d={path} />
      </svg>
    </Button>
  );
}

/** Keyed by its shot, so a failure or a load belongs to one picture only. */
function StageMedia({ shot }: { shot: Shot }) {
  const [state, setState] = useState<"loading" | "loaded" | "missing">("loading");
  const video = isVideo(shot.src);
  const noun = video ? "video" : "screenshot";
  const name = shot.caption || `The ${noun} the agent captured`;
  if (state === "missing") {
    return (
      <div className="shot-gallery-missing" role="status">
        <p>The {noun}&rsquo;s file did not load. If it stays missing, ask the agent to capture it again.</p>
        <Button variant="secondary" compact onClick={() => setState("loading")}>
          Try again
        </Button>
      </div>
    );
  }
  return (
    <>
      {state === "loading" ? <p className="shot-gallery-loading">Loading the {noun}…</p> : null}
      {video ? (
        <video
          src={shot.src}
          aria-label={name}
          controls
          playsInline
          onLoadedData={() => setState("loaded")}
          onError={() => setState("missing")}
        />
      ) : (
        <img src={shot.src} alt={name} onLoad={() => setState("loaded")} onError={() => setState("missing")} />
      )}
    </>
  );
}

/** The whole set at a glance. One tab stop: the arrow keys move through it. */
function Filmstrip({
  shots,
  index,
  onSelect,
}: {
  shots: Shot[];
  index: number;
  onSelect: (src: string) => void;
}) {
  const stripRef = useRef<HTMLUListElement>(null);
  useEffect(() => {
    const strip = stripRef.current;
    const current = strip?.children[index];
    if (!strip || !(current instanceof HTMLElement)) return;
    scrollIntoRow(strip, current);
    // Focus follows only when it was already in the strip.
    if (strip.contains(document.activeElement)) current.querySelector("button")?.focus({ preventScroll: true });
  }, [index]);

  return (
    <ul ref={stripRef} className="shot-gallery-strip" aria-label="All screenshots">
      {shots.map((shot, position) => (
        <li key={shot.src}>
          <Button
            variant="plain"
            className="shot-gallery-thumb"
            aria-label={`Show ${isVideo(shot.src) ? "video" : "screenshot"} ${position + 1}${shot.caption ? `: ${shot.caption}` : ""}`}
            aria-current={position === index ? "true" : undefined}
            tabIndex={position === index ? 0 : -1}
            onClick={() => onSelect(shot.src)}
          >
            <ShotThumb src={shot.src} alt="" />
          </Button>
        </li>
      ))}
    </ul>
  );
}
