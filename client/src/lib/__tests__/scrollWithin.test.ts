import { revealWithin, scrollIntoScroller, scrollScrollerToBottom } from "../scrollWithin";

/** frame (overflow: hidden) > scroller (overflow-y: auto) > target. */
function build() {
  const frame = document.createElement("div");
  frame.style.overflow = "hidden";
  const scroller = document.createElement("div");
  scroller.style.overflowY = "auto";
  const target = document.createElement("div");
  scroller.appendChild(target);
  frame.appendChild(scroller);
  document.body.appendChild(frame);
  Object.defineProperty(scroller, "scrollHeight", { value: 2000, configurable: true });
  scroller.scrollTop = 100;
  scroller.getBoundingClientRect = () => ({ top: 50, bottom: 450 }) as DOMRect;
  target.getBoundingClientRect = () => ({ top: 700, bottom: 900 }) as DOMRect;
  return { frame, scroller, target };
}

const scrollTo = jest.fn();
const scrollIntoView = jest.fn();

beforeEach(() => {
  scrollTo.mockClear();
  scrollIntoView.mockClear();
  Element.prototype.scrollTo = scrollTo as unknown as Element["scrollTo"];
  Element.prototype.scrollIntoView = scrollIntoView;
});

afterEach(() => {
  delete (Element.prototype as Partial<Element>).scrollTo;
  delete (Element.prototype as Partial<Element>).scrollIntoView;
  document.body.innerHTML = "";
});

describe("scrollWithin", () => {
  test("lines a node's top up with its scroller's top, moving nothing else", () => {
    const { scroller, target } = build();
    scrollIntoScroller(target, "start");
    // 100 already scrolled + (700 - 50) to bring the top edge up.
    expect(scrollTo.mock.instances).toEqual([scroller]);
    expect(scrollTo).toHaveBeenCalledWith({ top: 750, behavior: "auto" });
    expect(scrollIntoView).not.toHaveBeenCalled();
  });

  test("lines a node's foot up with its scroller's foot", () => {
    const { target } = build();
    scrollIntoScroller(target, "end");
    expect(scrollTo).toHaveBeenCalledWith({ top: 550, behavior: "auto" });
  });

  test("scrolls a scroller to its bottom", () => {
    const { scroller, target } = build();
    scrollScrollerToBottom(target, "smooth");
    expect(scrollTo.mock.instances).toEqual([scroller]);
    expect(scrollTo).toHaveBeenCalledWith({ top: 2000, behavior: "smooth" });
  });

  test("an overflow:hidden ancestor is never scrolled — with no real scroller nothing moves", () => {
    const frame = document.createElement("div");
    frame.style.overflow = "hidden";
    const target = document.createElement("div");
    frame.appendChild(target);
    document.body.appendChild(frame);
    scrollIntoScroller(target, "start");
    scrollScrollerToBottom(target);
    expect(scrollTo).not.toHaveBeenCalled();
  });

  /** page scroller > boundary > outer scroller > inner scroller > node, laid out by hand. */
  function buildNested(node: { top: number; bottom: number }) {
    const [page, boundary, outer, inner, target] = Array.from({ length: 5 }, () => document.createElement("div"));
    for (const scroller of [page, outer, inner]) scroller.style.overflowY = "auto";
    page.append(boundary);
    boundary.append(outer);
    outer.append(inner);
    inner.append(target);
    document.body.append(page);
    page.getBoundingClientRect = () => ({ top: 0, bottom: 10 }) as DOMRect;
    outer.getBoundingClientRect = () => ({ top: 100, bottom: 300 }) as DOMRect;
    // As tall as its content: it declares a scroller and cannot scroll.
    inner.getBoundingClientRect = () => ({ top: 0, bottom: 1000 }) as DOMRect;
    target.getBoundingClientRect = () => node as DOMRect;
    outer.scrollTop = 40;
    return { boundary, outer, target };
  }

  test.each([
    ["below the fold, by its foot", { top: 480, bottom: 500 }, 240],
    ["above the fold, by its top", { top: 80, bottom: 100 }, 20],
    ["taller than the scroller, by its top", { top: 150, bottom: 600 }, 90],
  ])("reveals a node %s in the scroller that can, and never the page outside the boundary", (_where, node, top) => {
    const { boundary, outer, target } = buildNested(node);
    revealWithin(boundary, target);
    expect(scrollTo.mock.instances).toEqual([outer]);
    expect(scrollTo).toHaveBeenCalledWith({ top });
    expect(scrollIntoView).not.toHaveBeenCalled();
  });

  test("leaves a node already in view where it is", () => {
    const { boundary, target } = buildNested({ top: 150, bottom: 180 });
    revealWithin(boundary, target);
    expect(scrollTo).not.toHaveBeenCalled();
  });
});
