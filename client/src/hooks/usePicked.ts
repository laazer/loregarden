import { useState } from "react";

/**
 * Which item of a picture has its details open under it.
 *
 * The one the reader picked, while it is still there; otherwise `fallback`, the
 * one most worth reading. A picked item that leaves the list must not leave an
 * empty detail behind.
 */
export function usePicked<T>(
  items: readonly T[],
  idOf: (item: T) => string,
  fallback: T | undefined,
): { picked: T | undefined; pick: (item: T) => void } {
  const [id, setId] = useState<string | null>(null);
  return {
    picked: items.find((item) => idOf(item) === id) ?? fallback,
    pick: (item) => setId(idOf(item)),
  };
}
