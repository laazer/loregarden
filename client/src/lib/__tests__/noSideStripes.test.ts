/**
 * No coloured side-stripes on cards, callouts, rows or toasts.
 *
 * A thick left edge in a status colour was this client's default way to say
 * "this card has a tone": toasts, timeline callouts, machine attention, the
 * inbox, studio stage cards, calendar items, memory notes, the ticket header's
 * attention rows and merge-queue line. It says what a label or the bud already
 * says, louder, and it reads as generated UI. The replacement is the bud
 * (`.bud` in index.css: the timeline's dot, in the card's `--bud` tone) or a
 * tinted tag on a label the card already has.
 *
 * The rule, over every stylesheet and every inline style under `client/src`:
 * no left border (or inline-start border) 2px or wider, no left-border colour
 * override, and no left inset shadow 2px or wider. A rail that is a convention
 * rather than a status stripe is listed below with its reason.
 *
 * Shaped against the two ways a scan passes by seeing nothing: the corpus is
 * asserted non-empty, and every allowlisted rule must still be found, so a
 * renamed selector fails here instead of leaving a stale exemption behind.
 */

import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";

const SRC = join(__dirname, "..", "..");
const COMMENT = /\/\*[\s\S]*?\*\//g;

/** `file|selector` → why that rail is not a status stripe. */
const ALLOWED: Record<string, string> = {
  "index.css|.diff-line.add": "a diff gutter: the add/remove rail is the diff convention",
  "index.css|.diff-line.del": "a diff gutter: the add/remove rail is the diff convention",
  "index.css|.markdown-preview blockquote": "a quotation rail in rendered markdown",
  "index.css|.import-preview-disclosure": "a CSS triangle (border trick), not a rail",
  "components/LogsPanel.css|.log-line__md blockquote": "a quotation rail in rendered markdown",
  "components/ticket/TicketFailurePanel.css|.tf-lines li":
    "a log gutter: marks the failing line inside a code listing (transparent at rest)",
  "components/ticket/TicketFailurePanel.css|.tf-lines li.is-error":
    "a log gutter: marks the failing line inside a code listing",
  "components/initiatives/plan/InitiativePlan.css|.plan-gantt-swatch":
    "a chart legend swatch drawn like the bar it names",
  "components/initiatives/plan/InitiativePlan.css|.plan-gantt-grid > .plan-gantt-today":
    "the chart's today line, a zero-width rule",
  "components/initiatives/plan/InitiativePlan.css|.plan-gantt-bar": "a Gantt bar's start edge, data not status",
  "components/InlineCodeDiffReview.css|.inline-code-diff-thread": "a neutral thread rail under a diff line",
  "components/InlineCodeDiffReview.css|.inline-code-diff-line-group.has-comments .inline-code-diff-line":
    "a diff gutter: marks the lines a review comment hangs on",
  "components/BranchTriagePanel.css|.branch-triage-table tr.is-selected td:first-child":
    "the selected table row, a selection marker",
  "components/initiatives/Initiatives.css|.initiative-table tr.is-open td:first-child":
    "the open table row, a selection marker",
  "App.css|&::before": "a CSS triangle (border trick) on the resizer, not a rail",
  "components/memory/ReferenceLibrary.css|.rl-passes": "a neutral nesting rail",
  "components/chat/DockHandoffs.css|.dock-handoff-detail": "a neutral nesting rail",
  "components/chat/primitives/PrimitiveCard.css|.lg-primitive-kanban-tree--nested": "a neutral tree rail",
  "components/chat/primitives/PrimitiveCard.css|.lg-primitive-ticket-list--v6 .tree-children":
    "a neutral tree rail",
  "components/chat/primitives/PrimitiveCard.css|.lg-primitive-qa-answer": "a neutral quotation rail",
  "components/chat/primitives/PrimitiveCard.css|.lg-primitive-qa-reply": "a neutral quotation rail",
  "components/chat/primitives/PrimitiveCard.css|.lg-btw-question": "a neutral quotation rail",
  "components/chat/primitives/ThinkingPrimitive.css|.lg-thinking-line-body": "a neutral quotation rail",
};

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (name === "__tests__" || name === "node_modules" || name === "test") continue;
    if (statSync(path).isDirectory()) walk(path, out);
    else if (/\.(css|tsx)$/.test(name)) out.push(path);
  }
  return out;
}

const px = (value: string): number => Number(/(-?[\d.]+)px/.exec(value)?.[1] ?? 0);

/** Why a declaration is a side stripe, or null when it is not one. */
function stripe(property: string, value: string): string | null {
  if (/^border-(left|inline-start)$/.test(property) && !/\b(none|0)\b/.test(value.split(/\s+/)[0]) && px(value) >= 2) {
    return `${property}: ${value}`;
  }
  if (/^border-(left|inline-start)-width$/.test(property) && px(value) >= 2) return `${property}: ${value}`;
  if (/^border-(left|inline-start)-color$/.test(property)) return `${property}: ${value}`;
  if (property === "box-shadow") {
    const inset = /inset\s+(-?[\d.]+)px\s+0(?:px)?\s+0/.exec(value);
    if (inset && Number(inset[1]) >= 2) return `${property}: ${value}`;
  }
  return null;
}

interface Hit {
  key: string;
  why: string;
}

function cssHits(file: string, css: string): Hit[] {
  const hits: Hit[] = [];
  const block = /([^{}@]+?)\s*\{([^{}]*)\}/g;
  let match: RegExpExecArray | null;
  const stripped = css.replace(COMMENT, "");
  while ((match = block.exec(stripped)) !== null) {
    const selector = match[1].trim().replace(/\s+/g, " ");
    for (const decl of match[2].split(";")) {
      const at = decl.indexOf(":");
      if (at < 0) continue;
      const why = stripe(decl.slice(0, at).trim(), decl.slice(at + 1).trim());
      if (why) hits.push({ key: `${file}|${selector}`, why });
    }
  }
  return hits;
}

function tsxHits(file: string, source: string): Hit[] {
  const hits: Hit[] = [];
  const inline = /\bborder(?:Left|InlineStart)(Color|Width)?\s*:\s*([^,}\n]+)/g;
  let match: RegExpExecArray | null;
  while ((match = inline.exec(source)) !== null) {
    const [, part, value] = match;
    if (part === "Color" || px(value) >= 2 || part === undefined) {
      hits.push({ key: `${file}|inline style`, why: match[0].trim() });
    }
  }
  return hits;
}

const files = walk(SRC);
const all: Hit[] = files.flatMap((path) => {
  const file = relative(SRC, path).split(sep).join("/");
  const text = readFileSync(path, "utf8");
  return path.endsWith(".css") ? cssHits(file, text) : tsxHits(file, text);
});

describe("no coloured side-stripes", () => {
  it("scanned the whole client, stylesheets and components both", () => {
    expect(files.filter((f) => f.endsWith(".css")).length).toBeGreaterThan(50);
    expect(files.filter((f) => f.endsWith(".tsx")).length).toBeGreaterThan(200);
  });

  it("finds no side-stripe outside the listed conventions", () => {
    const offenders = all.filter((hit) => !(hit.key in ALLOWED)).map((hit) => `${hit.key} — ${hit.why}`);
    expect(offenders).toEqual([]);
  });

  it("still finds every listed convention, so no exemption outlives its rule", () => {
    const seen = new Set(all.map((hit) => hit.key));
    expect(Object.keys(ALLOWED).filter((key) => !seen.has(key))).toEqual([]);
  });

  it("would catch a stripe in each form the rule names", () => {
    expect(cssHits("x.css", ".card { border-left: 3px solid var(--red); }")).toHaveLength(1);
    expect(cssHits("x.css", ".card { border-left-color: var(--amb); }")).toHaveLength(1);
    expect(cssHits("x.css", ".card { border-left-width: 3px; }")).toHaveLength(1);
    expect(cssHits("x.css", ".card { box-shadow: inset 3px 0 0 var(--blue); }")).toHaveLength(1);
    expect(cssHits("x.css", ".card { border-left: 1px solid var(--bd); }")).toHaveLength(0);
    expect(tsxHits("x.tsx", "style={{ borderLeftColor: tone }}")).toHaveLength(1);
    expect(tsxHits("x.tsx", "style={{ borderLeft: `2px solid ${c}` }}")).toHaveLength(1);
  });
});
