/**
 * lg-carry-product-2926 — the `·` separator family is painted with a TEXT
 * token, and no site under `client/src` paints text with `var(--bd2)`.
 *
 * `--bd2` (#35455c) is a border token. Painted as text on the lane surfaces it
 * measures 1.7:1 against the 4.5:1 body text needs, which is how a glyph whose
 * only job is to separate became invisible between a ticket's code and its
 * title. The defect is a CSS value, so the prevention test is a file-reading
 * jest test rather than a render.
 *
 * Three traps this file is shaped around, all of them ways a green run can
 * mean nothing:
 *
 *  1. `cssRules` is a regex scan, not a parser. A rule it cannot see is simply
 *     ABSENT, and "no rule violated the ratio" is what an empty list looks
 *     like. Every ratio assertion here is preceded by an exact match-count
 *     assertion, so a rule that moved, was renamed, or was deleted fails loudly
 *     instead of passing silently.
 *  2. A census that scanned nothing reads as a clean census. The corpus is
 *     asserted non-empty — files scanned, and `var(--bd2)` seen at all — before
 *     zero violations is asserted to mean anything.
 *  3. A ratio assertion alone does not pin the token. `--txl` clears 4.5:1 on
 *     `--bg3` by 0.05 and `--tx` clears it everywhere, so a ratio-only test
 *     passes against two tokens the ui-design stage rejected. The declared
 *     value is asserted to be `var(--txm)` exactly.
 *
 * `client/src/test/contrast.ts` is imported and deliberately NOT edited: it
 * already exports everything needed, and any edit under `client/src/test/`
 * widens pre-push to the whole jest suite.
 */

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";

import { CONTRAST_MIN } from "../usabilityCheck";
import { COMMENT, channels, contrast, cssRules, resolveValue, token } from "../../test/contrast";

/** `client/src`, the whole corpus the census speaks for. */
const SRC = join(__dirname, "..", "..");

const PARALLEL_QUEUE_CSS = join(SRC, "components", "ParallelQueueVisualization.css");
const PRIMITIVE_CARD_CSS = join(SRC, "components", "chat", "primitives", "PrimitiveCard.css");
const TICKET_TREE_TSX = join(SRC, "components", "TicketTree.tsx");
const QUEUE_RUNNING_SLOT_TSX = join(SRC, "components", "QueueRunningSlot.tsx");

const read = (path: string): string => readFileSync(path, "utf8");

/**
 * The three surfaces `.queue-hierarchy-sep` actually renders on.
 *
 * Not `--bg2` alone, which is what the original report measured: `.queue-slot`
 * is `--bg1` (CSS:399), `.queue-slot--busy` is `--bg2` (CSS:410), and
 * `.queue-lane-item` is `--bg3` (CSS:203, reached via CSS:570). A test that
 * asserted only the measured cell would pass for a token that fails on the
 * other two.
 */
const SURFACES = ["bg1", "bg2", "bg3"] as const;

/**
 * The token the ui-design stage settled on, measured over `index.css` `:root`
 * at 8.32 / 7.58 / 6.61 on `--bg1` / `--bg2` / `--bg3`.
 */
const SEPARATOR_TOKEN = "var(--txm)";

/** The border token that must no longer paint any text. */
const BORDER_TOKEN = "var(--bd2)";

/**
 * Every declaration body of the rules whose selector is exactly `selector`.
 *
 * `cssRules` answers "what colour does this rule declare"; this answers "what
 * else does it declare", which is what AC1's "that single declaration is the
 * rule's only change" needs. Comments are stripped first, for the reason
 * `COMMENT` gives.
 */
function ruleBodies(css: string, selector: string): string[] {
  const out: string[] = [];
  const block = /([^{}@]+?)\s*\{([^{}]*)\}/g;
  const stripped = css.replace(COMMENT, "");
  let match: RegExpExecArray | null;
  while ((match = block.exec(stripped)) !== null) {
    if (match[1].trim() === selector) out.push(match[2]);
  }
  return out;
}

/** A rule body as its list of `prop: value` declarations, in source order. */
function declarations(body: string): string[] {
  return body
    .split(";")
    .map((part) => part.trim().replace(/\s+/g, " "))
    .filter((part) => part !== "");
}

/**
 * Assert a declared colour clears `CONTRAST_MIN` on all three surfaces.
 *
 * The floor comes from `usabilityCheck.ts` rather than from a literal here, so
 * this test and the running check cannot sit on either side of two numbers
 * that drift apart — and the literal is pinned beside it, so lowering the
 * constant cannot quietly relax this file.
 */
function expectReadableOnEverySurface(label: string, value: string): void {
  expect(CONTRAST_MIN).toBe(4.5);
  const measured = SURFACES.map((surface) => ({
    where: `${label} on --${surface}`,
    ratio: contrast(resolveValue(value, surface), channels(token(surface))),
  }));

  // Reported as a list so a failure names WHICH surface fell short, rather
  // than three near-identical one-line failures.
  expect(measured.filter((m) => m.ratio < CONTRAST_MIN)).toEqual([]);
}

describe("AC1/AC3 — .queue-hierarchy-sep is painted with a text token", () => {
  const css = read(PARALLEL_QUEUE_CSS);

  it("the rule exists exactly once, before anything is asserted about its ratio", () => {
    /* The regex-scan trap. `cssRules` reports a rule it cannot see as absent,
     * and an absent rule contributes no failing ratio — so a renamed, moved or
     * deleted rule would pass every assertion below this one. */
    expect(cssRules(css, /^\.queue-hierarchy-sep$/)).toHaveLength(1);
  });

  it("declares color: var(--txm)", () => {
    /* The token, not just a passing ratio. `--txl` measures 4.55:1 on `--bg3`
     * and `--tx` measures 12.36:1 — both clear the floor, and both were
     * rejected by the ui-design stage. A ratio-only assertion passes against
     * either of them. */
    const [rule] = cssRules(css, /^\.queue-hierarchy-sep$/);

    expect(rule.color).toBe(SEPARATOR_TOKEN);
  });

  it("measures at or above 4.5:1 on --bg1, --bg2 and --bg3", () => {
    const [rule] = cssRules(css, /^\.queue-hierarchy-sep$/);
    expect(rule.color).not.toBeNull();

    expectReadableOnEverySurface(".queue-hierarchy-sep", rule.color!);
  });

  it("the colour is the rule's only declaration", () => {
    /* AC1: a value change, not a restyle. Kills the mutant that reaches the
     * ratio by adding `opacity`, a `background`, or a second colour property
     * beside the one under test. */
    const bodies = ruleBodies(css, ".queue-hierarchy-sep");
    expect(bodies).toHaveLength(1);

    expect(declarations(bodies[0])).toEqual([`color: ${SEPARATOR_TOKEN}`]);
  });
});

describe("AC2/AC4 — the four sibling separators take the same token", () => {
  const primitiveCard = read(PRIMITIVE_CARD_CSS);
  const ticketTree = read(TICKET_TREE_TSX);

  /**
   * The two `.lg-primitive-*` rules, anchored exactly.
   *
   * `.lg-primitive-ticket-sep` unanchored also matches
   * `.lg-primitive-ticket-title-sep`, which would let one fixed rule stand in
   * for both and leave the other at `--bd2`.
   */
  const CSS_SIBLINGS: [string, RegExp][] = [
    [".lg-primitive-ticket-title-sep", /^\.lg-primitive-ticket-title-sep$/],
    [".lg-primitive-ticket-sep", /^\.lg-primitive-ticket-sep$/],
  ];
  /* Named one per selector rather than driven by `it.each` over the pair
   * above. An `it.each` row's name is only the expanded title in jest's
   * report; it never appears verbatim in this file, so it cannot be cited as
   * an acceptance criterion's proof. `named_test_exists`
   * (services/named_tests.py) greps this file for the literal name and runs
   * before the rerun, so a generated name fails there and never reaches
   * criterion-jest.cjs, which wants the expanded one. There is no single name
   * that satisfies both — only a literal `it()` title does. */
  const [[TITLE_SEP_LABEL, TITLE_SEP], [TICKET_SEP_LABEL, TICKET_SEP]] = CSS_SIBLINGS;

  it(".lg-primitive-ticket-title-sep exists exactly once", () => {
    expect(cssRules(primitiveCard, TITLE_SEP)).toHaveLength(1);
  });

  it(".lg-primitive-ticket-title-sep declares color: var(--txm) and clears 4.5:1", () => {
    const matches = cssRules(primitiveCard, TITLE_SEP);
    expect(matches).toHaveLength(1);

    expect(matches[0].color).toBe(SEPARATOR_TOKEN);
    expectReadableOnEverySurface(TITLE_SEP_LABEL, matches[0].color!);
  });

  it(".lg-primitive-ticket-sep exists exactly once", () => {
    expect(cssRules(primitiveCard, TICKET_SEP)).toHaveLength(1);
  });

  it(".lg-primitive-ticket-sep declares color: var(--txm) and clears 4.5:1", () => {
    const matches = cssRules(primitiveCard, TICKET_SEP);
    expect(matches).toHaveLength(1);

    expect(matches[0].color).toBe(SEPARATOR_TOKEN);
    expectReadableOnEverySurface(TICKET_SEP_LABEL, matches[0].color!);
  });

  /**
   * The two inline separator spans in `TicketTree.tsx` — one before
   * `WaitingOnLinks`, one before the workspace slug.
   *
   * Matched on the whole span including its `·` text node, so a span that
   * stopped being a separator stops being counted rather than silently
   * matching some other inline colour.
   */
  const INLINE_SEPARATOR =
    /<span\s+style=\{\{\s*color:\s*"(var\(--[a-z0-9-]+\))"\s*\}\}\s*>\s*·\s*<\/span>/g;

  it("TicketTree.tsx carries exactly two inline separator spans", () => {
    /* Match count first, for the same reason the CSS rules assert it: zero
     * matches produce zero failing ratios. */
    expect(Array.from(ticketTree.matchAll(INLINE_SEPARATOR))).toHaveLength(2);
  });

  it("both inline separator spans use var(--txm) and clear 4.5:1", () => {
    const values = Array.from(ticketTree.matchAll(INLINE_SEPARATOR), (m) => m[1]);
    expect(values).toHaveLength(2);

    expect(values).toEqual([SEPARATOR_TOKEN, SEPARATOR_TOKEN]);
    values.forEach((value, index) =>
      expectReadableOnEverySurface(`TicketTree inline separator #${index + 1}`, value),
    );
  });
});

describe("AC8 — the --txl middot beside it is unchanged", () => {
  it("keeps content '· ' and color: var(--txl)", () => {
    /* Out of scope, and "out of scope" is only true if something says so. It
     * renders only inside `.queue-slot` (`--bg1`, 5.74:1), clears the floor on
     * its one surface, and a change to it is a change nobody asked for. */
    const bodies = ruleBodies(
      read(PARALLEL_QUEUE_CSS),
      ".queue-lane-item-timing > span + span::before",
    );
    expect(bodies).toHaveLength(1);

    expect(declarations(bodies[0])).toEqual(["content: '· '", "color: var(--txl)"]);
  });
});

describe("AC7 — the markup is untouched", () => {
  const slot = read(QUEUE_RUNNING_SLOT_TSX);

  it("renders the separator as ' · ' with its surrounding spaces", () => {
    /* Those two spaces are the ONLY whitespace between the code and the title
     * in the accessible name. Trimming them reads as
     * `lg-carry-product-2926The queue hierarchy…`. */
    expect(slot).toContain('<span className="queue-hierarchy-sep"> · </span>');
  });

  it("gives the separator no aria-hidden and adds no element", () => {
    /* Hiding the glyph is the other tempting fix, and it costs the accessible
     * name the space it is standing in for. */
    expect(slot).not.toMatch(/queue-hierarchy-sep[^>]*aria-hidden/);
    expect(slot.match(/queue-hierarchy-sep/g) ?? []).toHaveLength(1);
  });

  it("keeps the overflow menu's Go to ticket and Go to running child", () => {
    expect(slot).toContain("navigateToTicket");
    expect(slot).toContain("Go to ticket");
    expect(slot).toContain("Go to running child");
  });
});

/**
 * AC5 — the census.
 *
 * A one-line value change at five enumerated sites is the fix; this is what
 * stops a sixth from being written next week. It is derived from the
 * CAPABILITY ("this code paints text with `--bd2`") rather than from the list
 * of known sites, which is why it is a tree walk and not five assertions.
 */
describe("AC5 — no site under client/src paints text with var(--bd2)", () => {
  /** A CSS `color:` declaration, never `border-color` / `scrollbar-color` / … */
  const CSS_TEXT_BD2 = /(^|[;{\s])color\s*:\s*var\(--bd2\)/g;
  /** A JSX inline-style `color` value, never `borderColor` / `colour` / `stroke`. */
  const TSX_TEXT_BD2 = /(^|[^-\w])color\s*:\s*"var\(--bd2\)"/g;

  interface Offence {
    file: string;
    line: number;
    text: string;
  }

  function walk(dir: string, out: string[] = []): string[] {
    for (const entry of readdirSync(dir)) {
      const path = join(dir, entry);
      if (statSync(path).isDirectory()) walk(path, out);
      else if (/\.(css|tsx?)$/.test(entry)) out.push(path);
    }
    return out;
  }

  const lineOf = (text: string, index: number): number =>
    text.slice(0, index).split("\n").length;

  const files = walk(SRC);
  const sources = new Map(files.map((path) => [path, read(path)]));

  const offences: Offence[] = [];
  let bd2Seen = 0;
  for (const [path, raw] of sources) {
    bd2Seen += (raw.match(/var\(--bd2\)/g) ?? []).length;
    const source = raw.replace(COMMENT, (block) => block.replace(/[^\n]/g, " "));
    const pattern = path.endsWith(".css") ? CSS_TEXT_BD2 : TSX_TEXT_BD2;
    for (const match of source.matchAll(pattern)) {
      const line = lineOf(source, match.index!);
      offences.push({
        file: relative(SRC, path).split(sep).join("/"),
        line,
        text: (raw.split("\n")[line - 1] ?? "").trim(),
      });
    }
  }

  it("scanned a non-empty corpus", () => {
    /* A scan that matched nothing produces zero violations, which is exactly
     * what a clean census looks like. This is the assertion that tells the two
     * apart, and it comes first. */
    expect(files.length).toBeGreaterThan(0);
    expect(bd2Seen).toBeGreaterThan(0);
  });

  it("read the files the five known sites live in", () => {
    /* Corpus non-emptiness is necessary, not sufficient: a walk that found 400
     * files and missed `components/` would still pass the count. */
    for (const path of [PARALLEL_QUEUE_CSS, PRIMITIVE_CARD_CSS, TICKET_TREE_TSX]) {
      expect(sources.has(path)).toBe(true);
    }
  });

  it("the detectors actually fire, and are blind to the border-family uses", () => {
    /* Mock honesty, on a detector with no mock to be honest about: a regex
     * that matches nothing passes the census trivially. Both arms are exercised
     * against the real shapes they must and must not see, so the zero below is
     * a measured zero rather than a broken one. */
    const hits = (pattern: RegExp, text: string): number =>
      Array.from(text.matchAll(pattern)).length;

    /* Every fixture interpolates `BORDER_TOKEN` rather than spelling the token
     * out. A literal here would be a real offence in a real file under
     * `client/src` — this file — and the census would flag its own fixtures,
     * which is the kind of self-exemption that turns into a carve-out. */
    const t = BORDER_TOKEN;

    expect(hits(CSS_TEXT_BD2, `  color: ${t};`)).toBe(1);
    expect(hits(CSS_TEXT_BD2, `.x { color: ${t}; }`)).toBe(1);
    expect(hits(CSS_TEXT_BD2, `  border-color: ${t};`)).toBe(0);
    expect(hits(CSS_TEXT_BD2, `  border-left-color: ${t};`)).toBe(0);
    expect(hits(CSS_TEXT_BD2, `  background-color: ${t};`)).toBe(0);
    expect(hits(CSS_TEXT_BD2, `  scrollbar-color: ${t} transparent;`)).toBe(0);

    expect(hits(TSX_TEXT_BD2, `style={{ color: "${t}" }}`)).toBe(1);
    expect(hits(TSX_TEXT_BD2, `{ borderColor: "${t}" }`)).toBe(0);
    expect(hits(TSX_TEXT_BD2, `{ backgroundColor: "${t}" }`)).toBe(0);
    expect(hits(TSX_TEXT_BD2, `{ colour: "${t}", label: "Related" }`)).toBe(0);
    expect(hits(TSX_TEXT_BD2, `stroke="${t}"`)).toBe(0);
  });

  it("the non-text uses are in the corpus and are not flagged", () => {
    /* A border token on a border-family surface is what `--bd2` is FOR. These
     * are named one by one so "the census flagged nothing" cannot be achieved
     * by a census that skipped the files they live in. */
    const nonText: [string, string][] = [
      ["components/AppSidebar.css", `scrollbar-color: ${BORDER_TOKEN} transparent;`],
      [
        "components/chat/primitives/PrimitiveCard.css",
        `scrollbar-color: ${BORDER_TOKEN} transparent;`,
      ],
      ["components/PrioBars.tsx", `"${BORDER_TOKEN}"`],
      ["components/chat/primitives/TicketCardMeta.tsx", `"${BORDER_TOKEN}"`],
      ["components/knowledge/MemoryMap.tsx", `colour: "${BORDER_TOKEN}"`],
    ];
    /* Asserted per LINE, not per file: `PrimitiveCard.css` carries both a
     * scrollbar thumb and two of the five separators, so "this file has no
     * offences" would be the wrong claim about it in either direction. */
    for (const [file, snippet] of nonText) {
      const lines = read(join(SRC, file))
        .split("\n")
        .flatMap((text, index) => (text.includes(snippet) ? [index + 1] : []));
      expect(lines.length).toBeGreaterThan(0);

      expect(offences.filter((o) => o.file === file && lines.includes(o.line))).toEqual([]);
    }

    const borderUses = Array.from(sources.values()).join("\n").match(/-color:\s*var\(--bd2\)/g);
    expect((borderUses ?? []).length).toBeGreaterThan(0);
  });

  it("flags no site, naming each offender by file and line if it does", () => {
    const named = offences.map((o) => `${o.file}:${o.line} — ${o.text}`);

    expect(named).toEqual([]);
  });

  it("no .tsx or .ts file carries an inline color of var(--bd2)", () => {
    /* Stated separately from the combined census so a CSS-only fix cannot
     * satisfy it: the two inline spans in `TicketTree.tsx` are half of AC2. */
    const inline = offences.filter((o) => !o.file.endsWith(".css"));

    expect(inline.map((o) => `${o.file}:${o.line}`)).toEqual([]);
  });

  it(`${BORDER_TOKEN} is still a declared token, so the census is about use, not deletion`, () => {
    /* Deleting the token would also empty the census, and would be a different
     * change entirely. */
    expect(token("bd2")).toMatch(/^#[0-9a-f]{6}$/i);
  });
});
