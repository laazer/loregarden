#!/usr/bin/env node
/**
 * Is the refusal toast's truncation notice actually on screen?
 *
 *   node scripts/measure-refusal-toast.mjs <base-url> <board-path> <out-dir> \
 *        --snapshot [--control-understate-refused]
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
 * Clicking "Start now" dispatches real agent runs, so the target is GATED in
 * code and not in this paragraph: pass `--snapshot`, and name a loopback host
 * that is not the live dev server's port. A prose warning is a claim a reader
 * has to check; a gate is a control. The verdict is reached before
 * `chromium.launch()`, so a refusal launches nothing, clicks nothing and
 * writes nothing into the out dir.
 *
 * `--control-understate-refused` shows the nothing-started claim below able to
 * FAIL, and starts no work at all: it subtracts one from the refused count read
 * off the toast title before the claim is evaluated, breaking the same conjunct
 * a batch with one started ticket breaks — one fewer refusal than requested.
 * Driving the claim through one of its own inputs is the only route left. Every
 * server the gate above admits runs with LOREGARDEN_SANDBOX=1
 * (services/local_instances.py:290) and `initiative_autopilot._dispatch`
 * returns False on `if settings.sandbox:` before any other check, so on a
 * permitted target `refused` ALWAYS equals `requested` and no selection can
 * make work start. That is why the earlier flag that added one unheld runnable
 * tile to the selection was withdrawn: on the only permitted target it changed
 * nothing observable, so its exit 0 read as a guard exercised when it had not
 * been (spec round 6). This flag can only
 * ever drive the claim false, never make a failing run pass, and
 * `control_understate_refused` is recorded in the JSON so a control run cannot
 * be mistaken for a measurement. What it proves is the claim's wiring and
 * arithmetic — that the predicate reads the title, that a false value reaches
 * the ac* failure channel, and that the process exits non-zero naming it — not
 * the server's dispatch, which a permitted target refuses by construction.
 *
 * Writes `<out-dir>/ac7.json` plus a toast and a board screenshot, prints the
 * JSON, and exits 1 when any claim in it is false — a measurement that found
 * the defect must not exit 0 alongside one that did not. `ac13_nothing_started`
 * is one of those claims: a measurement that quietly started real work is not
 * a measurement.
 */
import { chromium } from "playwright";
import { writeFileSync } from "node:fs";

const argv = process.argv.slice(2);
// Flags are honoured ANYWHERE in argv. A parser reading a fixed index is a
// gate an operator defeats by argument order, which is the docstring problem
// wearing different clothes.
const SNAPSHOT_OPT_IN = argv.includes("--snapshot");
const CONTROL_UNDERSTATE_REFUSED = argv.includes("--control-understate-refused");
const [BASE, BOARD, OUT] = argv.filter((a) => !a.startsWith("--"));
const WANT_REFUSALS = 5;
const LIVE_SERVER_PORT = "8000";

/**
 * The target gate. Returns the reason to refuse this base url, or null.
 *
 * Two independent conditions, because either one alone is defeatable: the
 * opt-in says the operator meant a snapshot, and the url says this cannot be
 * the primary dev server (loopback on `LIVE_SERVER_PORT`) or anybody else's
 * machine.
 */
function refusalReason(base) {
  if (!base) return "no base url given; usage: <base> <board> <out> --snapshot";
  let url;
  try {
    url = new URL(base);
  } catch {
    return "not a url";
  }
  if (!SNAPSHOT_OPT_IN) {
    return "pass --snapshot to confirm this is a snapshot server: Start now dispatches real agent runs";
  }
  if (url.hostname !== "127.0.0.1" && url.hostname !== "localhost") {
    return `host ${url.hostname} is not loopback (127.0.0.1 or localhost)`;
  }
  if (url.port === LIVE_SERVER_PORT) {
    return `port ${LIVE_SERVER_PORT} is the live dev server, not a snapshot`;
  }
  return null;
}

const targetRefusal = refusalReason(BASE);
if (targetRefusal !== null) {
  // One decided line, and nothing else: a stack trace would mean the script
  // stumbled into this rather than deciding it.
  console.error(`measure-refusal-toast: refusing ${BASE} — ${targetRefusal}`);
  process.exit(2);
}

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

// AC13 clause 2 — read the counts off the toast's own TITLE
// (`"<refused> of <requested> not started"`), never off the message body,
// which AC7 caps at one refusal line and so cannot answer "how many".
const titleText = await page.locator(".toast--warning .toast__title").first().textContent();
const counts = /^(\d+) of (\d+) not started$/.exec((titleText ?? "").trim());
const refusedCount = counts ? Number(counts[1]) : null;
const requestedCount = counts ? Number(counts[2]) : null;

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

// The control, applied to the PREDICATE'S INPUT and nowhere else: one fewer
// refusal than the toast reported is the arithmetic signature of a batch in
// which one ticket actually started, so it breaks the same conjunct the real
// hazard breaks. `refused_count` below still records what the title really
// said, and `ac8_*` still measures the true count, so a control run fails on
// `ac13_nothing_started` alone rather than on a second assertion for a
// derived reason.
const refusedForPredicate =
  CONTROL_UNDERSTATE_REFUSED && refusedCount !== null ? refusedCount - 1 : refusedCount;

// Nothing started only if every ticket this run selected came back refused.
// Equality on both sides matters: `refused === requested` alone would hold for
// a toast about some other batch, and `requested === picked.length` alone says
// nothing about what the server did with them.
const nothingStarted =
  refusedForPredicate !== null &&
  refusedForPredicate === requestedCount &&
  requestedCount === picked.length;

const result = {
  base_url: BASE,
  board: BOARD,
  control_understate_refused: CONTROL_UNDERSTATE_REFUSED,
  held_tiles_on_board: heldCount,
  selected: picked,
  toast_title: titleText,
  refused_count: refusedCount,
  requested_count: requestedCount,
  // An `ac*` key, so the failure channel at the foot of this file exits
  // non-zero on it: a run that started real work cannot also print a
  // successful AC7 measurement.
  ac13_nothing_started: nothingStarted,
  console_errors: consoleErrors,
  measured,
  clipboard_after_copy: copyValue,
  ac8_clipboard_lines: copyValue ? copyValue.split("\n").length : 0,
  // Against the refusal count the server actually reported, not against
  // `WANT_REFUSALS`: the two agree only when every selected tile refused, so
  // the constant quietly turned "the clipboard carries every refusal" into
  // "the batch was all holds" and failed the control run for the wrong reason.
  ac8_clipboard_carries_all_refusals:
    copyValue !== "" && refusedCount !== null && copyValue.split("\n").length === refusedCount,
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
