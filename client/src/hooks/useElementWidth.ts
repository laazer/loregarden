import { useCallback, useState } from "react";

/**
 * An element's content width as it changes, or null before it is measured (and
 * where nothing measures, as in jsdom), so the caller states its own default.
 */
export function useElementWidth<T extends Element>(): [ref: (node: T | null) => (() => void) | undefined, width: number | null] {
  const [width, setWidth] = useState<number | null>(null);
  const ref = useCallback((node: T | null) => {
    if (!node || typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}
