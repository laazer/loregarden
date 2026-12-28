#!/usr/bin/env node
/**
 * Measure, in a real browser, that the Hive floor's letterbox has a box — and
 * that it keeps one when its size container's block axis is indefinite.
 * lg-hive-office-3537, criteria AC1, AC2, AC3, AC5.
 *
 *   node scripts/probe-hive-floor-letterbox.mjs --base-url http://localhost:5173
 *
 * The defect is a box at paint time and nothing persists it. A container-query
 * BLOCK length (`cqh`) resolves to **0**, not to the rendered height, whenever
 * its size container's block axis is indefinite, and `min-height` does not make
 * it definite. `.hive-css--rooms` sizes itself from `100cqh`
 * (HiveCssFloor.css:144-145) and scales every sprite from it (`--hive-tile`,
 * :123), so on such a host the floor and all its occupants are 0 x 0 inside a
 * host that still measures 440 px tall: every element is in the DOM, every
 * sprite image has loaded, and `getBoundingClientRect()` on the HOST agrees
 * with the eye while the child reports nothing.
 *
 * jsdom lays nothing out, so no jest test can carry this. Which TEXT SHAPES can
 * collapse is settled in jest, by
 * `src/test/__tests__/containerQueryDefiniteness.test.ts`; the measured box is
 * settled here. Neither is sufficient alone, and this repo has no playwright
 * test runner to merge them (out of scope — see the ticket).
 *
 * WHY IT ASSERTS POSITION AND NOT ONLY SIZE (trap G1, ui-design D3). The fix
 * deletes `width`/`height` from a rule that also declares
 * `left: 50%; top: 50%; transform: translate(-50%, -50%)` (:141-143). `inset: 0`
 * overrides `left`/`top` but NOT `transform`. Left behind, the floor is
 * displaced half its own size up and left, mostly outside its
 * `overflow: hidden` host — and `getBoundingClientRect()` still reports the
 * correct WIDTH and HEIGHT. Every size-only assertion passes on a visibly
 * broken floor. So each row also carries the floor's centre offset from its
 * host's centre and whether its rect is contained in the host's.
 *
 * WHY IT REFUSES RATHER THAN PRINTING A REASONABLE-LOOKING ZERO:
 *
 *   (a) the indefinite-host arm RESTYLES the real `.machine-floor__office`
 *       chain in the page (`flex: 1; min-height: 440px; height: auto` under
 *       auto-height ancestors — the retired Hive panel's three declarations)
 *       rather than cloning the DOM or copying the CSS into a fixture page, and
 *       then CHECKS THAT THE ARM TOOK: the host itself must still measure at
 *       least its min-height. An arm whose host collapsed too is measuring a
 *       different defect, and exits 2;
 *   (b) it exits non-zero when it found NO AGENT BODY. AC1 needs a measured
 *       `.hive-css__agent-avatar`, and a quiet instance renders none. The
 *       fallback surface is `hive-floor-cases.html`, a backend-free Vite entry
 *       that mounts the same floor in a copy of the same host, and the row
 *       PRINTS WHICH SURFACE carried the clause. Silently measuring zero bodies
 *       and passing is the failure to avoid. A resident or station sprite is
 *       NOT substituted for an agent body: those are 1.6 tiles where the
 *       officeplace agent is 2.6 (HiveCssFloor.css:271), so they would answer a
 *       different question;
 *   (c) it waits on `scripts/lib/pageSettled.mjs` SETTLED before any aspect
 *       assertion. `--hive-map-aspect` is published from a runtime Image load
 *       (HiveCssFloor.tsx:165-176); before it resolves, `floorAspect` falls back
 *       to `map.width / map.height` = 1.2 and the box is non-zero but the WRONG
 *       shape.
 *
 * RED FIRST. Run against UNMODIFIED CSS this is expected to FAIL, on the
 * indefinite-host rows reporting 0 x 0 — that failure is the evidence the
 * instrument works, and the `/machine/floor` rows it prints at the same time
 * are the pre-change baseline AC3 and AC5 hold the fix to. A probe that has
 * never been red is not an instrument.
 *
 * Accepted fidelity limit: headless chromium substitutes fonts, which moves
 * text but not the floor — every assertion here is a box against its own host
 * measured in the same page, and the collapse being reproduced is the whole
 * box, not a few per cent of it.
 *
 * Exit codes: 0 every row agreed · 1 a row disagreed · 2 the measurement could
 * not be trusted (no playwright, no server, no agent body, an arm that did not
 * take).
 */
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { SETTLED, TRACK_FETCHES } from "./lib/pageSettled.mjs";

const here = dirname(fileURLToPath(import.meta.url));
void resolve(here, "../src");

function arg(flag, fallback) {
  const i = process.argv.indexOf(flag);
  return i !== -1 && process.argv[i + 1] ? process.argv[i + 1] : fallback;
}

const baseUrl = arg("--base-url", "http://localhost:5173").replace(/\/$/, "");
const settleTimeout = Number(arg("--settle-timeout", "30000"));
if (!Number.isFinite(settleTimeout) || settleTimeout <= 0) {
  console.error(`--settle-timeout must be a positive number of milliseconds, got ${arg("--settle-timeout")}`);
  process.exit(2);
}

/**
 * The widths the criteria name, as shipped.
 *
 * AC5 binds at 320, 390 AND 640 — the spec stage's round-2 answer. A bar proven
 * at one width is an instance, not the class; `host_content_width(W) = W - 102`
 * is exactly linear across the range, so holding it at both ends holds it
 * throughout. 320 is the hard floor (ui-design assumption 3) and 640 is the
 * breakpoint's own edge.
 *
 * 641 is here for a mutation no other width catches: a narrow rule written at
 * `max-width: 768px` instead of 640 satisfies AC5 at 320/390/640 and leaves
 * 1440 untouched, so only the pixel ABOVE the breakpoint can see it. AC5's last
 * clause — "above 640px the host keeps `height: clamp(360px, 46vh, 620px)`" —
 * is asserted there and nowhere else.
 */
const VIEWPORTS = [
  { label: "320", width: 320, height: 844 },
  { label: "390", width: 390, height: 844 },
  { label: "640", width: 640, height: 844 },
  { label: "641", width: 641, height: 844 },
  { label: "1440", width: 1440, height: 844 },
];

/** AC2 names 390 and 1440; the indefinite arm is run at those two only. */
const INDEFINITE_LABELS = new Set(["390", "1440"]);

/**
 * OFFICEPLACE_FLOOR's background art, 998 x 656 (officeplaceLayout.ts:10), and
 * the tolerance AC1 states. This is what `--hive-map-aspect` resolves to once
 * the Image has loaded; 60/50 = 1.2 is the pre-load fallback, which is 21% out
 * and therefore caught by this bar rather than hidden by it.
 */
const MAP_ASPECT = 998 / 656;
const ASPECT_TOLERANCE = 0.01;

/**
 * AC1's bar for an agent body's rendered box, in CSS px — and the single
 * width AC1 states it at.
 *
 * Everywhere else a body must still be NON-ZERO (that is AC2's substance, and
 * a zero sprite is the defect's own signature), but not 8 px. AC1 reads "At
 * 390x844 ... at least one agent body inside it has a non-zero box of at least
 * 8 CSS px"; no criterion states a sprite size at 320, 640, 641 or 1440, and
 * at 320 the floor is width-bound at 218 px of host content, so a 2.6-tile
 * officeplace body measures 7.4 px there by arithmetic nobody decided against.
 * Holding the 8 px bar at 320 would be this probe asserting a requirement the
 * spec does not make — and, because the only lever for it is the page's own
 * chrome, one no sizing fix could satisfy without overflowing the viewport.
 * The measured value is printed in every row either way.
 */
const MIN_AGENT_PX = 8;
const MIN_AGENT_PX_BINDS_AT = new Set(["390"]);

/**
 * What `/machine/floor` must measure, per width, in CSS px.
 *
 * These are this probe's own red-first measurements at c5b814570f (clean tree,
 * Chromium, after pageSettled SETTLED, client served from this worktree),
 * restated into the criteria by the spec stage at revision 17. The criteria's
 * earlier 350/1400/590.6/388.2 are WITHDRAWN: 1400 and 350 were the viewport
 * minus `.machine-floor`'s 40px of padding and nothing else, omitting the
 * constant 60px `.app-sidebar` (AppSidebar.css:28), and 388.2 is the host's
 * BORDER-box height while the floor fills its CONTENT box, which the 1px
 * border makes 386.23.
 *
 * WHICH FIELDS ARE PINNED WHERE, AND WHY NOT MORE:
 *
 *   `hostWidth` — pinned at every width. The fix changes no width.
 *   `hostHeight` — pinned ONLY above the 640 breakpoint. Below it, shrinking
 *       the host IS the fix (AC5/D2), so pinning today's 388.2 there would
 *       pin the defect and make the fix fail its own criterion.
 *   `floor` — pinned where a criterion states a box: 1440 by AC3, 390 by AC5
 *       ("the floor's own box is unchanged"). At 320 and 640 no criterion
 *       states one, so the shape clauses (aspect, containment, centre) carry
 *       those widths instead of a number nobody decided.
 *   `maxSlack` — AC5's 24px bar, at the three widths AC5 binds at.
 *
 * Pass `--baseline` to print every row without holding it to any of this.
 */
const EXPECTED_LIVE = {
  // AC5 binds here. Host height is deliberately absent: the fix shrinks it.
  320: { hostWidth: 220, maxSlack: 24 },
  390: { hostWidth: 290, floor: [288.0, 189.3], maxSlack: 24 },
  640: { hostWidth: 540, maxSlack: 24 },
  // Above the breakpoint: AC5's last clause. 46vh of 844 = 388.24, inside
  // clamp(360px, …, 620px), so the host returns to exactly that.
  //
  // Height only, no hostWidth. The `W - 102` relation is derived for W <= 640
  // with no right-edge dock open; at 1440 the host measures 1204, so 136px of
  // utility dock is in the chain at wide viewports and nothing measured tells
  // me which side of 641 it starts. The clamp is viewport-HEIGHT-derived, so
  // this clause is unaffected by that either way — which is why it is the only
  // thing pinned here.
  641: { hostHeight: 388.2 },
  // AC3 — the wide size, unchanged, inside a host measured border-box.
  1440: { hostWidth: 1204, hostHeight: 388.2, floor: [587.6, 386.2] },
};

/** Sub-pixel slack. Chromium reports fractional layout. */
const EPSILON = 1;

/** The retired Hive panel's chain, the three declarations that made it collapse. */
const INDEFINITE_MIN_HEIGHT = 440;

const LIVE = {
  name: "machine-floor",
  path: "/machine/floor",
  host: ".machine-floor__office",
};
const FALLBACK = {
  name: "hive-floor-cases",
  path: "/hive-floor-cases.html",
  host: ".hive-floor-cases__volume",
};

const FLOOR = '[aria-label$="floor simulation"]';
const AGENT = ".hive-css__agent-avatar";

const baselineOnly = process.argv.includes("--baseline");

class Untrustworthy extends Error {}
function untrustworthy(message) {
  throw new Untrustworthy(message);
}

const rows = [];
function emit(row) {
  rows.push(row);
  console.log(JSON.stringify(row));
}

let chromium;
try {
  ({ chromium } = await import("playwright"));
} catch {
  console.error("playwright is not installed. Run: npm install && npx playwright install chromium");
  process.exit(2);
}

// ------------------------------------------------------------------ measuring

/**
 * One page, one set of boxes. Runs in the browser; everything it needs is in
 * the argument, because it is serialised across the bridge.
 */
const MEASURE = ({ hostSel, floorSel, agentSel }) => {
  const box = (el) => {
    if (el === null) return null;
    const r = el.getBoundingClientRect();
    return { x: r.x, y: r.y, width: r.width, height: r.height };
  };
  const host = document.querySelector(hostSel);
  const floor = document.querySelector(floorSel);
  const agents = [...document.querySelectorAll(agentSel)].map(box);
  const hostStyle = host === null ? null : getComputedStyle(host);
  return {
    host: box(host),
    floor: box(floor),
    floorPresent: floor !== null,
    floorLabel: floor === null ? null : floor.getAttribute("aria-label"),
    floorClasses: floor === null ? null : floor.className,
    agents,
    agentCount: agents.length,
    mapAspect: floor === null ? null : getComputedStyle(floor).getPropertyValue("--hive-map-aspect").trim(),
    tile: floor === null ? null : getComputedStyle(floor).getPropertyValue("--hive-tile").trim(),
    // `transition-property: all` is the CSS INITIAL value and means nothing on
    // its own — every element on this page computes it. What AC5 forbids is a
    // height transition that actually runs, so the duration is read alongside
    // it and the two are paired off positionally the way the spec does.
    hostTransition: hostStyle === null ? null : hostStyle.transitionProperty,
    hostTransitionDuration: hostStyle === null ? null : hostStyle.transitionDuration,
    hostAnimation: hostStyle === null ? null : hostStyle.animationName,
    hostHeightDecl: hostStyle === null ? null : hostStyle.height,
  };
};

/**
 * Give the host the retired panel's chain: `flex: 1; min-height: <n>px` with
 * every ancestor's block axis auto. This is what makes `100cqh` resolve to 0.
 */
const MAKE_INDEFINITE = ({ hostSel, minHeight }) => {
  const host = document.querySelector(hostSel);
  if (host === null) return { ok: false, reason: `no ${hostSel} on the page` };
  for (let el = host.parentElement; el !== null; el = el.parentElement) {
    el.style.setProperty("height", "auto", "important");
    el.style.setProperty("min-height", "0", "important");
    el.style.setProperty("max-height", "none", "important");
    el.style.setProperty("flex", "0 0 auto", "important");
  }
  document.documentElement.style.setProperty("height", "auto", "important");
  // The panel's own three declarations, on the size container itself.
  host.style.setProperty("height", "auto", "important");
  host.style.setProperty("flex", "1", "important");
  host.style.setProperty("min-height", `${minHeight}px`, "important");
  // A parent that is not a flex container would make `flex: 1` inert.
  if (host.parentElement !== null) {
    host.parentElement.style.setProperty("display", "flex", "important");
    host.parentElement.style.setProperty("flex-direction", "column", "important");
  }
  return { ok: true };
};

const centreOffset = (floor, host) => ({
  x: Math.abs(floor.x + floor.width / 2 - (host.x + host.width / 2)),
  y: Math.abs(floor.y + floor.height / 2 - (host.y + host.height / 2)),
});

const containedIn = (floor, host) =>
  floor.x >= host.x - EPSILON &&
  floor.y >= host.y - EPSILON &&
  floor.x + floor.width <= host.x + host.width + EPSILON &&
  floor.y + floor.height <= host.y + host.height + EPSILON;

const near = (value, expected, slack = EPSILON) => Math.abs(value - expected) <= slack;

/**
 * AC5's "it never animates that height" (D6), read honestly.
 *
 * `transition-property: all` with `transition-duration: 0s` is the CSS INITIAL
 * value — every element on the page computes it, so flagging the property
 * alone reds a surface that animates nothing. A transition only runs where its
 * paired duration is non-zero, so the two lists are zipped and only a
 * height-affecting entry with a real duration counts.
 */
function animatesHeight(m) {
  if ((m.hostAnimation ?? "none") !== "none") return true;
  const props = (m.hostTransition ?? "").split(",").map((s) => s.trim());
  const durations = (m.hostTransitionDuration ?? "").split(",").map((s) => s.trim());
  return props.some((prop, i) => {
    if (!/^(all|height|block-size|min-height|max-height)$/.test(prop)) return false;
    const duration = durations[i % Math.max(durations.length, 1)] ?? "0s";
    return parseFloat(duration) > 0;
  });
}

const largestAgent = (agents) =>
  agents.reduce((best, a) => Math.max(best, Math.min(a.width, a.height)), 0);

// ------------------------------------------------------------------- the runs

const browser = await chromium.launch();
let exitCode = 0;

async function openPage(context, surface, viewport) {
  const page = await context.newPage();
  await page.setViewportSize({ width: viewport.width, height: viewport.height });
  await page.addInitScript(TRACK_FETCHES);
  await page.goto(`${baseUrl}${surface.path}`, { waitUntil: "domcontentloaded", timeout: settleTimeout });
  // (c) — the aspect comes from a runtime Image load; measure only after the
  // app has stopped fetching and stopped changing the DOM.
  await page.waitForFunction(SETTLED, null, { timeout: settleTimeout });
  return page;
}

/** Does this surface render an agent body at all? (b) */
async function hasAgentBody(context, surface) {
  const page = await openPage(context, surface, VIEWPORTS[1]);
  const m = await page.evaluate(MEASURE, { hostSel: surface.host, floorSel: FLOOR, agentSel: AGENT });
  await page.close();
  if (m.host === null) untrustworthy(`${surface.name}: no ${surface.host} on ${surface.path}`);
  if (!m.floorPresent) untrustworthy(`${surface.name}: no element matching ${FLOOR} on ${surface.path}`);
  return m.agentCount > 0;
}

function checkFloorRow({ arm, surface, viewport, m, expectNonZero, expectLive }) {
  const problems = [];
  if (m.host === null) untrustworthy(`${arm}/${viewport.label}: no ${surface.host}`);
  if (!m.floorPresent) untrustworthy(`${arm}/${viewport.label}: no element matching ${FLOOR}`);

  const { floor, host } = m;
  const aspect = floor.height === 0 ? 0 : floor.width / floor.height;
  const offset = centreOffset(floor, host);
  const contained = containedIn(floor, host);
  const agentPx = largestAgent(m.agents);
  // AC5's "empty host above plus below the floor". Measured against the host's
  // BORDER box, which is what the criterion's own 198.9px figure at 390 is
  // (388.23 - 189.30); the 2px border is inside that number. The visible gap is
  // 2px smaller, and at a 24px bar against ~8-12px of designed slack nothing
  // turns on the difference — but the figure and the bar must mean the same
  // thing, so this stays border-box the way the criterion wrote it.
  const slack = host.height - floor.height;

  if (expectNonZero) {
    // AC1 / AC2 — the box exists at all.
    if (floor.width <= 0 || floor.height <= 0) {
      problems.push(`floor collapsed to ${floor.width} x ${floor.height} inside a host ${host.width} x ${host.height}`);
    } else {
      // AC1 — the letterbox keeps the map's shape.
      if (Math.abs(aspect - MAP_ASPECT) / MAP_ASPECT > ASPECT_TOLERANCE) {
        problems.push(`aspect ${aspect.toFixed(4)} is more than 1% from ${MAP_ASPECT.toFixed(4)}`);
      }
      // AC5 / D3 trap G1 — POSITION, not only size.
      if (offset.x > EPSILON || offset.y > EPSILON) {
        problems.push(`floor centre is ${offset.x.toFixed(1)} x ${offset.y.toFixed(1)} px off the host's`);
      }
      if (!contained) problems.push("floor rect is not contained in its host's rect");
    }
    // AC1 / AC2 — the occupants scale from a box that exists.
    const agentBar = arm === "as-shipped" && MIN_AGENT_PX_BINDS_AT.has(viewport.label) ? MIN_AGENT_PX : 0;
    if (m.agentCount === 0) {
      problems.push("no agent body on this surface");
    } else if (agentPx <= 0) {
      problems.push("every agent body measured 0 px — the sprites collapsed with the floor");
    } else if (agentPx < agentBar) {
      problems.push(`largest agent body is ${agentPx.toFixed(1)} px, under AC1's ${agentBar} px`);
    }
  }

  if (expectLive && !baselineOnly) {
    const want = EXPECTED_LIVE[viewport.label] ?? {};
    // AC3 / AC5 — the floor's own box, where a criterion states one.
    if (want.floor !== undefined && (!near(floor.width, want.floor[0]) || !near(floor.height, want.floor[1]))) {
      problems.push(
        `floor ${floor.width.toFixed(1)} x ${floor.height.toFixed(1)} is not the pre-change ` +
          `${want.floor[0]} x ${want.floor[1]} (+/-${EPSILON}px)`,
      );
    }
    if (want.hostWidth !== undefined && !near(host.width, want.hostWidth)) {
      problems.push(`host is ${host.width.toFixed(1)} px wide, not ${want.hostWidth}`);
    }
    // Pinned only above the breakpoint — below it, shrinking the host is the fix.
    if (want.hostHeight !== undefined && !near(host.height, want.hostHeight)) {
      problems.push(
        `host is ${host.height.toFixed(1)} px tall, not ${want.hostHeight} — above the 640px ` +
          "breakpoint AC5 requires it to keep clamp(360px, 46vh, 620px)",
      );
    }
    // AC5 — below 640 the host hugs its floor, at every width the bar binds at.
    if (want.maxSlack !== undefined && slack > want.maxSlack) {
      problems.push(
        `empty host above+below the floor is ${slack.toFixed(1)} px, over AC5's ${want.maxSlack}`,
      );
    }
    // AC5 / D6 — and it never animates the height it was given.
    if (animatesHeight(m)) {
      problems.push(
        `host animates its height (transition "${m.hostTransition}" / "${m.hostTransitionDuration}", ` +
          `animation "${m.hostAnimation}")`,
      );
    }
  }

  emit({
    arm,
    surface: surface.name,
    viewport: viewport.label,
    host: m.host,
    floor: m.floor,
    aspect: Number(aspect.toFixed(4)),
    mapAspect: m.mapAspect,
    tile: m.tile,
    agentCount: m.agentCount,
    largestAgentPx: Number(agentPx.toFixed(2)),
    centreOffset: { x: Number(offset.x.toFixed(2)), y: Number(offset.y.toFixed(2)) },
    containedInHost: contained,
    letterboxSlackPx: Number(slack.toFixed(2)),
    hostTransitionProperty: m.hostTransition,
    hostTransitionDuration: m.hostTransitionDuration,
    hostAnimationName: m.hostAnimation,
    ok: problems.length === 0,
    problems,
  });
  if (problems.length > 0) exitCode = 1;
}

try {
  const context = await browser.newContext({ deviceScaleFactor: 1 });

  // (b) — which surface can answer AC1's agent-body clause, decided before the
  // measurements and named in every row.
  let surface = LIVE;
  if (!(await hasAgentBody(context, LIVE))) {
    console.log(
      `probe-hive-floor-letterbox: ${LIVE.path} rendered no ${AGENT} ` +
        `(a quiet instance); falling back to ${FALLBACK.path} for the agent-body clause`,
    );
    if (!(await hasAgentBody(context, FALLBACK))) {
      untrustworthy(
        `neither ${LIVE.path} nor ${FALLBACK.path} rendered a single ${AGENT}; AC1's agent-body ` +
          "clause cannot be distinguished from a broken fix, so this run proves nothing",
      );
    }
    surface = FALLBACK;
  }
  console.log(`probe-hive-floor-letterbox: agent bodies measured on ${surface.path}`);

  for (const viewport of VIEWPORTS) {
    // ── Arm 1: the surface as it ships. AC1, AC3, AC5. ──
    {
      const page = await openPage(context, surface, viewport);
      const m = await page.evaluate(MEASURE, { hostSel: surface.host, floorSel: FLOOR, agentSel: AGENT });
      checkFloorRow({
        arm: "as-shipped",
        surface,
        viewport,
        m,
        expectNonZero: true,
        expectLive: surface.name === LIVE.name,
      });
      await page.close();
    }

    // ── Arm 2: the retired panel's indefinite chain. AC2, at its two widths. ──
    if (INDEFINITE_LABELS.has(viewport.label)) {
      const page = await openPage(context, surface, viewport);
      const armed = await page.evaluate(MAKE_INDEFINITE, {
        hostSel: surface.host,
        minHeight: INDEFINITE_MIN_HEIGHT,
      });
      if (!armed.ok) untrustworthy(`indefinite arm at ${viewport.label}: ${armed.reason}`);
      // Let the restyle lay out before reading boxes back.
      await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
      const m = await page.evaluate(MEASURE, { hostSel: surface.host, floorSel: FLOOR, agentSel: AGENT });
      // (a) — did the arm take? The defect's signature is a host that still
      // measures its min-height with nothing in it. A host that collapsed too
      // is a different page, and a 0x0 floor inside it proves nothing.
      if (m.host === null || m.host.height < INDEFINITE_MIN_HEIGHT - EPSILON) {
        untrustworthy(
          `indefinite arm at ${viewport.label}: the host measured ` +
            `${m.host === null ? "nothing" : m.host.height.toFixed(1)} px tall, under the ` +
            `${INDEFINITE_MIN_HEIGHT} px min-height it was given — the arm did not take`,
        );
      }
      checkFloorRow({
        arm: "indefinite-host",
        surface,
        viewport,
        m,
        expectNonZero: true,
        expectLive: false,
      });
      await page.close();
    }
  }
} catch (err) {
  if (err instanceof Untrustworthy) {
    console.error(`probe-hive-floor-letterbox: MEASUREMENT UNTRUSTWORTHY — ${err.message}`);
    exitCode = 2;
  } else {
    console.error(`probe-hive-floor-letterbox: ${err?.stack ?? err}`);
    exitCode = 2;
  }
} finally {
  await browser.close();
}

const failed = rows.filter((r) => !r.ok);
if (exitCode === 2) {
  console.error("probe-hive-floor-letterbox: no verdict — see the line above");
} else if (failed.length > 0) {
  console.error(
    `probe-hive-floor-letterbox: ${failed.length} of ${rows.length} rows disagreed:\n` +
      failed.map((r) => `  ${r.arm}/${r.viewport}: ${r.problems.join("; ")}`).join("\n"),
  );
} else {
  console.log(`probe-hive-floor-letterbox: all ${rows.length} rows agreed`);
}
process.exit(exitCode);
