/**
 * The width constraint on the import batch-defaults and per-card selects —
 * lg-carry-product-3310, criteria R2, R3, R4, R5, R6, R8.
 *
 * `.filter-select` (index.css:2975) sets no `min-width`, so a flex item's
 * `min-width: auto` resolves to a non-wrapping `<select>`'s min-content, which
 * in Chromium and WebKit is its widest `<option>`. With 2,313 full-title parent
 * options that measures 1,427 CSS px inside a 366px panel.
 *
 * jsdom loads none of the app's CSS and lays nothing out, so a computed-style
 * or `getBoundingClientRect` assertion here could only ever report 0px. The
 * stylesheet itself is therefore the subject under test, the way
 * `formControlBaseline.test.ts` tests the element-level baseline, and the
 * rendered boxes are measured in a browser by
 * `client/scripts/probe-import-confirm-overflow.mjs`. Neither file is
 * sufficient alone: this one cannot see a box, and the probe cannot see which
 * rule produced it.
 *
 * The scope of the selector is the load-bearing half. `.import-quick-create`
 * is a direct child of BOTH constrained rows (ImportBatchDefaults.tsx:94 and
 * :200 via `{quickCreates}`, ImportTicketPreviewCard.tsx:221 and :255) and
 * renders `<Input className="btn-secondary filter-select">`
 * (ImportQuickCreate.tsx:54), so a descendant `.filter-select` selector lands
 * an end-ellipsis and a 120px floor on the `New milestone title` TEXT INPUT —
 * hiding the tail of a title the operator just typed. That regression appears
 * only after `+ Milestone` is clicked, which is why no arrival-time
 * measurement found it. The `matches()` block below is the assertion that
 * actually kills it: it asks the platform's own selector engine which of the
 * modal's seven `.filter-select` controls the shipped selector reaches, rather
 * than reading the selector's text and believing it.
 */

import fs from "fs";
import path from "path";

const INDEX_CSS = path.resolve(__dirname, "../../index.css");

/** The two rows the constraint is scoped to. Verified to appear nowhere else in `client/src`. */
const ROW_CLASSES = ["import-bulk-milestone-row", "import-preview-control-row"];

/** index.css with comments removed. */
function stylesheet(): string {
  // Comments FIRST, and before any selector is matched: the neighbouring
  // `.import-quick-create` rule (index.css:3374) quotes its own selector inside
  // its comment, and the comment on this rule will quote this one. A match that
  // landed in either would vouch for prose rather than CSS.
  return fs.readFileSync(INDEX_CSS, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
}

interface Rule {
  selector: string;
  body: string;
  /** Offset of the rule's selector in the comment-stripped stylesheet, for ordering. */
  at: number;
}

/**
 * Every top-level rule in the stylesheet, as `{selector, body}`.
 *
 * Scanned rather than regexed per rule so a declaration block is read whole: a
 * `/\.foo\s*\{([^}]*)\}/` match silently stops at the first `}` and would read
 * a nested at-rule's inner block as the whole body.
 */
function rules(css: string): Rule[] {
  const found: Rule[] = [];
  let depth = 0;
  let start = 0;
  let open = -1;
  for (let i = 0; i < css.length; i += 1) {
    const ch = css[i];
    if (ch === "{") {
      if (depth === 0) open = i;
      depth += 1;
    } else if (ch === "}") {
      depth -= 1;
      if (depth === 0 && open > -1) {
        const selector = css.slice(start, open).trim();
        // Skip at-rule preludes (`@media …`, `@keyframes …`); their inner rules
        // are not top-level and this constraint is not inside one.
        if (selector && !selector.startsWith("@")) {
          found.push({ selector, body: css.slice(open + 1, i), at: start });
        }
        start = i + 1;
        open = -1;
      }
    }
  }
  return found;
}

/** Every rule whose selector names either constrained row. */
function rowScopedRules(): Rule[] {
  return rules(stylesheet()).filter((rule) =>
    ROW_CLASSES.some((row) => rule.selector.includes(row)),
  );
}

/**
 * The rule under test: the one scoped to the rows that also constrains a
 * `.filter-select`. A rule naming only the row itself (`.import-bulk-milestone-row
 * { display: flex }`) is not it.
 */
function constraintRule(): Rule | null {
  const candidates = rowScopedRules().filter((rule) => rule.selector.includes("filter-select"));
  return candidates.length === 1 ? (candidates[0] as Rule) : null;
}

/** Declared value of one property in a block, or null. Longhand only; no shorthand expansion. */
function declared(body: string, property: string): string | null {
  const match = body.match(new RegExp(`(?:^|;)\\s*${property}\\s*:\\s*([^;]+)`, "i"));
  return match ? (match[1] as string).trim() : null;
}

describe("the import row width constraint exists and is scoped to those two rows", () => {
  it("states exactly one rule constraining a .filter-select inside the two import rows", () => {
    // Exactly one: two rules would mean the constraint is split across boxes,
    // and `ts_text_overflow_check.cjs` reads the trio per block — an ellipsis
    // in one block with `overflow: hidden` in another is a dead ellipsis to it.
    const candidates = rowScopedRules().filter((rule) => rule.selector.includes("filter-select"));
    expect(candidates).toHaveLength(1);
  });

  it("is placed after the two row rules it narrows, so it reads in cascade order", () => {
    // R4's "after :3367" without pinning a line number: the constraint must
    // come after `.import-preview-control-row`'s own block, which is where a
    // reader looking for it will be.
    const css = stylesheet();
    const rule = constraintRule() as Rule;
    const rowRules = rules(css).filter((candidate) =>
      ROW_CLASSES.some((row) => candidate.selector.trim() === `.${row}`),
    );
    expect(rowRules).toHaveLength(2);
    for (const rowRule of rowRules) expect(rule.at).toBeGreaterThan(rowRule.at);

    // test-break — "after the two row rules" alone is satisfied by a rule
    // appended to the end of a 5,000-line stylesheet, which reads nowhere near
    // the rows it narrows. R4 places it after :3367, so it must also come
    // BEFORE `.import-quick-create`'s own floor at :3374 — the idiom it borrows
    // and the rule immediately following.
    const quickCreate = rules(stylesheet()).find(
      (candidate) => candidate.selector.trim() === ".import-quick-create",
    ) as Rule;
    expect(rule.at).toBeLessThan(quickCreate.at);
  });

  it("names both rows, so the per-card selects are constrained too", () => {
    const selector = (constraintRule() as Rule).selector;
    for (const row of ROW_CLASSES) expect(selector).toContain(`.${row}`);
  });

  it("is element-qualified on select in every compound, never a bare .filter-select", () => {
    // The text half of the scope check. The behavioural half is the matches()
    // block below; this one states the shape R4 requires so a failure names it.
    const selector = (constraintRule() as Rule).selector;
    for (const compound of selector.split(",")) {
      expect({ compound: compound.trim(), qualified: /select\.filter-select/.test(compound) }).toEqual({
        compound: compound.trim(),
        qualified: true,
      });
    }
    // `.import-bulk-milestone-row .filter-select` — the selector both the plan
    // and the ui-design stage specified — must not survive anywhere in it.
    expect(selector).not.toMatch(/(?<![a-z])\.filter-select/);
  });
});

describe("what the shipped selector actually reaches, asked of the selector engine", () => {
  /**
   * Every `.filter-select` control this modal renders, built to the real
   * nesting (`grep -rn "btn-secondary filter-select" client/src/components/Import*.tsx`
   * this run: nine call sites, instantiated here as the twelve controls one
   * card's worth of the confirm step actually contains).
   *
   * SIX must be constrained and SIX must never be. R4 settles the count at six
   * rather than the four the ticket measured: `CapabilityQuickCreate` and
   * `FeatureQuickCreate` each render a second `<Select>` into
   * `ImportQuickCreate`'s `extra` slot (ImportParentQuickCreates.tsx:47, :98),
   * and they are in scope deliberately.
   *
   * The six negatives are every control the operator TYPES into, and they are
   * the reason the selector is element-qualified rather than scoped alone: the
   * quick-create title input IS a descendant of both constrained rows. Note
   * `.import-quick-create` sits in the per-card MILESTONE row too
   * (ImportTicketPreviewCard.tsx:238 `+ Milestone`), not only the parent row —
   * a fixture that modelled it in one row alone would vouch for the qualifier
   * with half the trap.
   */
  function modalSubtree(): HTMLElement {
    const root = document.createElement("div");
    root.className = "modal-panel import-confirm-modal";
    root.innerHTML = `
      <div class="modal-body">
        <div class="modal-field">
          <div class="import-bulk-milestone-row">
            <select id="batch-milestone" class="btn-secondary filter-select"></select>
            <button class="btn-secondary btn-compact">Apply to all</button>
            <div class="import-quick-create">
              <div class="import-quick-create-row">
                <input id="quick-milestone-title" class="btn-secondary filter-select" />
              </div>
            </div>
          </div>
        </div>
        <div class="modal-field">
          <div class="import-bulk-milestone-row">
            <select id="batch-parent" class="btn-secondary filter-select"></select>
            <div class="import-quick-create">
              <div class="import-quick-create-row">
                <input id="quick-feature-title" class="btn-secondary filter-select" />
              </div>
              <div style="margin-top: 6px">
                <select id="quick-under-milestone" class="btn-secondary filter-select" style="width: 100%"></select>
              </div>
            </div>
          </div>
        </div>
        <article class="import-preview-card">
          <div class="import-preview-grid">
            <div class="import-preview-field-span">
              <input id="card-title" class="btn-secondary filter-select" style="width: 100%" />
            </div>
            <div class="import-preview-field-span">
              <div class="import-preview-control-row">
                <select id="card-milestone" class="btn-secondary filter-select"></select>
                <div class="import-quick-create">
                  <div class="import-quick-create-row">
                    <input id="card-quick-milestone-title" class="btn-secondary filter-select" />
                  </div>
                </div>
              </div>
            </div>
            <div class="import-preview-field-span">
              <div class="import-preview-control-row">
                <select id="card-parent" class="btn-secondary filter-select"></select>
                <div class="import-quick-create">
                  <div class="import-quick-create-row">
                    <input id="card-quick-capability-title" class="btn-secondary filter-select" />
                  </div>
                  <div style="margin-top: 6px">
                    <select id="card-under-feature" class="btn-secondary filter-select" style="width: 100%"></select>
                  </div>
                </div>
              </div>
            </div>
            <div class="import-preview-field-span">
              <textarea id="card-criteria" class="btn-secondary filter-select import-preview-textarea"></textarea>
            </div>
          </div>
        </article>
      </div>`;
    return root;
  }

  /** Every control the shipped selector matches, by id, in DOM order. */
  function reached(): string[] {
    const selector = (constraintRule() as Rule).selector;
    const root = modalSubtree();
    return Array.from(root.querySelectorAll<HTMLElement>(".filter-select"))
      .filter((element) => element.matches(selector))
      .map((element) => element.id);
  }

  it("reaches all four of the selects the ticket measured", () => {
    for (const id of ["batch-milestone", "batch-parent", "card-milestone", "card-parent"]) {
      expect({ id, constrained: reached().includes(id) }).toEqual({ id, constrained: true });
    }
  });

  it("leaves every control the operator types into alone", () => {
    // The regression the element qualifier exists for, stated as its own case
    // so a failure reads as "the tail of the title the operator just typed is
    // hidden" rather than "a count is wrong". `.import-quick-create` is a direct
    // child of both constrained rows, so all three of these pass every scope
    // test a descendant selector could make; only the element qualifier
    // excludes them.
    const matched = reached();
    for (const id of [
      "quick-milestone-title",
      "quick-feature-title",
      "card-quick-capability-title",
      "card-title",
      "card-criteria",
    ]) {
      expect({ id, constrained: matched.includes(id) }).toEqual({ id, constrained: false });
    }
  });

  it("also reaches the two quick-create 'Under …' selects, which R4 puts in scope deliberately", () => {
    // MEASURED, not designed. `CapabilityQuickCreate` and `FeatureQuickCreate`
    // each render a second `<Select className="btn-secondary filter-select">`
    // into `ImportQuickCreate`'s `extra` slot (ImportParentQuickCreates.tsx:47
    // and :98), and `extra` lands inside `.import-quick-create` — a direct child
    // of both constrained rows. So the element-qualified selector reaches SIX
    // selects, not the four R4 asserts, and neither extra was read by any
    // upstream stage: the ground-read names ImportQuickCreate.tsx and not
    // ImportParentQuickCreates.tsx.
    //
    // Both carry an inline `width: 100%`, so the floor and the cap are inert on
    // them and only the ellipsis trio lands — on a select whose options are the
    // same long `external_id · title` labels, which is the same treatment and
    // not a regression. They are in the DOM only after `+ Capability` /
    // `+ Feature` is clicked, the same blind spot that hid the text input.
    //
    // Spec settled this rather than leaving it to the selector: the two stay in
    // scope and the selector is NOT narrowed to exclude them. They are
    // `<select>`s over the same long `external_id · title` labels, they are
    // descendants of `.import-confirm-modal` and so covered by R1 regardless,
    // and excluding them would need a `:not(.import-quick-create *)` contortion
    // for no gain. Whether the `min-width` floor is also load-bearing on them
    // (their inline `width: 100%` makes the cap inert, but `min-width: auto` is
    // what lets a `width: 100%` select exceed its container at all) is settled
    // by the probe's quick-create-open measurement, not by this file.
    const matched = reached();
    for (const id of ["quick-under-milestone", "card-under-feature"]) {
      expect({ id, constrained: matched.includes(id) }).toEqual({ id, constrained: true });
    }
  });

  it("reaches selects only — never an input or a textarea, whatever else is in those rows", () => {
    // The invariant that survives whichever way spec settles the two above, and
    // the one that actually protects the operator's typing.
    const selector = (constraintRule() as Rule).selector;
    const root = modalSubtree();
    const tags = Array.from(root.querySelectorAll<HTMLElement>(".filter-select"))
      .filter((element) => element.matches(selector))
      .map((element) => element.tagName.toLowerCase());
    expect(new Set(tags)).toEqual(new Set(["select"]));
  });

  it("would reach the quick-create inputs if the select qualifier were dropped", () => {
    // test-break — a guard on the guard. Every assertion above is also what
    // this prints if the subtree stopped nesting `.import-quick-create` inside
    // the constrained rows, at which point the three negatives are vacuous and
    // the qualifier is being vouched for by a fixture that no longer models the
    // trap. Dropping `select` from the shipped selector must bring the inputs
    // back; if it does not, the fixture drifted from the components.
    const unqualified = (constraintRule() as Rule).selector.replace(/select\.filter-select/g, ".filter-select");
    const root = modalSubtree();
    const matched = Array.from(root.querySelectorAll<HTMLElement>(".filter-select"))
      .filter((element) => element.matches(unqualified))
      .map((element) => element.id);
    expect(matched).toContain("quick-milestone-title");
    expect(matched).toContain("card-quick-capability-title");
  });

  it("reaches exactly those six selects and no seventh", () => {
    // test-break — the NARROWING mutation, which spec considered and rejected
    // ("the selector is not narrowed to exclude them") and which every case
    // above survives. Write the child combinator —
    // `.import-bulk-milestone-row > select.filter-select, …` — and the four
    // selects the ticket measured are still reached (they are direct children
    // of their rows), every typed control is still untouched, every compound is
    // still element-qualified and still row-scoped, and only `<select>` is still
    // matched. What it drops is the two `extra` selects, which are
    // GRANDCHILDREN via `.import-quick-create`. R4 pins the count at six, and a
    // per-id membership loop over the four cannot see two that went missing.
    //
    // Asserted as the whole matched set in DOM order for that reason: this is
    // the only case in the file that fails on a count rather than on a member,
    // in either direction.
    expect(reached()).toEqual([
      "batch-milestone",
      "batch-parent",
      "quick-under-milestone",
      "card-milestone",
      "card-parent",
      "card-under-feature",
    ]);
  });

  it("scopes every compound to one of the two rows and to no other container", () => {
    // test-break — the same mutation read off the selector's text, so a failure
    // names the compound that escaped rather than the id that appeared. The
    // behavioural case above can only catch an over-reach the fixture happens
    // to contain; this one catches a compound naming a container the fixture
    // does not model at all.
    const selector = (constraintRule() as Rule).selector;
    for (const compound of selector.split(",")) {
      const prefix = compound.replace(/select\.filter-select\s*$/, "").trim();
      expect({ compound: compound.trim(), scope: prefix }).toEqual({
        compound: compound.trim(),
        scope: expect.stringMatching(
          /^\.(?:import-bulk-milestone-row|import-preview-control-row)$/,
        ),
      });
    }
  });
});

describe("what the constraint declares", () => {
  it("replaces the auto floor rather than only capping the box", () => {
    // `min-width: auto` on a flex item resolves to a non-wrapping <select>'s
    // min-content — its widest option — and wins over `max-width` in the clamp,
    // so `max-width: 100%` alone ships nothing. R8.
    const body = (constraintRule() as Rule).body;
    expect(declared(body, "min-width")).toBe("min(100%, 120px)");
    expect(declared(body, "max-width")).toBe("100%");
  });

  it("carries hidden overflow, the ellipsis and nowrap together on the same box", () => {
    // R6, and what `ts_text_overflow_check.cjs` is satisfied by and by nothing
    // less: it flags an ellipsis with no hidden overflow as dead (:240) and
    // nowrap+hidden with no ellipsis as a cut with no sign anything is missing
    // (:246).
    const body = (constraintRule() as Rule).body;
    expect(declared(body, "overflow")).toBe("hidden");
    expect(declared(body, "text-overflow")).toBe("ellipsis");
    expect(declared(body, "white-space")).toBe("nowrap");
  });

  it("spends no motion on a constraint that is a static floor and cap", () => {
    // R5. A select animating its width as 2,313 options load is noise on an
    // operate surface, and `.modal-panel`'s own `modal-panel-in` is the only
    // motion this panel gets.
    const body = (constraintRule() as Rule).body;
    expect(body).not.toMatch(/(?:^|;)\s*(transition|animation)/i);
  });

  it("changes nothing structural: no type scale, no padding, no flex, no order", () => {
    // R3's "not a re-layout", as far as a stylesheet can state it. The only
    // permitted difference at any viewport is a select's own width shrinking to
    // fit, so a declaration that moves the control, resizes its text or changes
    // its box metrics fails this criterion even if the overflow is gone. `flex`
    // would be dead code regardless: all four selects carry an inline
    // `style={{ flex: 1, … }}`.
    const body = (constraintRule() as Rule).body;
    for (const property of ["font-size", "padding", "flex", "width", "height", "order", "display", "position"]) {
      expect({ property, declared: declared(body, property) }).toEqual({ property, declared: null });
    }
  });
});

describe("the rules this change must not touch", () => {
  it("leaves the bare .filter-select rule exactly as it was", () => {
    // index.css:2975. ~30 unrelated files share the class (McpServerForm,
    // SettingsModal, …); constraining it there would restyle every filter row
    // in the app to fix two import rows.
    const bare = rules(stylesheet()).filter((rule) => rule.selector.trim() === ".filter-select");
    expect(bare).toHaveLength(1);
    const body = (bare[0] as Rule).body;
    expect(declared(body, "flex")).toBe("1");
    expect(declared(body, "font-size")).toBe("var(--fs-micro)");
    expect(declared(body, "padding")).toBe("5px 8px");
    for (const property of ["min-width", "max-width", "overflow", "text-overflow", "white-space"]) {
      expect({ property, declared: declared(body, property) }).toEqual({ property, declared: null });
    }
  });

  it("leaves .modal-bulk-row .filter-select as the settled decision it already is", () => {
    // index.css:4724 already carries this fix for a third row. Touching it
    // re-opens a decision and changes a surface this ticket never measured.
    const precedent = rules(stylesheet()).filter(
      (rule) => rule.selector.trim() === ".modal-bulk-row .filter-select",
    );
    expect(precedent).toHaveLength(1);
    const body = (precedent[0] as Rule).body;
    expect(declared(body, "flex")).toBe("1");
    expect(declared(body, "min-width")).toBe("120px");
    // test-break — "unchanged" is not "still has these two declarations". A diff
    // that spreads the ellipsis trio onto this third row to make some other
    // measurement go green has changed a surface this ticket never measured.
    for (const property of ["max-width", "overflow", "text-overflow", "white-space"]) {
      expect({ property, declared: declared(body, property) }).toEqual({ property, declared: null });
    }
  });

  it("leaves .import-quick-create's own floor, which the qualifier protects", () => {
    // index.css:3374 — the `min(100%, Npx)` idiom this constraint borrows, and
    // the control the element qualifier keeps the ellipsis off.
    const quick = rules(stylesheet()).filter((rule) => rule.selector.trim() === ".import-quick-create");
    expect(quick).toHaveLength(1);
    expect(declared((quick[0] as Rule).body, "min-width")).toBe("min(100%, 280px)");
  });

  it("leaves both row rules themselves unchanged, wrap included", () => {
    // R3 and R7: the milestone select has to keep sharing its wrapped line with
    // `Apply to all`, and a row that stopped wrapping — or started — is a
    // re-layout whichever way the selects then measure.
    const css = stylesheet();
    for (const row of ROW_CLASSES) {
      const rule = rules(css).find((candidate) => candidate.selector.trim() === `.${row}`) as Rule;
      expect({ row, display: declared(rule.body, "display") }).toEqual({ row, display: "flex" });
      expect({ row, wrap: declared(rule.body, "flex-wrap") }).toEqual({ row, wrap: "wrap" });
      expect({ row, gap: declared(rule.body, "gap") }).toEqual({ row, gap: "8px" });
    }
  });

  it("leaves the confirm panel's own width alone", () => {
    // R4 permits one added rule and nothing else, and the panel's width is what
    // every overflow in this ticket is measured against. Note that
    // `.modal-panel` (index.css:4569) overrides this rule at equal specificity
    // and later source order, so the panel is `min(640px, 94vw)` and NOT the
    // `min(720px, 100vw - 32px)` stated here — measured in chromium this run.
    // Either number changing is a re-layout; the probe measures which one wins.
    const panel = rules(stylesheet()).find(
      (rule) => rule.selector.trim() === ".import-confirm-modal",
    ) as Rule;
    expect(declared(panel.body, "width")).toBe("min(720px, calc(100vw - 32px))");
  });
});
