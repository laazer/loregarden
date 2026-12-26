import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";

import { IS_DEV } from "../../../api/viteEnv";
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
}

type Standing = Extract<HiveCharacterSprite, { kind: "bundle" }>["standing"];
type SheetSize = { w: number; h: number };

function percentOffset(offset: number, sheet: number, cell: number): number {
  return sheet === cell ? 0 : (offset / (sheet - cell)) * 100;
}

function sheetStyle(standing: Standing, sheet: SheetSize | null): CSSProperties {
  const { rect, footAnchor, mirrored } = standing;
  const style: CSSProperties = { aspectRatio: `${rect.w} / ${rect.h}` };
  if (mirrored) {
    style.transform = "scaleX(-1)";
    style.transformOrigin = `${(footAnchor.x / rect.w) * 100}% 100%`;
  }
  // Until the probe reports the sheet's size the crop cannot be placed: the box stays empty (D9).
  if (sheet) {
    style.backgroundImage = `url("${standing.sheetUrl}")`;
    style.backgroundSize = `${(sheet.w / rect.w) * 100}% ${(sheet.h / rect.h) * 100}%`;
    style.backgroundPosition = `${percentOffset(rect.x, sheet.w, rect.w)}% ${percentOffset(rect.y, sheet.h, rect.h)}%`;
  }
  return style;
}

/** A bundle standing pose: one cell of a sheet, anchored to the bottom of the sprite box. */
function SheetSprite({
  spriteKey,
  standing,
  className,
  alt,
  style,
  onError,
}: {
  spriteKey: string;
  standing: Standing;
  className: string;
  alt: string;
  style?: CSSProperties;
  onError: () => void;
}) {
  const [sheet, setSheet] = useState<SheetSize | null>(null);
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;
  useEffect(() => {
    let live = true;
    setSheet(null);
    const probe = new Image();
    probe.onload = () => {
      if (live) setSheet({ w: probe.naturalWidth, h: probe.naturalHeight });
    };
    probe.onerror = () => {
      if (live) onErrorRef.current();
    };
    probe.src = standing.sheetUrl;
    return () => {
      live = false;
    };
  }, [standing.sheetUrl]);
  return (
    <div
      className={`${className} hive-sprite hive-sprite--sheet`}
      role="img"
      aria-label={alt}
      data-sprite-key={spriteKey}
      style={style}
    >
      <div className="hive-sprite__cell" data-sprite-kind="bundle" style={sheetStyle(standing, sheet)} />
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
