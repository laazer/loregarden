/**
 * `checkResolvedContrast` exempts the text of an inactive control, as WCAG
 * 1.4.3 does by name, and says how many it exempted.
 *
 * Once ancestor `opacity` was composited, every `.btn-primary:disabled
 * { opacity: 0.45 }` on a page read as unreadable, and seven surfaces failed
 * Visual QA on buttons that were dim because they were off. The exemption
 * reads `disabled` the way `isTabbable` does: the attribute, `aria-disabled`,
 * and a disabled fieldset.
 */

import { checkResolvedContrast } from "../usabilityCheck";

function render(html: string): HTMLElement {
  const root = document.createElement("div");
  root.innerHTML = html;
  document.body.appendChild(root);
  return root;
}

/** Stand in for a layout engine: jsdom lays nothing out. */
function withLayout(): void {
  jest
    .spyOn(HTMLElement.prototype, "getBoundingClientRect")
    .mockReturnValue({ width: 320, height: 40, top: 12, left: 8 } as DOMRect);
}

const UNREADABLE = "color: rgb(120, 120, 120); background-color: rgb(130, 130, 130);";
const READABLE = "color: rgb(240, 240, 240); background-color: rgb(20, 22, 26);";

beforeEach(withLayout);
afterEach(() => {
  jest.restoreAllMocks();
  document.body.innerHTML = "";
});

describe("text of an inactive control", () => {
  it.each([
    ["a disabled button", `<button disabled style="${UNREADABLE}">Save</button>`],
    ["an aria-disabled control", `<a aria-disabled="true" style="${UNREADABLE}">Open</a>`],
    ["text inside a disabled button", `<button disabled style="${UNREADABLE}"><span>Save</span></button>`],
    ["a control in a disabled fieldset", `<fieldset disabled><button style="${UNREADABLE}">Go</button></fieldset>`],
  ])("is not failed for %s, and the reason counts it", (_label, inactive) => {
    const outcome = checkResolvedContrast(render(`<p style="${READABLE}">Ready</p>${inactive}`));

    expect(outcome.kind).toBe("measured-good");
    expect(outcome.findings).toEqual([]);
    expect(outcome.reason).toContain("1 inside a disabled control, which WCAG 1.4.3 exempts from contrast");
  });

  it("still fails the same colours on an enabled control", () => {
    const outcome = checkResolvedContrast(render(`<button style="${UNREADABLE}">Save</button>`));

    expect(outcome.kind).toBe("measured-bad");
    expect(outcome.reason).not.toContain("disabled control");
  });

  it("says why nothing was measured when the only text is inactive", () => {
    const outcome = checkResolvedContrast(render(`<button disabled style="${UNREADABLE}">Save</button>`));

    expect(outcome.kind).toBe("not-measured");
    expect(outcome.reason).toContain("1 inside a disabled control");
  });
});
