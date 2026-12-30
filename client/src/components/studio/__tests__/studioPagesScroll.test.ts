/**
 * A Studio page scrolls only while the body above it is a flex column: the body
 * clips, and the pages bound themselves with `flex: 1; min-height: 0`, which a
 * block parent ignores. jsdom has no layout, so this reads the stylesheets.
 */

import fs from "node:fs";
import path from "node:path";

const SRC = path.resolve(__dirname, "../../..");

/** The declarations of the first rule whose whole selector is `selector`. */
function rule(file: string, selector: string): string {
  const css = fs.readFileSync(path.join(SRC, file), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const body = new RegExp(`(?:^|\\})\\s*${selector.replace(".", "\\.")}\\s*\\{([^}]*)\\}`).exec(css)?.[1];
  if (body === undefined) throw new Error(`${file} has no rule for ${selector}`);
  return body.replace(/\s+/g, " ");
}

it("holds the page to the body's height", () => {
  const body = rule("index.css", ".studio-body");
  expect(body).toContain("display: flex;");
  expect(body).toContain("flex-direction: column;");
  expect(body).toContain("min-height: 0;");
});

it.each([
  ["components/studio/StudioIndex.css", ".studio-index"],
  ["components/studio/StudioEditorShell.css", ".studio-record"],
])("%s scrolls inside it", (file, selector) => {
  const page = rule(file, selector);
  expect(page).toContain("flex: 1;");
  expect(page).toContain("min-height: 0;");
  expect(page).toContain("overflow-y: auto;");
});
