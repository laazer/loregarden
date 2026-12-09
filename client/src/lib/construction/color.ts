// Colour is a GROUPING TINT, never identity and never status.
//
// 14 direct assemblies against 5 usable hue tokens cannot form an honest
// legend, so the grammar emits a slot plus a token NAME and consumers draw no
// colour legend. `--ac`/`--ac2` stay reserved for selection and hover and
// `--red`/`--rdl` for failure, and the grammar emits neither, so hue can never
// be misread as "this one is broken".

/** The categorical hues already on `:root`. This ticket adds no token. */
export declare const COLOR_SLOT_TOKENS: readonly [
  "var(--blue)",
  "var(--grn)",
  "var(--amb)",
  "var(--vio)",
  "var(--ball)",
];

/**
 * FNV-1a 32-bit over the key's UTF-16 code units, `>>> 0`, modulo
 * `COLOR_SLOT_TOKENS.length`. Stable across calls, appends and process
 * restarts; it never reads the tree.
 */
export declare function colorSlotForAssembly(key: string): number;
