#!/usr/bin/env node
/**
 * Is the refusal toast's truncation notice actually on screen?
 *
 *   node scripts/measure-refusal-toast.mjs <base-url> <board-path> <out-dir>
 *
 * Starts a batch of held tiles on a running initiative board and reads
 * `.toast__message`'s own geometry back out of the browser: the notice line's
 * bottom offset against the element's `clientHeight`, under the `max-height:
 * 5.8em` clamp that has no ellipsis and says nothing when it cuts.
 *
 * It exists because the arithmetic version of this check was wrong. A first
 * implementation sized the cap against an assumed 380px toast, put the notice
 * last, and passed a jest suite; jsdom lays nothing out, so nothing noticed
 * that the real content box is 258px and the notice was rendering at 88-120px,
 * below a 70px clip. Three refusals AND the notice of their existence were
 * invisible. So the clamp is measured in a real browser, never counted.
 *
 * Point it at a SNAPSHOT server: starting work is a write.
 *
 * Writes `<out-dir>/ac7.json` plus a toast and a board screenshot, prints the
 * JSON, and exits 1 when any claim in it is false — a measurement that found
 * the defect must not exit 0 alongside one that did not.
 */
import { chromium } from "playwright";
import { writeFileSync } from "node:fs";

const BASE = process.argv[2];
const BOARD = process.argv[3];
const OUT = process.argv[4];
const WANT_REFUSALS = 5;

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const consoleErrors = [];
page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
page.on("pageerror", (e) => consoleErrors.push(String(e)));

await page.goto(`${BASE}${BOARD}`, { waitUntil: "load", timeout: 60000 });
// The board is one of the initiative page's views; the default is the schedule.
await page.getByRole("tab", { name: "Board", exact: true }).click({ timeout: 60000 });
await page.locator(".plan-board").waitFor({ timeout: 60000 });

// Every column draws COLUMN_SHOWN = 12 families before "Show all", and the 36
// holds are spread across columns, so the caps are lifted to reach 5 of them.
// Lifting them is the operator's own control, not a test hook.
await page.waitForTimeout(5000);
for (let pass = 0; pass < 10; pass += 1) {
  const more = page.getByRole("button", { name: /Show all/ });
  if ((await more.count()) === 0) break;
  await more.first().click();
  await page.waitForTimeout(800);
}

// A HELD tile is one whose foot carries the clear action; those are the ones
// the server refuses, which is what produces the refusal toast.
const held = page.locator(".plan-tile-under", { has: page.locator(".plan-tile-hold") });
await held.first().waitFor({ timeout: 40000 });
const heldCount = await held.count();
if (heldCount < WANT_REFUSALS) throw new Error(`board shows ${heldCount} held tiles, need ${WANT_REFUSALS}`);

const picked = [];
for (let i = 0; i < WANT_REFUSALS; i += 1) {
  const box = held.nth(i).locator('input[type="checkbox"]');
  picked.push(await box.getAttribute("aria-label"));
  await box.scrollIntoViewIfNeeded();
  await box.check();
}

await page.getByRole("button", { name: "Start now", exact: true }).click();

const message = page.locator(".toast--warning .toast__message");
await message.waitFor({ timeout: 40000 });

const measured = await message.evaluate((el) => {
  const style = getComputedStyle(el);
  const lineHeightPx = Number.parseFloat(style.lineHeight);
  // `textContent`, not `innerText`: `innerText` is layout-aware and the
  // clipped tail would vanish from it, so it cannot tell a cut line from an
  // absent one. The newlines are real breaks only because of `pre-line`.
  const text = el.textContent ?? "";
  const lines = text.split("\n");

  // One client rect per line BOX, via a Range over just the first line's text
  // node content: `overflow: hidden` clips painting, not geometry, so a line
  // laid out below the clip still reports its true offset. That is exactly how
  // round 1's trailer was caught at 88-120px inside a 70px box.
  const range = document.createRange();
  range.selectNodeContents(el);
  const rects = Array.from(range.getClientRects());
  const top = el.getBoundingClientRect().top;
  const boxes = [];
  for (const r of rects) {
    const key = Math.round(r.top * 100);
    if (!boxes.some((b) => b.key === key)) boxes.push({ key, bottomOffset: r.bottom - top });
  }
  boxes.sort((a, b) => a.key - b.key);

  return {
    whiteSpace: style.whiteSpace,
    fontSize: style.fontSize,
    lineHeightPx,
    maxHeight: style.maxHeight,
    contentBoxWidthPx: el.getBoundingClientRect().width,
    clientHeightPx: el.clientHeight,
    scrollHeightPx: el.scrollHeight,
    text,
    lineCount: lines.length,
    firstLine: lines[0],
    // The notice is line 1 of the message; its bottom offset is the bottom of
    // the LAST visual line box the notice wraps to.
    noticeLineBoxBottomOffsetPx: boxes.length ? boxes[0].bottomOffset : null,
    lineBoxBottomOffsetsPx: boxes.map((b) => Number(b.bottomOffset.toFixed(2))),
  };
});

// AC8 on the same surface: the Copy control must hand over the UNCAPPED list,
// or AC7's notice is a false statement. Read it off the real clipboard rather
// than off a prop, because the prop is what the test already pins.
await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
await page.locator(".toast--warning").getByRole("button", { name: /copy/i }).click();
await page.waitForTimeout(500);
const copyValue = await page.evaluate(() => navigator.clipboard.readText());

await page.locator(".toast--warning").screenshot({ path: `${OUT}/toast.png` });
await page.screenshot({ path: `${OUT}/board.png` });
await browser.close();

const noticeVisible =
  measured.noticeLineBoxBottomOffsetPx !== null &&
  measured.noticeLineBoxBottomOffsetPx <= measured.clientHeightPx;

const result = {
  base_url: BASE,
  board: BOARD,
  held_tiles_on_board: heldCount,
  selected: picked,
  console_errors: consoleErrors,
  measured,
  clipboard_after_copy: copyValue,
  ac8_clipboard_lines: copyValue ? copyValue.split("\n").length : 0,
  ac8_clipboard_carries_all_refusals: copyValue ? copyValue.split("\n").length === WANT_REFUSALS : false,
  ac8_clipboard_excludes_notice: copyValue ? !/shown — Copy message for all\./.test(copyValue) : false,
  ac7_notice_first: /^\d+ of \d+ shown — Copy message for all\.$/.test(measured.firstLine),
  ac7_notice_bottom_within_client_height: noticeVisible,
  ac7_pre_line_applied: measured.whiteSpace === "pre-line",
  ac7_refusal_lines_rendered: measured.lineCount - 1,
};
writeFileSync(`${OUT}/ac7.json`, JSON.stringify(result, null, 2));
console.log(JSON.stringify(result, null, 2));

const failed = Object.entries(result)
  .filter(([key, value]) => key.startsWith("ac") && value === false)
  .map(([key]) => key);
if (result.console_errors.length > 0) failed.push("console_errors");
if (failed.length > 0) {
  console.error(`measure-refusal-toast: failed — ${failed.join(", ")}`);
  process.exit(1);
}
