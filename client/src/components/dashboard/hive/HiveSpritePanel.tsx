import { useMemo, type ReactNode } from "react";

import { listSpriteFallbacks } from "../../../lib/hive/spriteBundle/fallback";
import type { SpriteBundle } from "../../../lib/hive/spriteBundle/types";
import { useSpriteLoadFailures } from "../../../lib/hive/spriteLoadFailures";

export interface HiveSpritePanelProps {
  bundle: SpriteBundle;
  legacyCount: number;
  /**
   * This floor DRAWS named characters: the skin declares a named cast (manifest
   * `hasNamedCast`) AND at least one character resolved to a sprite. Not the manifest
   * flag on its own — a skin that declares a cast whose sprites all resolved to nothing
   * draws role portraits, and the panel should say so.
   */
  drawsNamedCast: boolean;
}

/**
 * Why there are no named characters. Gated on whether the floor draws a named cast, not on
 * `legacyCount === 0`, which cannot tell "this skin has no named cast" from "the bundle
 * covers every character" (D6).
 */
function CastLine({ legacyCount, drawsNamedCast }: { legacyCount: number; drawsNamedCast: boolean }) {
  if (!drawsNamedCast) {
    return <p>This skin has no named cast — every agent is drawn as its role portrait.</p>;
  }
  return <p>{legacyCount} characters use their legacy sprite</p>;
}

function BundleLine({ bundle }: { bundle: SpriteBundle }) {
  const count = Object.keys(bundle.characters).length;
  if (!bundle.bundleVersion) {
    return <p>No sprite bundle imported — every character uses its legacy sprite.</p>;
  }
  return (
    <p>
      bundle {bundle.bundleVersion.slice(0, 12)} · {count} characters
    </p>
  );
}

function FailureList() {
  const failures = useSpriteLoadFailures();
  if (failures.length === 0) {
    return (
      <>
        <h4>Failed to load (0)</h4>
        <p>No sprite failed to load.</p>
      </>
    );
  }
  return (
    <details open>
      <summary>Failed to load ({failures.length})</summary>
      <ul>
        {failures.map((failure) => (
          <li key={failure.url}>
            {failure.key} — {failure.url}
          </li>
        ))}
      </ul>
    </details>
  );
}

function SubstitutionList({ bundle }: { bundle: SpriteBundle }) {
  const groups = useMemo(() => listSpriteFallbacks(bundle), [bundle]);
  const total = groups.reduce((sum, group) => sum + group.substitutions.length, 0);
  return (
    <>
      <h4>Substitutions ({total})</h4>
      {groups.length === 0 ? <p>No substitutions.</p> : null}
      {groups.map((group) => (
        <details key={group.characterId}>
          <summary>
            {group.characterId} — {group.substitutions.length} substitutions
          </summary>
          <table>
            <thead>
              <tr>
                <th scope="col">Animation</th>
                <th scope="col">Direction</th>
                <th scope="col">Drawn as</th>
              </tr>
            </thead>
            <tbody>
              {group.substitutions.map((sub) => (
                <tr key={`${sub.animation}-${sub.direction}`}>
                  <td>{sub.animation}</td>
                  <td>{sub.direction}</td>
                  <td>{sub.drawnAs}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      ))}
    </>
  );
}

/**
 * The Alt+G Sprites panel: which sprite failed to load, and what each character is
 * substituting. A sibling of the aria-hidden `.hive-debug` layer so assistive tech reads it.
 */
export function HiveSpritePanel({
  bundle,
  legacyCount,
  drawsNamedCast,
}: HiveSpritePanelProps): ReactNode {
  return (
    <section className="hive-sprite-panel" aria-label="Sprites">
      <h3>Sprite bundle</h3>
      <BundleLine bundle={bundle} />
      <FailureList />
      <SubstitutionList bundle={bundle} />
      <CastLine legacyCount={legacyCount} drawsNamedCast={drawsNamedCast} />
    </section>
  );
}
