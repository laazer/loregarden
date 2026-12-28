import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";

import { IS_DEV } from "../../../api/viteEnv";
import { cropStyle } from "../../../lib/hive/spriteBundle/crop";
import { measureSheet, sheetSize } from "../../../lib/hive/spriteBundle/sheetSize";
import type { SpriteSize } from "../../../lib/hive/spriteBundle/types";
import { reportSpriteLoadFailure } from "../../../lib/hive/spriteLoadFailures";
import type { HiveCharacterSprite } from "../../../lib/hive/spriteUrls";

export interface HiveSpriteProps {
  spriteKey: string;
  sprite: HiveCharacterSprite;
  fallbackText: string;
  isDev?: boolean;
  className?: string;
  alt?: string;
  /** Applied to the outermost element, whichever form the sprite takes. */
  style?: CSSProperties;
  /**
   * Hands the bundle cell to the floor's tiered loop, which then owns the frame it
   * draws (lg-hive-office-2783). Present only on the bundle branch and only where a
   * caller animates: a character the bundle does not cover keeps its static sprite
   * with no extra branch anywhere, because there is no cell to hand over.
   */
  cellRef?: (element: HTMLElement | null) => void;
}

type Standing = Extract<HiveCharacterSprite, { kind: "bundle" }>["standing"];

/**
 * A bundle standing pose: one cell of a sheet, anchored to the bottom of the sprite box.
 *
 * Two owners of one cell, and which one is in charge is `cellRef`. Without it this
 * component probes the sheet and draws the standing crop, which is every static body
 * on the floor and both sets of residents. With it, the floor's tiered loop owns the
 * cell's background and this component writes only the aspect-ratio box — React would
 * otherwise clobber the animated frame on its next render of an unrelated prop
 * (lg-hive-office-2783, R10). The crop maths is `crop.ts`'s either way, so the
 * mirrored pivot has one answer rather than two that drift.
 */
function SheetSprite({
  spriteKey,
  standing,
  className,
  alt,
  style,
  cellRef,
  onError,
}: {
  spriteKey: string;
  standing: Standing;
  className: string;
  alt: string;
  style?: CSSProperties;
  cellRef?: (element: HTMLElement | null) => void;
  onError: () => void;
}) {
  const owned = cellRef !== undefined;
  const [sheet, setSheet] = useState<SpriteSize | null>(() => sheetSize(standing.sheetUrl));
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;
  useEffect(() => {
    if (owned) return undefined;
    let live = true;
    const url = standing.sheetUrl;
    setSheet(sheetSize(url));
    void measureSheet(url).then((size) => {
      if (!live) return;
      if (size) setSheet(size);
      // A failed probe is reported, never swallowed: the element is unmounted for the
      // legacy PNG (D4) or the magenta marker (D5), and the panel keeps the url.
      else onErrorRef.current();
    });
    return () => {
      live = false;
    };
  }, [owned, standing.sheetUrl]);
  const { rect, footAnchor, mirrored } = standing;
  return (
    <div
      className={`${className} hive-sprite hive-sprite--sheet`}
      role="img"
      aria-label={alt}
      data-sprite-key={spriteKey}
      style={style}
    >
      <div
        ref={cellRef}
        className="hive-sprite__cell"
        data-sprite-kind="bundle"
        // The box, and nothing else, where the loop owns the frame: a constant style
        // prop is one React never re-writes, so the loop's crop survives a re-render.
        style={owned ? { aspectRatio: `${rect.w} / ${rect.h}` } : cropStyle({ sheetUrl: standing.sheetUrl, rect, footAnchor, mirrored }, sheet)}
      />
    </div>
  );
}

function MissingMarker({
  spriteKey,
  url,
  className,
  style,
}: {
  spriteKey: string;
  url: string;
  className: string;
  style?: CSSProperties;
}) {
  return (
    <div
      className={`${className} hive-sprite hive-sprite-missing`}
      style={style}
      role="img"
      aria-label={`Missing sprite: ${spriteKey}`}
      data-sprite-key={spriteKey}
      title={`${spriteKey} failed to load: ${url}`}
    >
      <span>missing</span>
      <span className="hive-sprite-missing__key">{spriteKey}</span>
    </div>
  );
}

/**
 * One sprite on the Hive floor: a bundle sheet crop or a legacy PNG. A failed load is
 * reported, and the failed element is unmounted, never hidden: development shows the
 * magenta marker (D5); production steps down bundle pose → legacy PNG → initials (D4).
 */
export function HiveSprite({
  spriteKey,
  sprite,
  fallbackText,
  isDev = IS_DEV,
  className = "",
  alt = spriteKey,
  style,
  cellRef,
}: HiveSpriteProps): ReactNode {
  const [failed, setFailed] = useState<readonly string[]>([]);
  const sheetUrl = sprite.kind === "bundle" ? sprite.standing.sheetUrl : null;
  const legacyUrl = sprite.kind === "bundle" ? sprite.legacyUrl : sprite.url;
  const fail = (url: string) => {
    reportSpriteLoadFailure(spriteKey, url, { isDev });
    setFailed((prev) => (prev.includes(url) ? prev : [...prev, url]));
  };
  const failedHere = failed.filter((url) => url === sheetUrl || url === legacyUrl);

  if (isDev && failedHere.length > 0) {
    return <MissingMarker spriteKey={spriteKey} url={failedHere[0]} className={className} style={style} />;
  }
  if (sprite.kind === "bundle" && sheetUrl && !failedHere.includes(sheetUrl)) {
    return (
      <SheetSprite
        spriteKey={spriteKey}
        standing={sprite.standing}
        className={className}
        alt={alt}
        style={style}
        cellRef={cellRef}
        onError={() => fail(sheetUrl)}
      />
    );
  }
  if (legacyUrl && !failedHere.includes(legacyUrl)) {
    return (
      <img
        className={className}
        style={style}
        src={legacyUrl}
        alt={alt}
        draggable={false}
        data-sprite-key={spriteKey}
        onError={() => fail(legacyUrl)}
      />
    );
  }
  return (
    <div className={className} style={style} aria-hidden data-sprite-key={spriteKey}>
      {fallbackText}
    </div>
  );
}
