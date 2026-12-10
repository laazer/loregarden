// Colour is a GROUPING TINT, never identity and never status.
//
// 14 direct assemblies against 5 usable hue tokens cannot form an honest
// legend, so the grammar emits a slot plus a token NAME and consumers draw no
// colour legend. `--ac`/`--ac2` stay reserved for selection and hover and
// `--red`/`--rdl` for failure, and the grammar emits neither, so hue can never
// be misread as "this one is broken".

/** The categorical hues already on `:root`. This ticket adds no token. */
export const COLOR_SLOT_TOKENS = Object.freeze([
  "var(--blue)",
  "var(--grn)",
  "var(--amb)",
  "var(--vio)",
  "var(--ball)",
] as const);

/** FNV-1a 32-bit offset basis and prime. */
const FNV_OFFSET_BASIS = 2166136261;
const FNV_PRIME = 16777619;

/**
 * FNV-1a 32-bit over the key's UTF-16 code units, `>>> 0`. Stable across calls,
 * appends and process restarts; it never reads the tree.
 *
 * Exported under its own name for lg-construction-view-2894, whose `layout.ts`
 * addresses a piece's position by hashing the same `pieceKey` this module
 * already hashes for its colour slot. One hash, imported, rather than a second
 * one written inline: two FNVs drift, and the colour grouping and the geometry
 * would then disagree about identity.
 */
export function fnv1a32(key: string): number {
  let hash = FNV_OFFSET_BASIS >>> 0;
  for (let i = 0; i < key.length; i += 1) {
    hash ^= key.charCodeAt(i);
    hash = Math.imul(hash, FNV_PRIME);
  }
  return hash >>> 0;
}

/** `fnv1a32` modulo `COLOR_SLOT_TOKENS.length`. */
export function colorSlotForAssembly(key: string): number {
  return fnv1a32(key) % COLOR_SLOT_TOKENS.length;
}
