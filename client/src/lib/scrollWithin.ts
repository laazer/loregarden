/**
 * Scrolling that stays inside the panel it belongs to.
 *
 * `Element.scrollIntoView` scrolls *every* ancestor, `overflow: hidden` ones
 * included. The app frame is one of those, so once a panel's own scroller
 * bottomed out the browser kept going and dragged the whole app up off the top
 * of the window, leaving a blank band beneath it. It does not stop at an iframe
 * either: a loregarden client in the dashboard's Preview frame scrolled the
 * dashboard around it. These scroll only the ancestors meant to scroll.
 */

function isScroller(node: HTMLElement): boolean {
  const { overflowY } = getComputedStyle(node);
  return overflowY === "auto" || overflowY === "scroll" || overflowY === "overlay";
}

/** The nearest ancestor that actually scrolls, or null when nothing does. */
export function scrollableAncestor(node: HTMLElement): HTMLElement | null {
  let current: HTMLElement | null = node.parentElement;
  while (current) {
    if (isScroller(current)) return current;
    current = current.parentElement;
  }
  return null;
}

/**
 * Bring `node`'s top ("start") or bottom ("end") to the matching edge of its
 * nearest scroller. Does nothing when no ancestor scrolls — there is then
 * nothing that *should* move. Starting, it leaves room for the node's
 * `scroll-margin-top` (a sticky heading above it); `onlyIfAbove` skips a node
 * whose top is already showing.
 */
export function scrollIntoScroller(
  node: HTMLElement,
  block: "start" | "end",
  { behavior = "auto", onlyIfAbove = false }: { behavior?: ScrollBehavior; onlyIfAbove?: boolean } = {},
): void {
  const scroller = scrollableAncestor(node);
  if (!scroller) return;
  const nodeRect = node.getBoundingClientRect();
  const scrollerRect = scroller.getBoundingClientRect();
  const margin = Number.parseFloat(getComputedStyle(node).scrollMarginTop) || 0;
  const delta =
    block === "start" ? nodeRect.top - scrollerRect.top - margin : nodeRect.bottom - scrollerRect.bottom;
  if (onlyIfAbove && delta >= 0) return;
  // `scrollTo?.` because jsdom implements no element scrolling.
  scroller.scrollTo?.({ top: scroller.scrollTop + delta, behavior });
}

/**
 * `scrollIntoView({ block: "nearest" })` that stops at `boundary`: every
 * scroller between the two moves only as far as it must to show `node`, and
 * nothing from `boundary` outwards moves at all.
 *
 * Every scroller, not just the nearest: one that declares `overflow-y: auto` but
 * is as tall as its content cannot reveal anything, and the one around it can.
 */
export function revealWithin(boundary: HTMLElement, node: HTMLElement): void {
  for (let current = node.parentElement; current && current !== boundary; current = current.parentElement) {
    if (!isScroller(current)) continue;
    // Measured per scroller, because scrolling an inner one moves the node.
    const nodeRect = node.getBoundingClientRect();
    const rect = current.getBoundingClientRect();
    const above = nodeRect.top - rect.top;
    const below = nodeRect.bottom - rect.bottom;
    let delta = 0;
    if (above < 0) delta = above;
    else if (below > 0) delta = Math.min(above, below); // never past the node's own top
    // `scrollTo?.` because jsdom implements no element scrolling.
    if (delta !== 0) current.scrollTo?.({ top: current.scrollTop + delta });
  }
}

/** Scroll `node`'s nearest scroller all the way down. */
export function scrollScrollerToBottom(node: HTMLElement, behavior: ScrollBehavior = "auto"): void {
  const scroller = scrollableAncestor(node);
  scroller?.scrollTo?.({ top: scroller.scrollHeight, behavior });
}

/** Centre `node` in `row`, a sideways scroller, without moving anything outside it. */
export function scrollIntoRow(row: HTMLElement, node: HTMLElement): void {
  const nodeRect = node.getBoundingClientRect();
  const rowRect = row.getBoundingClientRect();
  const delta = nodeRect.left + nodeRect.width / 2 - (rowRect.left + rowRect.width / 2);
  // `scrollTo?.` because jsdom implements no element scrolling.
  row.scrollTo?.({ left: row.scrollLeft + delta });
}
